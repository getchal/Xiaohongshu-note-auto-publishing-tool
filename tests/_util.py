"""测试用的临时目录工具。

不用 tempfile：在受限环境里 mkdtemp 会创建"只给当前用户"的 DACL，
沙箱令牌打不开；统一落在项目内的 output/_tests 下，权限跟着父目录走。
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORK_ROOT = ROOT / "output" / "_tests"


def make_workdir(name: str) -> Path:
    path = WORK_ROOT / f"{name}_{os.getpid()}"
    if path.exists():
        shutil.rmtree(path, ignore_errors=True)
    path.mkdir(parents=True, exist_ok=True)
    return path


def cleanup(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)
