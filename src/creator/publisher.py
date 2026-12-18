"""把生成层产出的笔记交给 xhs-toolkit 发布。

职责边界很清楚：
- 生成层（``src/creator``）：标题 / 正文 / 话题 / 1080x1440 配图，落在 SQLite 里；
- 工具包（``src/xiaohongshu``）：用 Selenium 驱动创作者平台，真正点下发布。

这个模块只做"翻译 + 前置检查"，不碰浏览器细节。两边约束不一样，差异都在这儿吸收：

| 约束 | 工具包/平台 | 处理方式 |
| --- | --- | --- |
| 正文上限 | 1000 字 | 超了按句子边界裁剪并告警 |
| 图片 | 绝对路径、必须存在、≤9 张 | 相对路径转绝对并校验 |
| 话题 | ≤10 个、每个 ≤20 字 | 清洗去重后交给 tool_automation |
| 话题在正文里 | 是纯文本，不会变成真话题 | **从正文剔除，改由 topics 字段提交** |

最后一条是 v1 的老毛病：正文里敲 ``#美食`` 并不会生成可点击话题，
必须走平台的话题输入框。工具包的 ``topic_automation`` 正是干这个的。
"""
from __future__ import annotations

import asyncio
import logging

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from . import text
from .config import Config
from .store import NoteRecord

if TYPE_CHECKING:  # pragma: no cover - 仅用于类型标注
    from src.xiaohongshu.models import XHSNote

#: 平台与工具包的双重限制
MAX_CONTENT_CHARS = 1000
MAX_TOPICS = 10
MAX_TOPIC_CHARS = 20
MAX_IMAGES = 9


class PublishError(RuntimeError):
    """发布前置条件不满足，或发布过程失败。"""


def prepare_selenium_env(root: Path) -> Path:
    """（保留旧名字）转调共享实现，避免两处逻辑各改各的。

    真正的准备逻辑在 ``src/core/runtime_env.py``，并被
    ``ChromeDriverManager.create_driver()`` 调用 —— 所以 MCP、命令行、
    发布层三条入口都会自动生效，不再需要各自记得调用。
    """
    from src.core.runtime_env import prepare_runtime_env

    return prepare_runtime_env(root).driver_cache


@dataclass(frozen=True)
class PreflightIssue:
    """一条阻碍发布的原因。"""

    label: str
    detail: str
    hint: str = ""

    def describe(self) -> str:
        return f"{self.label}：{self.detail}" + (f"（{self.hint}）" if self.hint else "")


@dataclass(frozen=True)
class PublishOutcome:
    success: bool
    message: str
    url: str | None = None
    error_type: str | None = None


# --------------------------------------------------------------------------
# 纯函数：可以脱离浏览器和网络单测
# --------------------------------------------------------------------------
def fit_content(body: str, limit: int = MAX_CONTENT_CHARS) -> tuple[str, bool]:
    """把正文裁到平台上限内，返回 ``(正文, 是否被裁剪)``。

    先剔除话题标签（它们会通过 topics 字段单独提交），超长时按句子边界收尾，
    避免把一句话切成两半。
    """
    cleaned = text.strip_hashtags(body).strip()
    cleaned = cleaned.strip("-—").strip()
    if text.count_graphemes(cleaned) <= limit:
        return cleaned, False
    return text.truncate_graphemes(cleaned, limit, ellipsis="…"), True


def normalize_topics(tags: list[str] | None) -> list[str]:
    """清洗话题：去 ``#``、去重、截到平台长度与数量上限。"""
    seen: set[str] = set()
    result: list[str] = []
    for raw in tags or []:
        candidate = (raw or "").strip().strip("#").strip()
        tag = text.truncate_graphemes(candidate, MAX_TOPIC_CHARS)
        tag = tag.strip("，。！？；、,.!?;:：#")
        if not tag or tag in seen:
            continue
        seen.add(tag)
        result.append(tag)
        if len(result) >= MAX_TOPICS:
            break
    return result


