"""启动「小红书发布台」本地网页。

    python web.py                  # 默认 http://127.0.0.1:8765 并自动打开浏览器
    python web.py --port 9000
    python web.py --no-browser     # 只起服务，自己开浏览器

停止：在终端按 Ctrl+C。
"""
from __future__ import annotations

import argparse
import sys
import threading
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    parser = argparse.ArgumentParser(description="小红书发布台（本地网页）")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址，默认 127.0.0.1")
    parser.add_argument("--port", type=int, default=8765, help="端口，默认 8765")
    parser.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    args = parser.parse_args()

    # 日志写进项目里那份 app.log，网页上的任务日志也会落盘
    from src.creator.config import load_config
    from src.creator.logging_setup import setup_logging

    config = load_config()
    setup_logging(
        config.output.log_file,
        level=config.logging.level,
        max_bytes=config.logging.max_bytes,
        backup_count=config.logging.backup_count,
        console=False,
    )

    import uvicorn

    from src.webapp.server import app

    url = f"http://{args.host}:{args.port}"
    print()
    print("  小红书发布台")
    print(f"  地址：{url}")
    print(f"  配置：{config.source.name}   状态库：{config.output.state_db}")
    print("  按 Ctrl+C 停止")
    print()

    if not args.no_browser:
        threading.Timer(1.2, lambda: _open(url)).start()

    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


def _open(url: str) -> None:
    try:
        webbrowser.open(url)
    except Exception:
        pass


if __name__ == "__main__":
    raise SystemExit(main())
