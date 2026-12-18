"""生成流程编排。

相比原版 ``generate_all_notes``：
- 生成结果先落 SQLite，再逐张渲染配图，任何一步失败都不会留下"看起来成功"的假象；
- 断点续跑：``status='draft'`` 的笔记会被接着做完，而不是重新生成一篇；
- 标题判重：和历史标题归一化比较，避免连续几篇标题撞车；
- 标题截断走 grapheme 安全版本，不会切碎 emoji；
- 配图文案按句子边界切，几张图分别对应文章不同位置。
"""
from __future__ import annotations

import logging
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import prompts, text
from .config import Config
from .llm import ChatClient, LLMError
from .render import RenderError, Renderer
from .store import NoteRecord, Store


@dataclass
class RunSummary:
    requested: int = 0
    created: int = 0
    resumed: int = 0
    completed: int = 0
    failed: int = 0
    note_ids: list[int] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def describe(self) -> str:
        parts = [f"请求 {self.requested} 篇"]
        if self.created:
            parts.append(f"新建 {self.created}")
        if self.resumed:
            parts.append(f"续跑 {self.resumed}")
        parts.append(f"可用 {self.completed}")
        if self.failed:
            parts.append(f"失败 {self.failed}")
        return "，".join(parts)


class Generator:
    def __init__(
        self,
        config: Config,
        client: ChatClient,
        store: Store,
        *,
        logger: logging.Logger | None = None,
        renderer_factory: Callable[..., Renderer] = Renderer,
    ) -> None:
        self.config = config
        self.client = client
        self.store = store
        self.logger = logger or logging.getLogger("xhs.generator")
        self._renderer_factory = renderer_factory

    # ------------------------------------------------------------------
    # 主流程
    # ------------------------------------------------------------------
    def run(
        self,
        count: int,
        *,
        theme: str | None = None,
        style: str | None = None,
        audience: str | None = None,
        with_images: bool = True,
        dry_run: bool = False,
        extra_hint: str = "",
    ) -> RunSummary:
        theme = theme or self.config.content.theme
        style = style or self.config.content.style
        audience = audience or self.config.content.target_audience

        summary = RunSummary(requested=count)
        self.logger.info(
            "开始生成：%d 篇｜主题=%s 风格=%s 受众=%s 配图=%s%s",
            count, theme, style, audience,
            "开" if with_images else "关",
            "（试运行）" if dry_run else "",
        )

        with ExitStack() as stack:
            renderer = None
            if with_images and not dry_run:
                try:
                    renderer = stack.enter_context(
                        self._renderer_factory(self.config.images, logger=self.logger)
                    )
                except RenderError as exc:
                    self.logger.error("浏览器初始化失败：%s", exc)
                    summary.errors.append(str(exc))
                    summary.failed = count
                    return summary

            for index in range(1, count + 1):
                self.logger.info("—— 第 %d/%d 篇 ——", index, count)
                try:
                    outcome = self._run_one(
                        theme=theme,
                        style=style,
                        audience=audience,
                        with_images=with_images,
                        renderer=renderer,
                        dry_run=dry_run,
                        extra_hint=extra_hint,
                    )
                except Exception as exc:  # noqa: BLE001 - 单篇失败不应中断整轮
                    summary.failed += 1
                    summary.errors.append(f"第 {index} 篇：{exc}")
                    if isinstance(exc, LLMError):
                        # 接口类错误原因已经很清楚，不需要一屏 traceback
                        self.logger.error("第 %d 篇生成失败：%s", index, exc)
                    else:
                        self.logger.exception("第 %d 篇生成失败：%s", index, exc)
                    continue

                if outcome is None:
                    continue
                note, resumed = outcome
                if resumed:
                    summary.resumed += 1
                else:
                    summary.created += 1
                summary.note_ids.append(note.id)
                if note.status == "ready":
                    summary.completed += 1

        self.logger.info("生成结束：%s", summary.describe())
        return summary

    # ------------------------------------------------------------------
    # 单篇
    # ------------------------------------------------------------------
    def _run_one(
        self,
        *,
        theme: str,
        style: str,
        audience: str,
        with_images: bool,
        renderer: Renderer | None,
        dry_run: bool,
        extra_hint: str = "",
    ) -> tuple[NoteRecord, bool] | None:
        resume = None if dry_run else self.store.find_incomplete()
        resumed = False

        if resume is not None:
            self.logger.info("断点续跑：笔记 #%d %s", resume.id, resume.title)
            note_id = resume.id
            resumed = True
        else:
            title = self._generate_title(theme, style, audience)
            body = self._generate_body(title, theme, style, audience, extra_hint)
            tags = self._resolve_tags(body, theme)

            if dry_run:
                print("\n" + "=" * 60)
                print(f"标题（{text.count_graphemes(title)} 字）：{title}")
                print(f"话题：{text.format_hashtags(tags)}")
                print("-" * 60)
                print(body)
                print("=" * 60)
                return None

            note_id = self.store.create_note(
                title=title,
                body=body,
                tags=tags,
                theme=theme,
                style=style,
                audience=audience,
                prompt_version=prompts.PROMPT_VERSION,
            )
            self.logger.info("已入库：笔记 #%d", note_id)

        note = self.store.get_note(note_id)
        if note is None:  # pragma: no cover - 理论不可达
            raise RuntimeError(f"笔记 #{note_id} 写库后读不回来")

        if with_images and renderer is not None:
            try:
                note = self._render_images(note, renderer)
            except Exception as exc:  # noqa: BLE001
                self.store.mark_failed(note.id, str(exc))
                raise

        self._export_note(note)
        return note, resumed

    def _render_images(self, note: NoteRecord, renderer: Renderer) -> NoteRecord:
        segments = text.pick_image_segments(note.body, self.config.images.per_note)
        if not segments:
            self.logger.warning("正文切片为空，跳过配图（笔记 #%d）", note.id)
            return note

        total = len(segments)
        if total < self.config.images.per_note:
            self.logger.warning(
                "正文只够切出 %d 段，配图数量改为 %d（配置要求 %d）",
                total, total, self.config.images.per_note,
            )

        existing = len(note.image_paths)
        for idx, segment in enumerate(segments):
            if idx < existing:
                continue  # 断点续跑：已渲染过的跳过
            self.logger.info("生成配图 %d/%d（笔记 #%d）", idx + 1, total, note.id)
            html = self.client.chat(
                prompts.image_prompt(
                    segment=segment,
                    theme=note.theme,
                    index=idx + 1,
                    total=total,
                    width=self.config.images.width,
                    height=self.config.images.height,
                ),
                temperature=0.85,
            )
            out_path = self.config.output.dir / "images" / f"note_{note.id}_img_{idx}.png"
            result = renderer.render(html, out_path)
            self.store.add_image(
                note.id,
                idx,
                self._relative(result.path),
                width=result.width,
                height=result.height,
                size=result.size,
            )
            if result.clipped:
                self.logger.warning("第 %d 张配图有内容溢出，已按画布裁切", idx + 1)

        refreshed = self.store.get_note(note.id)
        if refreshed is None:  # pragma: no cover
            raise RuntimeError(f"笔记 #{note.id} 读不回来")
        if len(refreshed.image_paths) >= total:
            self.store.mark_ready(note.id)
            refreshed = self.store.get_note(note.id) or refreshed
            self.logger.info("笔记 #%d 完成，共 %d 张配图", refreshed.id, len(refreshed.image_paths))
        return refreshed

    # ------------------------------------------------------------------
    # 文案
    # ------------------------------------------------------------------
    def _generate_title(self, theme: str, style: str, audience: str) -> str:
        recent = {text.normalize_for_dedupe(t) for t in self.store.recent_titles(30)}
        title = ""
        for attempt in range(1, 4):
            raw = self.client.chat(
                prompts.title_prompt(theme, style, audience, self.config.content.title_max_chars),
                temperature=0.9,
            )
            candidate = text.truncate_graphemes(
                text.clean_title(raw), self.config.content.title_max_chars
            )
            if not candidate:
                self.logger.warning("第 %d 次生成的标题为空，重试", attempt)
                continue
            title = candidate
            if text.normalize_for_dedupe(candidate) not in recent:
                return candidate
            self.logger.warning("标题与历史重复，重新生成（第 %d 次）：%s", attempt, candidate)
        if not title:
            raise RuntimeError("连续 3 次都没生成出可用标题")
        self.logger.warning("标题仍然重复，先沿用：%s", title)
        return title

    def _generate_body(
        self,
        title: str,
        theme: str,
        style: str,
        audience: str,
        extra_hint: str = "",
    ) -> str:
        raw = self.client.chat(
            prompts.body_prompt(
                title=title,
                theme=theme,
                style=style,
                audience=audience,
                tags_min=self.config.content.tags_min,
                tags_max=self.config.content.tags_max,
                extra=extra_hint,
            ),
            temperature=0.8,
        )
        body = raw.strip()
        body = body.removeprefix("```").removeprefix("markdown").removesuffix("```").strip()
        if not body:
            raise RuntimeError("生成的正文为空")
        return body

    def _resolve_tags(self, body: str, theme: str) -> list[str]:
        tags = text.extract_hashtags(body)
        if len(tags) > self.config.content.tags_max:
            tags = tags[: self.config.content.tags_max]
        if len(tags) >= self.config.content.tags_min:
            return tags

        fallback: list[str] = []
        for candidate in (theme, f"{theme}分享", f"{theme}日常", "经验分享"):
            if candidate and candidate not in tags:
                fallback.append(candidate)
        tags = (tags + fallback)[: self.config.content.tags_max]
        self.logger.warning(
            "模型给的话题标签不足 %d 个，已用主题补齐：%s",
            self.config.content.tags_min, text.format_hashtags(tags),
        )
        return tags

    # ------------------------------------------------------------------
    # 导出
    # ------------------------------------------------------------------
    def _relative(self, path: str | Path) -> str:
        try:
            return str(Path(path).resolve().relative_to(self.config.root))
        except ValueError:
            return str(path)

    def _export_note(self, note: NoteRecord) -> None:
        """写一份人可读的 txt，沿用原版 标题/文案/配图 的字段名。"""
        notes_dir = self.config.output.dir / "notes"
        notes_dir.mkdir(parents=True, exist_ok=True)
        lines = [f"标题: {note.title}", "", "文案:", note.body, "", "配图:"]
        lines.extend(note.image_paths or ["（尚未生成）"])
        lines.extend(["", "话题:", text.format_hashtags(note.tags), "",
                      f"状态: {note.status}", f"笔记ID: {note.id}"])
        path = notes_dir / f"note_{note.id}.txt"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.logger.debug("已导出：%s", self._relative(path))
