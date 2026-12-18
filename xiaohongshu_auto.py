"""v1 入口的兼容转发层。

v2 把逻辑拆进了 ``xhs/`` 包，真正的入口是 ``cli.py``。
这个文件保留下来只是为了让老命令继续能用：

    python xiaohongshu_auto.py                  # 等价于 python cli.py gen
    python xiaohongshu_auto.py --count 3        # 等价于 python cli.py gen --count 3
    python xiaohongshu_auto.py --dry-run        # 只生成文案做预览

旧的 v1 实现已归档在 legacy/xiaohongshu_auto.v1.py，仅供参考。
"""
from __future__ import annotations

import sys

from cli import main

_SUBCOMMANDS = {"doctor", "gen", "status", "render-test"}


def _normalize(argv: list[str]) -> list[str]:
    """没写子命令时默认走 gen，保持 v1 的调用手感。"""
    if argv and argv[0] in _SUBCOMMANDS:
        return argv
    if argv and argv[0] in ("-h", "--help", "--version"):
        return argv
    return ["gen", *argv]


if __name__ == "__main__":
    raise SystemExit(main(_normalize(sys.argv[1:])))
