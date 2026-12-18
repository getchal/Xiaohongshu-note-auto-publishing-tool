"""Web 界面和命令行共用的业务操作。

关键约定：**预览里看到的内容，就是真正会发出去的内容** ——
所以预览同样走 ``fit_content`` / ``normalize_topics``（和发布适配层同一套规则），
不会出现"预览 600 字、实际发出去 1000 字被裁"的情况。
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path

from src.creator import text
from src.creator.config import Config, resolve_api_key
from src.creator.generator import Generator
from src.creator.llm import ChatClient
from src.creator.publisher import PublishError, ToolkitPublisher, fit_content, normalize_topics
from src.creator.store import NoteRecord, Store


# --------------------------------------------------------------------------
# 状态与预览
# --------------------------------------------------------------------------
def cookies_info(config: Config) -> dict:
    """登录态：直接读工具包的 cookies 文件，避免为了一个状态徽标去 import selenium。"""
    try:
        from src.core.config import XHSConfig

        toolkit = XHSConfig()
        name = toolkit.cookies_file or "xhs_cookies.json"
    except Exception:  # 工具包不可用时退回默认文件名
        name = "xhs_cookies.json"

    path = Path(name)
    if not path.is_absolute():
        path = config.root / path
    if not path.is_file():
        return {"ok": False, "count": 0, "detail": "未登录（没有 cookies 文件）"}

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        items = data if isinstance(data, list) else data.get("cookies", [])
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "count": 0, "detail": f"cookies 读取失败：{exc}"}

    stamp = datetime.fromtimestamp(path.stat().st_mtime).strftime("%m-%d %H:%M")
    return {
        "ok": bool(items),
        "count": len(items),
        "detail": f"{len(items)} 个 cookie，更新于 {stamp}",
        "updated_at": stamp,
    }


def key_info(config: Config) -> dict:
    try:
        key = resolve_api_key(config)
        origin = ".env.local" if (config.root / ".env.local").is_file() else ".env"
        return {"ok": True, "masked": f"{key[:6]}…{key[-4:]}", "origin": origin}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": str(exc)}


def preview_of(config: Config, note: NoteRecord) -> dict:
    """把笔记渲染成"即将发布"的样子。"""
    content, clipped = fit_content(note.body)
    topics = normalize_topics(note.tags)
    images = []
    for index, raw in enumerate(note.image_paths):
        path = Path(raw)
        if not path.is_absolute():
            path = config.root / path
        images.append(
            {
                "idx": index,
                "name": path.name,
                "exists": path.is_file(),
                "url": f"/api/notes/{note.id}/images/{index}",
                "size_kb": round(path.stat().st_size / 1024) if path.is_file() else 0,
            }
        )
    return {
        "id": note.id,
        "title": note.title,
        "title_length": text.count_graphemes(note.title),
        "content": content,
        "content_length": text.count_graphemes(content),
        "content_clipped": clipped,
        "topics": topics,
        "images": images,
        "status": note.status,
        "fail_reason": note.fail_reason,
        "note_url": note.note_url,
        "created_at": note.created_at,
        "published_at": note.published_at,
    }


def note_summary(config: Config, note: NoteRecord) -> dict:
    return {
        "id": note.id,
        "title": note.title,
        "status": note.status,
        "image_count": note.image_count,
        "topic_count": len(normalize_topics(note.tags)),
        "created_at": note.created_at.replace("T", " ")[:16],
        "note_url": note.note_url,
        "fail_reason": note.fail_reason,
    }


# --------------------------------------------------------------------------
# 任务体
# --------------------------------------------------------------------------
def gen_job(
    config: Config,
    logger: logging.Logger,
    *,
    theme: str,
    style: str | None,
    audience: str | None,
    count: int,
    extra: str,
) -> dict:
    api_key = resolve_api_key(config)
    client = ChatClient(config.llm, api_key, logger=logger)
    with client, Store(config.output.state_db) as store:
        generator = Generator(config, client, store, logger=logger)
        summary = generator.run(
            count,
            theme=theme,
            style=style,
            audience=audience,
            extra_hint=extra,
        )
    if summary.completed == 0:
        raise RuntimeError(
            "没有生成出可用笔记：" + ("；".join(summary.errors) or "未知原因")
        )
    return {
        "note_ids": summary.note_ids,
        "created": summary.created,
        "completed": summary.completed,
        "failed": summary.failed,
        "errors": summary.errors,
        "describe": summary.describe(),
    }


def publish_job(config: Config, logger: logging.Logger, note_id: int) -> dict:
    publisher = ToolkitPublisher(config, logger=logger)

    issues = publisher.preflight()
    if issues:
        raise PublishError("；".join(issue.describe() for issue in issues))

    with Store(config.output.state_db) as store:
        note = store.get_note(note_id)
        if note is None:
            raise PublishError(f"找不到笔记 #{note_id}")
        if not note.image_paths:
            raise PublishError("这篇笔记还没有配图，小红书图文至少需要 1 张")

        outcome = publisher.publish(note)
        if outcome.success:
            store.mark_published(note.id, outcome.url)
        else:
            store.set_status(note.id, "ready", fail_reason=outcome.message)

    return {
        "success": outcome.success,
        "url": outcome.url,
        "message": outcome.message,
        "note_id": note_id,
    }


def login_job(config: Config, logger: logging.Logger) -> dict:
    from src.creator.publisher import login

    ok = login(config.publish.login_timeout, logger=logger)
    return {"success": ok}


def save_edit(config: Config, note_id: int, *, title: str, body: str, tags: list[str]) -> dict:
    with Store(config.output.state_db) as store:
        note = store.get_note(note_id)
        if note is None:
            raise PublishError(f"找不到笔记 #{note_id}")
        store.update_content(note_id, title=title.strip(), body=body, tags=tags)
        refreshed = store.get_note(note_id)
    return preview_of(config, refreshed)
