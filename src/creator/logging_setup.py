"""日志配置。

原版只有 print，且历史日志文件是 GBK/UTF-8 混着写的，
读的时候必须先做编码修复 —— 这里统一：
- 文件日志：UTF-8 + 滚动，保证任何平台都能读；
- 控制台日志：把 stdout 包一层 errors="replace"，
  避免 Windows 控制台 cp936 下打印 emoji 直接 UnicodeEncodeError 崩掉。
"""
from __future__ import annotations

import io
import logging
import logging.handlers
import sys
from pathlib import Path

_FILE_FORMAT = "%(asctime)s %(levelname)-7s %(name)-12s %(message)s"
_CONSOLE_FORMAT = "%(asctime)s %(levelname)-7s %(message)s"
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
_LOGGER_NAME = "xhs"


def _safe_stream(stream):
    """返回一个写不出去也不会抛 UnicodeEncodeError 的文本流。"""
    if stream is None:
        return None
    encoding = getattr(stream, "encoding", None) or "utf-8"
    buffer = getattr(stream, "buffer", None)
    if buffer is None:
        return stream
    try:
        wrapper = io.TextIOWrapper(
            buffer, encoding=encoding, errors="replace", line_buffering=True
        )
        stream.flush()
        return wrapper
    except Exception:
        return stream


def setup_logging(
    log_file: Path,
    *,
    level: str = "INFO",
    max_bytes: int = 5 * 1024 * 1024,
    backup_count: int = 3,
    console: bool = True,
) -> logging.Logger:
    """初始化并返回 xhs 日志器（重复调用会先清空旧 handler）。"""
    logger = logging.getLogger(_LOGGER_NAME)
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    logger.propagate = False
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()

    log_file.parent.mkdir(parents=True, exist_ok=True)

    if max_bytes > 0:
        file_handler = logging.handlers.RotatingFileHandler(
            log_file,
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
        )
    else:
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setFormatter(logging.Formatter(_FILE_FORMAT, _DATE_FORMAT))
    logger.addHandler(file_handler)

    if console:
        stream = _safe_stream(sys.stdout)
        if stream is not None:
            console_handler = logging.StreamHandler(stream)
            console_handler.setFormatter(logging.Formatter(_CONSOLE_FORMAT, _DATE_FORMAT))
            logger.addHandler(console_handler)

    return logger


def get_logger(name: str | None = None) -> logging.Logger:
    base = logging.getLogger(_LOGGER_NAME)
    return base.getChild(name) if name else base
