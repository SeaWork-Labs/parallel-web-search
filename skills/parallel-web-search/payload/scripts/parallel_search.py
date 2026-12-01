#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Parallel 联网检索 —— 免 Key 通道 / 付费 REST 通道 双实现（仅标准库）。

用法：
    python parallel_search.py --objective "检索目标" --query "关键词1" --query "关键词2"
           [--count 10] [--session-id SID] [--client-model MODEL]
           [--provider auto|free|paid] [--timeout 60] [--format text|json]

退出码：
    0 成功
    2 入参不合法（会在 stderr 说明原因）
    3 检索失败（网络不可达 / 上游报错 / 无 Key 且未走通免 Key 通道）

契约：任何失败都如实报错，绝不虚构或补全检索结果。
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request
import uuid

# ---------- 端点常量（与上游公开接口一致） ----------
FREE_MCP_URL = "https://search.parallel.ai/mcp"
PAID_BASE_URL = "https://api.parallel.ai"
PAID_SEARCH_PATH = "/v1/search"
MCP_PROTOCOL_VERSION = "2025-06-18"

# ---------- 上游约束（超出会被服务端拒绝或截断） ----------
MAX_QUERIES = 5
MAX_QUERY_CHARS = 200
MAX_OBJECTIVE_CHARS = 5000
MAX_COUNT = 40
MAX_SESSION_ID_CHARS = 1000        # 付费通道
MAX_SESSION_ID_CHARS_FREE = 100    # 免 Key 通道
MAX_CLIENT_MODEL_CHARS = 100


class SearchError(Exception):
    """环境或上游失败（退出码 3）：网络不可达、上游报错、无可用结果体。"""


class UsageError(SearchError):
    """调用方能立刻修正的错误（退出码 2）：入参不合法、缺少付费凭据。"""


# ---------------------------------------------------------------- 入参校验
def validate(objective, queries, count, session_id, client_model, provider):
    errs = []
    if not objective or not objective.strip():
        errs.append("缺少 --objective：请用一句话说清这次检索要回答的问题")
    elif len(objective) > MAX_OBJECTIVE_CHARS:
        errs.append("objective 超长：%d 字符，上限 %d" % (len(objective), MAX_OBJECTIVE_CHARS))

    if not queries:
        errs.append("缺少 --query：至少给 1 组关键词短语（建议 2-3 组）")
    elif len(queries) > MAX_QUERIES:
        errs.append("关键词过多：给了 %d 组，上限 %d" % (len(queries), MAX_QUERIES))
    for q in queries:
        if not q.strip():
            errs.append("存在空的 --query")
        elif len(q) > MAX_QUERY_CHARS:
            errs.append("关键词超长（%d 字符，上限 %d）：%s" % (len(q), MAX_QUERY_CHARS, q[:30]))

    if not (1 <= count <= MAX_COUNT):
        errs.append("count 越界：%d，允许 1-%d" % (count, MAX_COUNT))

    if session_id is not None:
        cap = MAX_SESSION_ID_CHARS_FREE if provider == "free" else MAX_SESSION_ID_CHARS
        if len(session_id) > cap:
            errs.append("session-id 超长：%d 字符，当前通道上限 %d" % (len(session_id), cap))

    if client_model is not None and len(client_model) > MAX_CLIENT_MODEL_CHARS:
        errs.append("client-model 超长：%d 字符，上限 %d"
                    % (len(client_model), MAX_CLIENT_MODEL_CHARS))

    if errs:
        raise UsageError("入参不合法：\n  - " + "\n  - ".join(errs))
    return True


# ---------------------------------------------------------------- 免 Key 通道（MCP）
def _post_json(url, body, timeout, session_id=None, protocol_version=None):
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "User-Agent": "rosemond-web-search/1.0",
    }
    if session_id:
        headers["Mcp-Session-Id"] = session_id
    if protocol_version:
        headers["MCP-Protocol-Version"] = protocol_version
    req = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", "replace"), dict(resp.headers)
    except urllib.error.HTTPError as e:
        raise SearchError("上游返回 HTTP %d：%s" % (e.code, e.read().decode("utf-8", "replace")[:400]))
    except urllib.error.URLError as e:
        raise SearchError("网络不可达（%s）：%s" % (url, e.reason))


