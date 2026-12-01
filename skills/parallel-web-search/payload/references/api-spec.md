# Parallel 联网检索 · 接口规范

> 本文件是技能的唯一接口真相源。脚本已按此实现并实测通过，调用时以此为准，
> 不要凭记忆改端点、改字段名。更新前必须重新实跑验证。

## 一、两条通道

| 通道 | 端点 | 凭据 | 触发条件 |
|---|---|---|---|
| 免 Key（默认） | `https://search.parallel.ai/mcp` | 无 | 未设置 `PARALLEL_API_KEY` |
| 付费 REST | `https://api.parallel.ai/v1/search` | 请求头 `x-api-key: ${PARALLEL_API_KEY}` | 设置了 `PARALLEL_API_KEY` |

`--provider auto`（默认）按上述规则自动选择；`free` / `paid` 可强制指定。
`PARALLEL_BASE_URL` 可覆盖付费端点基址（缺 `/v1/search` 时脚本自动补上）。

## 二、免 Key 通道：MCP Streamable HTTP

协议版本 `2025-06-18`。每次检索都走完整握手（服务端无状态会话复用）：

```
1. POST /mcp  {"jsonrpc":"2.0","id":<uuid>,"method":"initialize",
               "params":{"protocolVersion":"2025-06-18","capabilities":{},
                         "clientInfo":{...}}}
   → 从响应头取 Mcp-Session-Id；从 result.protocolVersion 取协商后的版本
2. POST /mcp  {"jsonrpc":"2.0","method":"notifications/initialized"}
   带上一步的 Mcp-Session-Id + MCP-Protocol-Version
3. POST /mcp  {"jsonrpc":"2.0","id":<uuid>,"method":"tools/call",
               "params":{"name":"web_search","arguments":{...}}}
```

响应体**可能是纯 JSON，也可能是 SSE**（`data:` 行），必须两种都能解析。
结果优先取 `result.structuredContent`；取不到时遍历 `result.content` 里第一个
可 JSON 解析的 text block。`result.isError` 为真即视为失败。

工具名固定为 `web_search`，入参：

| 字段 | 类型 | 说明 |
|---|---|---|
| `objective` | string | 检索目标，需自包含、写清意图 |
| `search_queries` | string[] | 关键词短语，3-6 词/条，建议 2-3 条，不用 `site:` 操作符 |
| `session_id` | string | 同任务多次检索串联上下文，上限 100 字符 |

免 Key 通道不支持 `count` 参数，脚本在本地对结果做截断。

### 免 Key 通道的三条实测约束（官方 Search MCP 文档 + 实跑确认）

1. **单次调用的摘录总量约 25,000 字符封顶**（为适配 MCP 客户端输出上限）。
   所以 `--count` 调得再大，实际拿到的摘录长度也可能被截断——需要更多正文时
   应拆成多次检索，而不是指望一次拉满。
2. **`session_id` 每次会话用一个新值**。同一会话内中途变更多个 id，
   会被拆成多份免费额度计费与链路追踪。脚本默认每次生成新 UUID，
   调用方显式传入时才复用。
3. **旧域名已废弃**：`https://search-mcp.parallel.ai/mcp` → `https://search.parallel.ai/mcp`。
   只能用后者。

> 上游同时提供 `web_fetch` 工具（抓 URL 正文），但**本技能包明确不实现**，
> 功能边界见 SKILL.md 红线章节。

## 三、付费通道：REST

`POST https://api.parallel.ai/v1/search`，请求头 `x-api-key`：

```json
{
  "search_queries": ["..."],
  "advanced_settings": { "max_results": 10 },
  "objective": "...",
  "session_id": "...",
  "client_model": "..."
}
```

`session_id` 上限 1000 字符；`client_model` 传当前模型标识（≤100 字符），
用于让服务端按模型能力调整默认参数。

## 四、响应结构与归一化

原始结果条目：`{ url, title, publish_date?, excerpts: string[] }`。

脚本统一归一化为：

```json
{
  "provider": "free | paid",
  "result_count": 12,
  "results": [{ "title": "", "url": "", "excerpts": [], "publish_date": "" }],
  "search_id": "", "session_id": "", "warnings": [], "usage": []
}
```

`excerpts` 是**为 LLM 优化的密集摘录**，通常足以直接回答，无需再打开原网页。

## 五、入参硬约束（越界直接被上游拒绝）

| 项 | 约束 |
|---|---|
| `objective` | ≤ 5000 字符，非空 |
| `search_queries` | 1-5 条，每条 ≤ 200 字符，去重后按序 |
| `count` | 1-40，默认 10 |
| `session_id` | 免 Key ≤ 100；付费 ≤ 1000 |
| `client_model` | ≤ 100 字符 |

## 六、失败语义（不得掩盖）

| 退出码 | 场景 | 行为 |
|---|---|---|
| 0 | 成功（含零结果） | 正常输出；零结果时给重试建议 |
| 2 | 缺 `PARALLEL_API_KEY` 却强制 `--provider paid`；objective/query 为空；query 超 5 条或超 200 字符；count 越界；session_id 超限 | 退出码 2，逐条列出原因，提示改用 free 或修正入参 |
| 3 | 网络不可达 / SSL 握手超时 / 上游非 2xx（如 401 Invalid API key）/ `isError` / 返回体不可解析 | 退出码 3，输出 HTTP 状态与前 400 字符响应体，**不降级、不兜底、不切换通道** |

退出码 2 与 3 由代码里两个异常类区分：`UsageError`（调用方能立刻修正）→ 2，
`SearchError`（环境与上游）→ 3。新增失败分支时必须归入其一，不要用字符串匹配。

**任何失败都不得虚构、补全或“根据常识推测”检索结果。**
