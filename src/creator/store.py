"""SQLite 状态库：让生成过程可幂等、可断点续跑、可追溯。

原版的产物只是 output/notes/note_0.txt 这种按序号命名的文件：
重跑一次就覆盖，同一篇可能被发两次，也查不出哪篇发过、发在哪。

状态机：
    draft    标题/正文已生成，图片还没齐
    ready    图片齐了，等待发布（第 2 步的发布层只消费这个状态）
    failed   生成失败，带 fail_reason
    published 已发布，记 note_url —— 第 2 步用
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS notes (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    title        TEXT    NOT NULL,
    body         TEXT    NOT NULL,
    tags         TEXT    NOT NULL DEFAULT '[]',
    theme        TEXT    NOT NULL DEFAULT '',
    style        TEXT    NOT NULL DEFAULT '',
    audience     TEXT    NOT NULL DEFAULT '',
    status       TEXT    NOT NULL DEFAULT 'draft',
    fail_reason  TEXT,
    prompt_version TEXT  NOT NULL DEFAULT '',
    created_at   TEXT    NOT NULL,
    updated_at   TEXT    NOT NULL,
    published_at TEXT,
    note_url     TEXT
);

CREATE TABLE IF NOT EXISTS images (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    note_id    INTEGER NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
    idx        INTEGER NOT NULL,
    path       TEXT    NOT NULL,
    width      INTEGER,
    height     INTEGER,
    bytes      INTEGER,
    created_at TEXT    NOT NULL,
    UNIQUE(note_id, idx)
);

CREATE INDEX IF NOT EXISTS idx_notes_status ON notes(status);
CREATE INDEX IF NOT EXISTS idx_notes_created ON notes(created_at);
"""


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


@dataclass(frozen=True)
class NoteRecord:
    id: int
    title: str
    body: str
    tags: list[str]
    theme: str
    style: str
    audience: str
    status: str
    fail_reason: str | None
    prompt_version: str
    created_at: str
    updated_at: str
    published_at: str | None = None
    note_url: str | None = None
    image_paths: list[str] = field(default_factory=list)

    @property
    def image_count(self) -> int:
        return len(self.image_paths)


class Store:
    def __init__(self, db_path: Path) -> None:
        db_path = Path(db_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.path = db_path
        self._conn = sqlite3.connect(db_path)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:
            pass

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    # -- 写入 -------------------------------------------------------------
    def create_note(
        self,
        *,
        title: str,
        body: str,
        tags: list[str],
        theme: str,
        style: str,
        audience: str,
        prompt_version: str = "",
    ) -> int:
        stamp = now()
        cursor = self._conn.execute(
            """INSERT INTO notes
               (title, body, tags, theme, style, audience, status, prompt_version,
                created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, 'draft', ?, ?, ?)""",
            (
                title,
                body,
                json.dumps(tags, ensure_ascii=False),
                theme,
                style,
                audience,
                prompt_version,
                stamp,
                stamp,
            ),
        )
        self._conn.commit()
        return int(cursor.lastrowid)

    def add_image(
        self,
        note_id: int,
        idx: int,
        path: str,
        *,
        width: int | None = None,
        height: int | None = None,
        size: int | None = None,
    ) -> None:
        self._conn.execute(
            """INSERT INTO images (note_id, idx, path, width, height, bytes, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(note_id, idx) DO UPDATE SET
                 path = excluded.path,
                 width = excluded.width,
                 height = excluded.height,
                 bytes = excluded.bytes""",
            (note_id, idx, path, width, height, size, now()),
        )
        self._conn.execute(
            "UPDATE notes SET updated_at = ? WHERE id = ?", (now(), note_id)
        )
        self._conn.commit()

    def set_status(self, note_id: int, status: str, *, fail_reason: str | None = None) -> None:
        self._conn.execute(
            "UPDATE notes SET status = ?, fail_reason = ?, updated_at = ? WHERE id = ?",
            (status, fail_reason, now(), note_id),
        )
        self._conn.commit()

    def mark_ready(self, note_id: int) -> None:
        self.set_status(note_id, "ready")

    def mark_failed(self, note_id: int, reason: str) -> None:
        self.set_status(note_id, "failed", fail_reason=reason[:500])

    def mark_published(self, note_id: int, note_url: str | None = None) -> None:
        stamp = now()
        self._conn.execute(
            """UPDATE notes SET status = 'published', published_at = ?, note_url = ?,
               fail_reason = NULL, updated_at = ? WHERE id = ?""",
            (stamp, note_url, stamp, note_id),
        )
        self._conn.commit()

    def update_content(self, note_id: int, *, title: str, body: str, tags: list[str]) -> None:
        self._conn.execute(
            "UPDATE notes SET title = ?, body = ?, tags = ?, updated_at = ? WHERE id = ?",
            (title, body, json.dumps(tags, ensure_ascii=False), now(), note_id),
        )
        self._conn.commit()

    # -- 读取 -------------------------------------------------------------
    def get_note(self, note_id: int) -> NoteRecord | None:
        row = self._conn.execute("SELECT * FROM notes WHERE id = ?", (note_id,)).fetchone()
        return self._row_to_note(row) if row else None

    def find_incomplete(self) -> NoteRecord | None:
        """找一篇生成到一半的笔记，用于断点续跑。"""
        row = self._conn.execute(
            "SELECT * FROM notes WHERE status = 'draft' ORDER BY id LIMIT 1"
        ).fetchone()
        return self._row_to_note(row) if row else None

    def next_ready(self) -> NoteRecord | None:
        """第 2 步(发布层)的队列出口：取一篇待发布的笔记。"""
        row = self._conn.execute(
            "SELECT * FROM notes WHERE status = 'ready' ORDER BY id LIMIT 1"
        ).fetchone()
        return self._row_to_note(row) if row else None

    def list_notes(self, limit: int = 20) -> list[NoteRecord]:
        rows = self._conn.execute(
            "SELECT * FROM notes ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [self._row_to_note(row) for row in rows]

    def recent_titles(self, limit: int = 30) -> list[str]:
        rows = self._conn.execute(
            "SELECT title FROM notes ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [row["title"] for row in rows]

    def counts(self) -> dict[str, int]:
        rows = self._conn.execute(
            "SELECT status, COUNT(*) AS n FROM notes GROUP BY status"
        ).fetchall()
        return {row["status"]: row["n"] for row in rows}

    # -- 内部 -------------------------------------------------------------
    def _row_to_note(self, row: sqlite3.Row) -> NoteRecord:
        image_rows = self._conn.execute(
            "SELECT path FROM images WHERE note_id = ? ORDER BY idx", (row["id"],)
        ).fetchall()
        try:
            tags = json.loads(row["tags"] or "[]")
        except json.JSONDecodeError:
            tags = []
        return NoteRecord(
            id=row["id"],
            title=row["title"],
            body=row["body"],
            tags=tags,
            theme=row["theme"],
            style=row["style"],
            audience=row["audience"],
            status=row["status"],
            fail_reason=row["fail_reason"],
            prompt_version=row["prompt_version"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            published_at=row["published_at"],
            note_url=row["note_url"],
            image_paths=[r["path"] for r in image_rows],
        )