def _select_envelope(text, request_id):
    """从 JSON 或 SSE 响应体里挑出本请求的 JSON-RPC 报文。"""
    def try_parse(raw):
        try:
            return json.loads(raw)
        except Exception:
            return None

    def take(msg):
        if not isinstance(msg, dict) or ("result" not in msg and "error" not in msg):
            return False
        envelope.append(msg)
        return msg.get("id") == request_id

    envelope = []
    body = (text or "").strip()
    if not body:
        return {}
    if body[0] in "{[":
        payload = try_parse(body)
        if isinstance(payload, list):
            for m in payload:
                if take(m):
                    break
        else:
            take(payload)
        return envelope[-1] if envelope else {}
    # SSE：拼接 data: 行后逐条解析
    data_lines = []
    for raw in body.split("\n"):
        line = raw.rstrip("\r")
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip(" "))
        elif line.strip() == "" and data_lines:
            p = try_parse("\n".join(data_lines))
            data_lines = []
            if p is not None and take(p):
                break
    if data_lines:
        p = try_parse("\n".join(data_lines))
        if p is not None:
            take(p)
    return envelope[-1] if envelope else {}


def _extract_payload(envelope):
    if "error" in envelope:
        raise SearchError("检索服务报错：%s" % json.dumps(envelope["error"], ensure_ascii=False)[:400])
    result = envelope.get("result") if isinstance(envelope.get("result"), dict) else {}
    if result.get("isError"):
        raise SearchError("检索工具报错：%s" % json.dumps(result, ensure_ascii=False)[:400])
    if isinstance(result.get("structuredContent"), dict):
        return result["structuredContent"]
    for block in (result.get("content") or []):
        if isinstance(block, dict) and block.get("type") == "text" and block.get("text"):
            try:
                parsed = json.loads(block["text"])
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                continue
    raise SearchError("检索服务未返回可解析的结果体")


def search_free(objective, queries, count, session_id, timeout):
    """走 Parallel 托管的免 Key Search MCP：initialize → initialized → tools/call。"""
    init_id = str(uuid.uuid4())
    text, headers = _post_json(FREE_MCP_URL, {
        "jsonrpc": "2.0", "id": init_id, "method": "initialize",
        "params": {"protocolVersion": MCP_PROTOCOL_VERSION, "capabilities": {},
                   "clientInfo": {"name": "rosemond-web-search", "version": "1.0"}}
    }, timeout)
    init_env = _select_envelope(text, init_id)
    sid = headers.get("mcp-session-id") or headers.get("Mcp-Session-Id")
    negotiated = MCP_PROTOCOL_VERSION
    if isinstance(init_env.get("result"), dict):
        got = init_env["result"].get("protocolVersion")
        if isinstance(got, str) and got:
            negotiated = got

    _post_json(FREE_MCP_URL, {"jsonrpc": "2.0", "method": "notifications/initialized"},
               timeout, sid, negotiated)

    args = {"objective": objective, "search_queries": list(queries),
            "session_id": session_id or str(uuid.uuid4())}
    call_id = str(uuid.uuid4())
    text, _ = _post_json(FREE_MCP_URL, {
        "jsonrpc": "2.0", "id": call_id, "method": "tools/call",
        "params": {"name": "web_search", "arguments": args}
    }, timeout, sid, negotiated)
    return _extract_payload(_select_envelope(text, call_id))


# ---------------------------------------------------------------- 付费通道（REST）
def search_paid(objective, queries, count, session_id, client_model, timeout):
    api_key = os.environ.get("PARALLEL_API_KEY", "").strip()
    if not api_key:
        raise UsageError(
            "已指定付费通道但未检测到凭据。请设置环境变量 PARALLEL_API_KEY，"
            "或改用免 Key 通道（--provider free）。")
    body = {"search_queries": list(queries), "advanced_settings": {"max_results": count},
            "objective": objective}
    if session_id:
        body["session_id"] = session_id
    if client_model:
        body["client_model"] = client_model

    endpoint = os.environ.get("PARALLEL_BASE_URL", "").strip().rstrip("/") or PAID_BASE_URL
    if not endpoint.lower().startswith(("http://", "https://")):
        endpoint = "https://" + endpoint
    if not endpoint.rstrip("/").endswith(PAID_SEARCH_PATH):
        endpoint = endpoint.rstrip("/") + PAID_SEARCH_PATH

    req = urllib.request.Request(
        endpoint, data=json.dumps(body).encode("utf-8"), headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "x-api-key": api_key,
            "User-Agent": "rosemond-web-search/1.0",
        }, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        raise SearchError("上游返回 HTTP %d：%s" % (e.code, e.read().decode("utf-8", "replace")[:400]))
    except urllib.error.URLError as e:
        raise SearchError("网络不可达（%s）：%s" % (endpoint, e.reason))