class ToolkitPublisher:
    """把 :class:`NoteRecord` 转成工具包的 ``XHSNote`` 并发布。"""

    def __init__(self, config: Config, *, logger: logging.Logger | None = None) -> None:
        self.config = config
        self.logger = logger or logging.getLogger("xhs.publish")

    # -- 依赖探测 ---------------------------------------------------------
    @staticmethod
    def _import_toolkit():
        """延迟导入，让没有装 selenium 的环境也能用生成功能。"""
        try:
            from src.auth.cookie_manager import CookieManager
            from src.core.config import XHSConfig
            from src.xiaohongshu.client import XHSClient
            from src.xiaohongshu.models import XHSNote
        except ImportError as exc:  # pragma: no cover - 依赖缺失
            raise PublishError(
                "发布层依赖缺失，请先 pip install -r requirements.txt，"
                "并确认在项目根目录运行。"
            ) from exc
        return XHSConfig, XHSClient, XHSNote, CookieManager

    # -- 前置检查 ---------------------------------------------------------
    def preflight(self) -> list[PreflightIssue]:
        """返回所有阻碍发布的原因；空列表表示可以发。"""
        issues: list[PreflightIssue] = []
        try:
            import selenium  # noqa: F401
        except ImportError:
            issues.append(
                PreflightIssue("selenium", "未安装", "pip install -r requirements.txt")
            )
            return issues

        try:
            XHSConfig, _, _, CookieManager = self._import_toolkit()
        except PublishError as exc:
            issues.append(PreflightIssue("工具包", str(exc)))
            return issues

        try:
            toolkit_config = XHSConfig()
        except Exception as exc:  # noqa: BLE001
            issues.append(PreflightIssue("工具包配置", f"加载失败：{exc}"))
            return issues

        chrome = getattr(toolkit_config, "chrome_path", "") or ""
        if not chrome or not Path(chrome).exists():
            issues.append(
                PreflightIssue(
                    "Chrome", f"找不到浏览器：{chrome or '未检测到'}",
                    "在 .env.local 里设置 CHROME_PATH=...\\chrome.exe",
                )
            )

        try:
            cookies = CookieManager(toolkit_config).load_cookies() or []
        except Exception as exc:  # noqa: BLE001
            cookies = []
            issues.append(PreflightIssue("Cookies", f"读取失败：{exc}"))
        if not cookies:
            issues.append(
                PreflightIssue(
                    "登录态", "没有可用的 cookies（未登录或已过期）",
                    "先运行 python cli.py login",
                )
            )
        return issues

    # -- 转换 -------------------------------------------------------------
    def build_note(self, note: NoteRecord) -> "XHSNote":
        _, _, NoteModel, _ = self._import_toolkit()

        content, clipped = fit_content(note.body)
        if clipped:
            self.logger.warning(
                "笔记 #%d 正文超过 %d 字，已按句子边界裁剪（原 %d 字）",
                note.id, MAX_CONTENT_CHARS, text.count_graphemes(note.body),
            )

        topics = normalize_topics(note.tags)
        if not topics:
            self.logger.warning("笔记 #%d 没有可用的话题标签，将以纯正文发布", note.id)

        images = self._resolve_images(note)
        return NoteModel(
            title=note.title,
            content=content,
            images=images,
            topics=topics,
        )

    def _resolve_images(self, note: NoteRecord) -> list[str]:
        paths: list[Path] = []
        for raw in note.image_paths:
            path = Path(raw)
            if not path.is_absolute():
                path = (self.config.root / path).resolve()
            if not path.is_file():
                raise PublishError(f"配图不存在：{path}")
            paths.append(path)

        if not paths:
            raise PublishError("这篇笔记没有配图，小红书图文笔记至少需要 1 张图")
        if len(paths) > MAX_IMAGES:
            self.logger.warning(
                "配图 %d 张超过平台上限，只提交前 %d 张", len(paths), MAX_IMAGES
            )
            paths = paths[:MAX_IMAGES]
        return [str(path) for path in paths]

    # -- 发布 -------------------------------------------------------------
    def publish(self, note: NoteRecord) -> PublishOutcome:
        XHSConfig, XHSClient, _, _ = self._import_toolkit()
        prepare_selenium_env(self.config.root)
        xhs_note = self.build_note(note)

        self.logger.info(
            "交给工具包发布：#%d《%s》%d 张图 / %d 个话题",
            note.id, xhs_note.title, len(xhs_note.images or []), len(xhs_note.topics or []),
        )
        self.logger.debug("正文长度 %d 字", text.count_graphemes(xhs_note.content or ""))

        try:
            toolkit_config = XHSConfig()
            client = XHSClient(toolkit_config)
            result = asyncio.run(client.publish_note(xhs_note))
        except Exception as exc:  # noqa: BLE001 - 工具包可能抛多种异常
            self.logger.error("发布失败：%s: %s", type(exc).__name__, exc)
            return PublishOutcome(False, f"{type(exc).__name__}: {exc}")

        return PublishOutcome(
            success=bool(getattr(result, "success", False)),
            message=str(getattr(result, "message", "") or ""),
            url=getattr(result, "final_url", None),
            error_type=getattr(result, "error_type", None),
        )


def login(timeout_seconds: int = 300, *, logger: logging.Logger | None = None) -> bool:
    """拉起浏览器扫码登录并保存 cookies（工具包的登录流程）。"""
    log = logger or logging.getLogger("xhs.publish")
    try:
        from src.auth.cookie_manager import CookieManager
        from src.core.config import XHSConfig
    except ImportError as exc:  # pragma: no cover
        raise PublishError("发布层依赖缺失，请先安装 requirements.txt") from exc

    prepare_selenium_env(Path.cwd())
    manager = CookieManager(XHSConfig())
    log.info("即将打开浏览器，请在网页里扫码/登录，最长等待 %d 秒", timeout_seconds)
    return bool(manager.save_cookies_auto(timeout_seconds=timeout_seconds))
