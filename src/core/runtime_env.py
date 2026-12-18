"""运行时环境准备：把 Selenium / Chrome 依赖的目录安置到项目内。

为什么必须放在最底层（``ChromeDriverManager.create_driver``）：
这个项目有至少三条入口会创建 Chrome —— MCP 服务器、命令行登录、内容流水线的发布层。
最早只在命令行的登录路径里做了准备，结果 MCP 那条路径绕过去了，用户在 VS Code 里
扫码登录时只得到一句 "请检查浏览器或网络连接"，真实原因埋在日志深处：
``拒绝访问 (os error 5) at path "C:\\Users\\PC\\AppData\\Local\\Temp\\selenium-manager*"``

Chrome 与 Selenium Manager 需要两个可写的落点：

1. **驱动缓存**：默认 ``~/.cache/selenium``，chromedriver 下载后放这里；
2. **临时目录**：Selenium Manager 解压驱动、Chrome 创建 ``user-data-dir`` 都在这。

这两处都可能不可写 —— 容器、只授权了项目目录的机器、以及 Temp 权限被改坏的 Windows。
统一改到 ``<项目>/.selenium-cache`` 与 ``<项目>/.tmp``，两个目录都在 .gitignore 里。
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def project_root() -> Path:
    """从本文件位置推断项目根目录（``src/core/runtime_env.py`` -> 项目根）。"""
    return Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class RuntimePaths:
    root: Path
    driver_cache: Path
    temp_dir: Path


def prepare_runtime_env(root: Path | None = None) -> RuntimePaths:
    """创建并指向项目内的驱动缓存与临时目录，返回实际使用的路径。

    幂等，可以在任何入口重复调用。已经显式设置过 ``SE_CACHE_PATH`` 的环境
    会保留外部设置，但临时目录始终统一 —— 否则会出现"驱动下载好了，
    Chrome 却建不了 user-data-dir"的半修状态。
    """
    base = Path(root) if root is not None else project_root()
    cache = base / ".selenium-cache"
    temp = base / ".tmp"
    for path in (cache, temp):
        path.mkdir(parents=True, exist_ok=True)

    os.environ.setdefault("SE_CACHE_PATH", str(cache))
    for name in ("TEMP", "TMP", "TMPDIR"):
        os.environ[name] = str(temp)

    return RuntimePaths(root=base, driver_cache=cache, temp_dir=temp)
