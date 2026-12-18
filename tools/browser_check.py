"""浏览器自检：确认 Chrome + chromedriver 能被正常拉起来。

它走的是和 MCP 服务器、命令行完全相同的调用点
（``ChromeDriverManager.create_driver``），所以这里过了，发布/登录就不会卡在启动。

用法：
    python tools/browser_check.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.core.config import XHSConfig  # noqa: E402
from src.core.browser import ChromeDriverManager  # noqa: E402
from src.core.runtime_env import prepare_runtime_env  # noqa: E402


def main() -> int:
    print("=== 环境变量（准备前）===")
    for name in ("SE_CACHE_PATH", "TEMP", "TMP"):
        print(f"  {name:14}= {os.environ.get(name, '(未设置)')}")

    paths = prepare_runtime_env(ROOT)
    print("\n=== 准备后（项目内落点）===")
    print(f"  驱动缓存 = {paths.driver_cache}")
    print(f"  临时目录 = {paths.temp_dir}")

    config = XHSConfig()
    print("\n=== Chrome 配置 ===")
    print(f"  chrome_path     = {config.chrome_path or '(未检测到)'}")
    print(f"  chromedriver    = {config.chromedriver_path or '(交给 Selenium Manager)'}")
    print(f"  headless        = {config.headless}")

    print("\n=== 启动驱动 ===")
    manager = ChromeDriverManager(config)
    try:
        driver = manager.create_driver()
    except Exception as exc:
        print(f"  ✗ 失败：{type(exc).__name__}: {exc}")
        print("\n排查建议：")
        print("  1. 确认 .env.local 里的 CHROME_PATH 指向真实 chrome.exe")
        print("  2. 手动下载 chromedriver 并设置 WEBDRIVER_CHROME_DRIVER")
        print("  3. 检查项目目录是否可写（需要 .selenium-cache/ 和 .tmp/）")
        return 1

    try:
        caps = driver.capabilities
        print(f"  ✓ Chrome   : {caps.get('browserVersion')}")
        print(f"    ChromeDriver: {caps.get('chrome', {}).get('chromedriverVersion')}")
        print(f"    当前页面   : {driver.current_url or '(about:blank)'}")
    finally:
        manager.close_driver()
    print("\n浏览器自检通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
