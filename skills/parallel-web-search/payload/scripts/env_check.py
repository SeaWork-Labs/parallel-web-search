#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""罗斯蒙德技能 · 运行环境自检与安装引导。

解决的问题：不同机器上的 Python 解释器命令名不一致——
Linux/macOS 多为 python3（裸 python 在老机器上可能是 Python 2），
Windows 上可能只有 python 或 py。
技能文档里写死的调用命令在另一台机器上就会 command not found。

本脚本负责：
  1. 逐个探测候选解释器，筛出版本 >= MIN_VER 的可用者并给出推荐
  2. 输出可直接复制的解释器赋值语句（POSIX / PowerShell 两种）
  3. 全部不可用时，按当前平台给出针对性安装命令
  4. 加 --install 且在用户确认后，直接调用系统包管理器完成安装

只依赖 Python 标准库；本脚本自身被调用时至少需要任意一个 Python 3。
"""
from __future__ import print_function

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys

MIN_VER = (3, 6)
EXIT_OK, EXIT_FAIL, EXIT_USAGE = 0, 1, 2

CANDIDATES = [
    "python3", "python3.13", "python3.12", "python3.11",
    "python3.10", "python3.9", "python3.8", "python3.7", "python3.6",
    "python", "py -3",
]


# ---------- 探测 ----------

def _which(cmd):
    """cmd 可能带参数（如 'py -3'），只把第一段拿去 PATH 里找。"""
    first = cmd.split()[0]
    return shutil.which(first)


def probe(cmd, timeout=8):
    """返回 (是否可用, 版本元组或 None, 版本原文或错误信息, 绝对路径)。"""
    args = cmd.split()
    path = _which(cmd)
    if not path:
        return False, None, "未找到该命令", None
    try:
        p = subprocess.run(
            args + ["--version"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            timeout=timeout,
        )
        raw = (p.stdout or b"").decode("utf-8", "replace").strip()
    except subprocess.TimeoutExpired:
        return False, None, "执行超时", path
    except OSError as e:
        return False, None, "无法执行：%s" % e, path

    if p.returncode != 0 and not raw:
        return False, None, "退出码 %d" % p.returncode, path

    ver = None
    for tok in raw.replace("Python ", " ").split():
        parts = tok.split(".")
        nums = []
        ok = True
        for x in parts[:3]:
            try:
                nums.append(int(x))
            except ValueError:
                ok = False
                break
        if ok and nums:
            while len(nums) < 3:
                nums.append(0)
            ver = tuple(nums)
            break

    if ver is None:
        return False, None, "无法解析版本号：%s" % raw[:60], path
    if ver < MIN_VER:
        return False, ver, raw, path
    return True, ver, raw, path


def scan(timeout=8.0):
    found = []
    for cmd in CANDIDATES:
        ok, ver, raw, path = probe(cmd, timeout=timeout)
        if ver is not None or cmd in ("python3", "python", "py -3"):
            found.append({
                "cmd": cmd, "ok": ok, "version": raw,
                "tuple": list(ver) if ver else None, "path": path,
            })
    good = [f for f in found if f["ok"]]
    good.sort(key=lambda f: f["tuple"], reverse=True)
    return found, good


# ---------- 安装 ----------

def install_cmd():
    sysname = platform.system().lower()
    if sysname == "windows":
        return ["winget", "install", "-e", "--id", "Python.Python.3.13",
                "--accept-source-agreements", "--accept-package-agreements"]
    if sysname == "darwin":
        return ["brew", "install", "python@3.13"]
    if os.path.exists("/etc/apt"):
        return ["sudo", "apt-get", "install", "-y", "python3"]
    if os.path.exists("/etc/redhat-release") or os.path.exists("/etc/yum.conf"):
        return ["sudo", "yum", "install", "-y", "python3"]
    if os.path.exists("/etc/alpine-release"):
        return ["sudo", "apk", "add", "python3"]
    return None


def human_hint():
    sysname = platform.system().lower()
    if sysname == "windows":
        return ("winget install -e --id Python.Python.3.13\n"
                "  或从 https://www.python.org/downloads/windows/ 下载安装器"
                "（安装时勾选 Add python.exe to PATH）")
    if sysname == "darwin":
        return "brew install python@3.13    # 或从 https://www.python.org/downloads/macos/ 下载"
    return ("Debian/Ubuntu: sudo apt-get install -y python3\n"
            "  RHEL/CentOS:  sudo yum install -y python3\n"
            "  Alpine:       sudo apk add python3")


def do_install(yes=False):
    cmd = install_cmd()
    if not cmd:
        print("[x] 无法识别当前系统的包管理器，请手动安装 Python %d.%d+：\n  %s"
              % (MIN_VER[0], MIN_VER[1], human_hint()))
        return EXIT_FAIL
    print("将要执行：%s" % " ".join(cmd))
    if not yes:
        try:
            ans = raw_input("确认安装？[y/N] ") if sys.version_info[0] < 3 else input("确认安装？[y/N] ")
        except (EOFError, KeyboardInterrupt):
            print("\n已取消。")
            return EXIT_FAIL
        if ans.strip().lower() not in ("y", "yes"):
            print("已取消。手动安装命令：\n  %s" % human_hint())
            return EXIT_FAIL
    print("[>] %s" % " ".join(cmd))
    try:
        rc = subprocess.call(cmd)
    except OSError as e:
        print("[x] 执行失败：%s" % e)
        print("  手动安装命令：\n  %s" % human_hint())
        return EXIT_FAIL
    if rc != 0:
        print("[x] 包管理器返回 %d，安装未完成。手动命令：\n  %s" % (rc, human_hint()))
        return EXIT_FAIL
    print("\n[OK] 安装流程已结束，请新开一个终端让 PATH 生效后重跑本脚本验证。")
    return EXIT_OK


# ---------- 输出 ----------

def render(found, good):
    print("运行环境自检  |  平台：%s %s" % (platform.system(), platform.release()))
    print("最低要求：Python %d.%d+\n" % MIN_VER)
    print("%-12s %-9s %s" % ("候选命令", "可用性", "版本 / 说明"))
    print("-" * 68)
    for f in found:
        if f["ok"]:
            flag = "可用"
        elif f["tuple"] is not None:
            flag = "版本过低"
        else:
            flag = "不可用"
        print("%-12s %-9s %s" % (f["cmd"], flag, f["version"] or "-"))
    print()

    if not good:
        print("[x] 没有找到满足要求的解释器（需要 >= %d.%d）。" % MIN_VER)
        print("    安装方式：\n  %s\n" % human_hint())
        print("    装好后重开终端，再跑一次本脚本验证。")
        print()
        print("    注：本脚本自身也需要一个 Python 才能运行。若这台机器连 Python 都没有，")
        print("    先用下面两行纯 shell 命令确认，再按上面的方式安装：")
        print("      POSIX  : command -v python3 || command -v python")
        print("      Windows: where python3 2>nul || where python 2>nul")
        return EXIT_FAIL

    best = good[0]
    print("[OK] 推荐使用：%s  (%s)" % (best["cmd"], best["version"]))
    print()
    print("把它记下来，后续所有命令用它替代文档里的示例命令：")
    print("  POSIX (Linux/macOS/Git Bash):")
    print('    PY="$(command -v %s)"' % best["cmd"])
    print('    "$PY" scripts/<脚本名>.py ...')
    print("  Windows PowerShell:")
    print("    $PY = (Get-Command %s).Source" % best["cmd"].split()[0])
    print('    & $PY scripts/<脚本名>.py ...')
    print()
    print("注意：不要用裸 python 调用，部分老系统里它是 Python 2，脚本会直接报错。")
    return EXIT_OK


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="env_check.py",
        description="检测 Python 运行环境是否满足要求，必要时引导安装。",
        epilog="退出码：0 环境可用 / 1 环境不满足 / 2 用法错误")
    ap.add_argument("--install", action="store_true",
                    help="检测到环境不满足时，调用系统包管理器安装 Python")
    ap.add_argument("--yes", "-y", action="store_true",
                    help="配合 --install，跳过确认直接安装")
    ap.add_argument("--json", action="store_true", help="以 JSON 输出，便于脚本解析")
    ap.add_argument("--timeout", type=float, default=8.0,
                    help="单个候选探测的超时秒数（默认 8）")
    args = ap.parse_args(argv)

    if args.timeout <= 0:
        print("[x] --timeout 必须为正数", file=sys.stderr)
        return EXIT_USAGE

    found, good = scan(timeout=args.timeout)

    if args.json:
        print(json.dumps({
            "platform": platform.system(),
            "min_version": "%d.%d" % MIN_VER,
            "ok": bool(good),
            "recommended": good[0]["cmd"] if good else None,
            "recommended_version": good[0]["version"] if good else None,
            "candidates": found,
            "install_command": install_cmd(),
            "manual_hint": human_hint(),
        }, ensure_ascii=False, indent=2))
        return EXIT_OK if good else EXIT_FAIL

    rc = render(found, good)
    if rc != EXIT_OK and args.install:
        print()
        return do_install(yes=args.yes)
    return rc


if __name__ == "__main__":
    sys.exit(main())