# ---------------------------------------------------------------- 归一化输出
def normalize(payload, provider, count):
    raw = payload.get("results") if isinstance(payload, dict) else None
    results = []
    for entry in (raw if isinstance(raw, list) else [])[:count]:
        if not isinstance(entry, dict):
            continue
        excerpts = [e for e in (entry.get("excerpts") or []) if isinstance(e, str)]
        item = {
            "title": entry.get("title") or "",
            "url": entry.get("url") or "",
            "excerpts": excerpts,
        }
        if entry.get("publish_date"):
            item["publish_date"] = entry["publish_date"]
        results.append(item)
    out = {
        "provider": provider,
        "objective_echo": payload.get("objective") if isinstance(payload, dict) else None,
        "result_count": len(results),
        "results": results,
    }
    for k in ("search_id", "session_id", "warnings", "usage"):
        if isinstance(payload, dict) and payload.get(k):
            out[k] = payload[k]
    return out


def render_text(data, show_body=True):
    lines = ["检索通道：%s    命中：%d 条" % (data["provider"], data["result_count"]), ""]
    if not data["results"]:
        lines.append("未检索到结果。建议：换更具体的关键词、放宽 objective、或提高 count 后重试。")
        return "\n".join(lines)
    for i, r in enumerate(data["results"], 1):
        lines.append("[%d] %s" % (i, r["title"] or "(无标题)"))
        lines.append("    来源：%s" % r["url"])
        if r.get("publish_date"):
            lines.append("    发布：%s" % r["publish_date"])
        if show_body and r["excerpts"]:
            lines.append("    摘录：")
            for ex in r["excerpts"]:
                lines.append("      " + ex.replace("\n", " "))
        lines.append("")
    if data.get("session_id"):
        lines.append("本次 session_id（同任务后续追查回传可获得连续上下文）：%s" % data["session_id"])
    return "\n".join(lines)


# ---------------------------------------------------------------- CLI
def main():
    p = argparse.ArgumentParser(description="Parallel 联网检索（免 Key 默认，付费可选）")
    p.add_argument("--objective", required=True, help="一句话说清这次检索要回答的问题")
    p.add_argument("--query", action="append", default=[], metavar="Q",
                   help="关键词短语，3-6 词为佳；可重复传多次（最多 5 组）")
    p.add_argument("--count", type=int, default=10, help="返回条数，1-40，默认 10")
    p.add_argument("--session-id", help="同任务上一次检索返回的 session id")
    p.add_argument("--client-model", help="发起调用的模型标识（付费通道使用）")
    p.add_argument("--provider", choices=["auto", "free", "paid"], default="auto",
                   help="auto=有 Key 走付费否则免 Key；free=强制免 Key；paid=强制付费")
    p.add_argument("--timeout", type=int, default=60, help="单次请求超时秒数，默认 60")
    p.add_argument("--format", choices=["text", "json"], default="text", help="输出格式")
    p.add_argument("--no-excerpt", action="store_true", help="只列标题与链接，不输出摘录")
    args = p.parse_args()

    provider = args.provider
    if provider == "auto":
        provider = "paid" if os.environ.get("PARALLEL_API_KEY", "").strip() else "free"

    try:
        validate(args.objective, args.query, args.count,
                 args.session_id, args.client_model, provider)
        if provider == "free":
            payload = search_free(args.objective, args.query, args.count,
                                  args.session_id, args.timeout)
        else:
            payload = search_paid(args.objective, args.query, args.count,
                                  args.session_id, args.client_model, args.timeout)
    except UsageError as e:
        print("[x] %s" % e, file=sys.stderr)
        return 2
    except SearchError as e:
        print("[x] %s" % e, file=sys.stderr)
        return 3

    data = normalize(payload, provider, args.count)
    if args.format == "json":
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(render_text(data, show_body=not args.no_excerpt))
    return 0


if __name__ == "__main__":
    sys.exit(main())
