"""MCP stdio 冒烟测试。

验证 ``.vscode/mcp.json`` 里注册的那条命令确实能被客户端握手：
    1. 启动 ``python -m src.server.mcp_server --stdio``
    2. 发 initialize
    3. 发 tools/list，打印工具名
    4. 检查 stdout 是否被日志污染（MCP 要求 stdout 只有 JSON-RPC）

用法：
    python tools/mcp_smoke.py
"""
from __future__ import annotations

import json
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
PROTOCOL = "2025-06-18"
TIMEOUT = 60


def main() -> int:
    if not PYTHON.is_file():
        print(f"找不到虚拟环境解释器：{PYTHON}")
        return 2

    proc = subprocess.Popen(
        [str(PYTHON), "-m", "src.server.mcp_server", "--stdio"],
        cwd=str(ROOT),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )

    lines: queue.Queue[str] = queue.Queue()

    def pump(stream, tag: str) -> None:
        for raw in stream:
            lines.put(f"{tag}{raw.rstrip()}")

    threading.Thread(target=pump, args=(proc.stdout, "OUT "), daemon=True).start()
    threading.Thread(target=pump, args=(proc.stderr, "ERR "), daemon=True).start()

    def send(payload: dict) -> None:
        proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        proc.stdin.flush()

    def wait_for_id(request_id: int, deadline: float) -> dict | None:
        while time.monotonic() < deadline:
            try:
                line = lines.get(timeout=0.5)
            except queue.Empty:
                continue
            if not line.startswith("OUT "):
                continue
            body = line[4:]
            try:
                message = json.loads(body)
            except json.JSONDecodeError:
                continue
            if message.get("id") == request_id:
                return message
        return None

    polluted: list[str] = []
    try:
        send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": PROTOCOL,
                    "capabilities": {},
                    "clientInfo": {"name": "mcp-smoke", "version": "1.0"},
                },
            }
        )
        init = wait_for_id(1, time.monotonic() + TIMEOUT)
        if init is None:
            print("✗ 没有收到 initialize 响应")
            return 1

        server_info = init.get("result", {}).get("serverInfo", {})
        print(f"✓ 握手成功：{server_info.get('name')} v{server_info.get('version')}")

        send({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
        send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        listed = wait_for_id(2, time.monotonic() + TIMEOUT)
        if listed is None:
            print("✗ 没有收到 tools/list 响应")
            return 1

        tools = listed.get("result", {}).get("tools", [])
        print(f"✓ 暴露 {len(tools)} 个工具：")
        for tool in tools:
            print(f"    - {tool.get('name')}")

        # 收一下已经排队的 stdout，看看有没有非 JSON 内容
        time.sleep(0.3)
        while not lines.empty():
            line = lines.get_nowait()
            if line.startswith("OUT "):
                body = line[4:].strip()
                if not body:
                    continue
                try:
                    json.loads(body)
                except json.JSONDecodeError:
                    polluted.append(body)

        if polluted:
            print(f"\n⚠ stdout 里有 {len(polluted)} 行不是 JSON-RPC（会影响 MCP 客户端）：")
            for item in polluted[:5]:
                print(f"    {item[:120]}")
            return 1

        print("\n✓ stdout 干净，只有 JSON-RPC 消息，VS Code 可以正常连接")
        return 0
    finally:
        try:
            proc.stdin.close()
        except Exception:
            pass
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        # 把 stderr 尾部打出来，方便定位
        errs = []
        while not lines.empty():
            line = lines.get_nowait()
            if line.startswith("ERR "):
                errs.append(line)
        if errs:
            print("\n--- 服务器 stderr 尾部 ---")
            for line in errs[-6:]:
                print(line)


if __name__ == "__main__":
    raise SystemExit(main())
