"""后台任务管理。

生成一篇笔记要几十秒，发布要跑完整个浏览器流程 —— 这些都不能阻塞 HTTP 请求，
所以放进线程跑，前端拿 job_id 轮询进度和日志。

设计取舍：
- 内存里存任务，不落库：进程重启就没了，对本地工具足够；
- 每个任务挂一个 logging handler，把日志实时收集成前端能显示的列表；
- 同类任务同时只允许一个（生成/发布/登录各自串行），避免重复点按钮。
"""
from __future__ import annotations

import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass
class Job:
    id: str
    kind: str
    status: str = "running"  # running | done | failed
    log: list[str] = field(default_factory=list)
    result: Any = None
    error: str | None = None
    started: float = field(default_factory=time.time)
    finished: float | None = None

    def snapshot(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "status": self.status,
            "log": self.log[-300:],
            "result": self.result,
            "error": self.error,
            "elapsed": round((self.finished or time.time()) - self.started, 1),
        }


class _JobLogHandler(logging.Handler):
    """把日志追加到任务里，前端轮询时一并返回。"""

    def __init__(self, job: Job) -> None:
        super().__init__()
        self.job = job
        self.setFormatter(logging.Formatter("%(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.job.log.append(self.format(record))
        except Exception:
            pass


class JobManager:
    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._running: dict[str, str] = {}  # kind -> job_id
        self._lock = threading.Lock()

    def get(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    def running_of(self, kind: str) -> Job | None:
        with self._lock:
            job_id = self._running.get(kind)
        job = self._jobs.get(job_id) if job_id else None
        return job if job and job.status == "running" else None

    def start(self, kind: str, func: Callable[[Job, logging.Logger], Any]) -> Job:
        """启动任务；同类型已有任务在跑时直接返回那个。"""
        existing = self.running_of(kind)
        if existing is not None:
            return existing

        job = Job(id=uuid.uuid4().hex[:12], kind=kind)
        with self._lock:
            self._jobs[job.id] = job
            self._running[kind] = job.id

        def runner() -> None:
            logger = logging.getLogger(f"xhs.job.{job.id}")
            logger.setLevel(logging.INFO)
            # propagate=True：日志同时写进 output/logs/app.log（由 web.py 初始化的 xhs 日志器接管）
            logger.propagate = True
            handler = _JobLogHandler(job)
            logger.addHandler(handler)
            try:
                job.result = func(job, logger)
                job.status = "done"
            except Exception as exc:  # noqa: BLE001 - 任务失败要显示给用户
                job.status = "failed"
                job.error = f"{type(exc).__name__}: {exc}"
                job.log.append(f"✗ {job.error}")
            finally:
                job.finished = time.time()
                logger.removeHandler(handler)

        threading.Thread(target=runner, daemon=True, name=f"job-{kind}-{job.id}").start()
        return job

    def recent(self, limit: int = 20) -> list[Job]:
        return sorted(self._jobs.values(), key=lambda job: job.started, reverse=True)[:limit]
