"""本地 Web 界面后端（FastAPI）。

接口一览：
    GET  /                          单页界面
    GET  /api/state                 配置 / 登录态 / 笔记列表
    POST /api/generate              按主题生成（后台任务）
    POST /api/notes/{id}/edit       修改标题/正文/话题
    GET  /api/notes/{id}            预览（= 实际将发布的内容）
    POST /api/notes/{id}/publish    发布（后台任务，需 confirm=true）
    POST /api/login                 扫码登录（后台任务）
    GET  /api/jobs/{job_id}         任务进度与日志
    GET  /api/notes/{id}/images/{n} 配图
"""
from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel

from src.creator import __version__
from src.creator.config import ConfigError, load_config
from src.creator.store import Store
from src.webapp import service
from src.webapp.jobs import JobManager

ROOT = Path(__file__).resolve().parents[2]
WEBUI = ROOT / "webui"

app = FastAPI(title="小红书发布台", version=__version__)
jobs = JobManager()


# --------------------------------------------------------------------------
# 请求模型
# --------------------------------------------------------------------------
class GenerateIn(BaseModel):
    theme: str
    style: str | None = None
    audience: str | None = None
    count: int = 1
    extra: str = ""


class EditIn(BaseModel):
    title: str
    body: str
    tags: list[str] = []


class PublishIn(BaseModel):
    confirm: bool = False


# --------------------------------------------------------------------------
# 静态页面
# --------------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    page = WEBUI / "index.html"
    if not page.is_file():
        raise HTTPException(500, "缺少 webui/index.html")
    return HTMLResponse(
        page.read_text(encoding="utf-8"),
        headers={"Cache-Control": "no-store"},
    )


@app.get("/static/{name}")
def static(name: str) -> FileResponse:
    base = WEBUI.resolve()
    path = (WEBUI / name).resolve()
    if base not in path.parents or not path.is_file():
        raise HTTPException(404, "文件不存在")
    # 开发期不缓存：改了 css/js 刷新就生效，不用清缓存
    return FileResponse(path, headers={"Cache-Control": "no-store"})


# --------------------------------------------------------------------------
# 状态
# --------------------------------------------------------------------------
@app.get("/api/state")
def api_state() -> dict:
    config = load_config()
    with Store(config.output.state_db) as store:
        notes = store.list_notes(limit=50)
        counts = store.counts()
    return {
        "version": __version__,
        "config": {
            "theme": config.content.theme,
            "style": config.content.style,
            "audience": config.content.target_audience,
            "per_note": config.images.per_note,
            "width": config.images.width,
            "height": config.images.height,
        },
        "key": service.key_info(config),
        "login": service.cookies_info(config),
        "counts": counts,
        "notes": [service.note_summary(config, note) for note in notes],
    }


@app.get("/api/notes/{note_id}")
def api_note(note_id: int) -> dict:
    config = load_config()
    with Store(config.output.state_db) as store:
        note = store.get_note(note_id)
    if note is None:
        raise HTTPException(404, f"找不到笔记 #{note_id}")
    return {"preview": service.preview_of(config, note)}


@app.get("/api/notes/{note_id}/images/{index}")
def api_image(note_id: int, index: int) -> FileResponse:
    config = load_config()
    with Store(config.output.state_db) as store:
        note = store.get_note(note_id)
    if note is None or index < 0 or index >= len(note.image_paths):
        raise HTTPException(404, "图片不存在")
    path = Path(note.image_paths[index])
    if not path.is_absolute():
        path = config.root / path
    if not path.is_file():
        raise HTTPException(404, "图片文件缺失")
    return FileResponse(path, media_type="image/png")


# --------------------------------------------------------------------------
# 动作
# --------------------------------------------------------------------------
@app.post("/api/generate")
def api_generate(payload: GenerateIn) -> dict:
    config = load_config()
    theme = (payload.theme or "").strip()
    if not theme:
        raise HTTPException(400, "请先填写主题")
    count = max(1, min(3, payload.count or 1))
    job = jobs.start(
        "generate",
        lambda job, logger: service.gen_job(
            config,
            logger,
            theme=theme,
            style=(payload.style or "").strip() or None,
            audience=(payload.audience or "").strip() or None,
            count=count,
            extra=(payload.extra or "").strip(),
        ),
    )
    return {"job_id": job.id}


@app.post("/api/notes/{note_id}/edit")
def api_edit(note_id: int, payload: EditIn) -> dict:
    config = load_config()
    if not payload.title.strip():
        raise HTTPException(400, "标题不能为空")
    if not payload.body.strip():
        raise HTTPException(400, "正文不能为空")
    try:
        preview = service.save_edit(
            config,
            note_id,
            title=payload.title,
            body=payload.body,
            tags=[tag for tag in payload.tags if tag.strip()],
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "preview": preview}


@app.post("/api/notes/{note_id}/publish")
def api_publish(note_id: int, payload: PublishIn) -> dict:
    if not payload.confirm:
        raise HTTPException(400, "需要先勾选「我已预览确认」")
    config = load_config()
    job = jobs.start(
        "publish",
        lambda job, logger: service.publish_job(config, logger, note_id),
    )
    return {"job_id": job.id}


@app.post("/api/login")
def api_login() -> dict:
    config = load_config()
    job = jobs.start("login", lambda job, logger: service.login_job(config, logger))
    return {"job_id": job.id}


@app.get("/api/jobs/{job_id}")
def api_job(job_id: str) -> dict:
    job = jobs.get(job_id)
    if job is None:
        raise HTTPException(404, "任务不存在或已过期")
    return job.snapshot()


@app.exception_handler(ConfigError)
def config_error_handler(_request, exc: ConfigError) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": f"配置错误：{exc}"})


@app.get("/api/health")
def api_health() -> dict:
    return {"ok": True, "version": __version__}
