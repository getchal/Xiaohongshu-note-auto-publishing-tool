"""HTML -> 图片 渲染层。

原版的四个问题，这里逐个处理：
1. 每张图都 ``sync_playwright()`` + ``launch()`` 一次 —— 3 张图 = 3 次浏览器冷启动，
   历史日志里单张图耗时 40~50 秒。现在整轮只启动一次，页面复用。
2. ``page.query_selector("body > div:first-child")`` 可能返回 None，
   紧接着的 ``.screenshot()`` 就是 AttributeError。现在永远截我们自己注入的
   ``#xhs-canvas`` 画布元素 —— 元素由我们创建，不会缺席。
3. 没有尺寸约束：AI 给的 HTML 多高图就多高，上传后被平台裁切。
   现在固定 1080x1440（小红书推荐 3:4），内容溢出会记录告警。
4. 模型返回的 HTML 可能带 ``<script>`` 或外链图片，既慢又不可控。
   现在剥掉脚本，并拦截一切外部网络请求，渲染结果只取决于 HTML 本身。
"""
from __future__ import annotations

import logging
import os
import re
import struct
from dataclasses import dataclass
from pathlib import Path

from .config import ImageConfig

CANVAS_ID = "xhs-canvas"

_FENCE = re.compile(r"```(?:html)?(.*?)```", re.DOTALL | re.IGNORECASE)
_SCRIPT = re.compile(r"<script\b[^>]*>.*?</script>", re.DOTALL | re.IGNORECASE)
_SCRIPT_SELFCLOSE = re.compile(r"<script\b[^>]*/>", re.IGNORECASE)
_IFRAME = re.compile(r"<iframe\b[^>]*>.*?</iframe>", re.DOTALL | re.IGNORECASE)
_EVENT_ATTR = re.compile(r"\son\w+\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", re.IGNORECASE)

_BASE_CSS = """
html, body {{ margin: 0; padding: 0; background: #ffffff; }}
#{canvas_id} {{
  width: {width}px; height: {height}px;
  overflow: hidden; position: relative; box-sizing: border-box;
  font-family: "PingFang SC", "Microsoft YaHei", "Hiragino Sans GB",
               "Source Han Sans SC", "Noto Sans CJK SC", sans-serif;
  -webkit-font-smoothing: antialiased;
}}
#{canvas_id} *, #{canvas_id} *::before, #{canvas_id} *::after {{ box-sizing: border-box; }}
"""


class RenderError(RuntimeError):
    """渲染失败（浏览器不可用 / HTML 不可用 / 截图失败）。"""


@dataclass(frozen=True)
class RenderResult:
    path: str
    width: int
    height: int
    size: int
    clipped: bool = False


def extract_fragment(raw: str) -> str:
    """从模型输出里捞出真正能渲染的 HTML 片段。"""
    text = (raw or "").strip()

    match = _FENCE.search(text)
    if match:
        text = match.group(1).strip()
    else:
        text = re.sub(r"^\s*```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"```\s*$", "", text).strip()

    if re.search(r"<html\b", text, re.IGNORECASE):
        body = re.search(r"<body\b[^>]*>(.*)</body>", text, re.DOTALL | re.IGNORECASE)
        if body:
            text = body.group(1).strip()
        else:
            text = re.sub(
                r"</?(?:!doctype|html|head|body)\b[^>]*>", "", text, flags=re.IGNORECASE
            )

    # 丢掉第一个标签之前的说明性文字（模型常常先写一句"这是配图："）
    first_tag = text.find("<")
    if first_tag > 0:
        text = text[first_tag:]

    return text.strip()


def sanitize_html(fragment: str) -> str:
    """去掉脚本、iframe 和事件属性；纯静态排版才可控。"""
    cleaned = _SCRIPT.sub("", fragment)
    cleaned = _SCRIPT_SELFCLOSE.sub("", cleaned)
    cleaned = _IFRAME.sub("", cleaned)
    cleaned = _EVENT_ATTR.sub("", cleaned)
    cleaned = re.sub(r"javascript:", "#", cleaned, flags=re.IGNORECASE)
    return cleaned


def build_document(fragment: str, width: int, height: int) -> str:
    """把片段包进固定尺寸的画布。"""
    css = _BASE_CSS.format(canvas_id=CANVAS_ID, width=width, height=height)
    return (
        "<!DOCTYPE html><html><head><meta charset=\"utf-8\">"
        f"<style>{css}</style></head><body>"
        f'<div id="{CANVAS_ID}">{fragment}</div>'
        "</body></html>"
    )


def png_size(path: str | Path) -> tuple[int, int]:
    """读 PNG 头的宽高，不依赖 Pillow。"""
    with open(path, "rb") as handle:
        header = handle.read(24)
    if len(header) < 24 or header[:8] != b"\x89PNG\r\n\x1a\n":
        raise RenderError(f"不是有效的 PNG：{path}")
    width, height = struct.unpack(">II", header[16:24])
    return int(width), int(height)


# --------------------------------------------------------------------------
# 浏览器渠道探测
# --------------------------------------------------------------------------

_CHANNEL_CANDIDATES = {
    "auto": ("chrome", "msedge", None),
    "chrome": ("chrome",),
    "msedge": ("msedge",),
    "chromium": (None,),
}


def channel_candidates(choice: str) -> tuple[str | None, ...]:
    return _CHANNEL_CANDIDATES.get(choice, ("chrome", "msedge", None))


def prepare_browser_env(root: Path) -> Path:
    """把 Playwright 的临时目录放到项目内。

    Playwright 启动时会在系统临时目录下建 ``playwright-artifacts-*``。
    在只允许写项目目录的环境里（容器、受限沙箱）这一步会直接报
    ``EPERM: operation not permitted, mkdtemp``，浏览器根本起不来。

    和 Selenium 那边保持同一套处理：统一用 ``<项目>/.tmp``，
    顺带让中间文件集中、可清理。普通环境无副作用。
    """
    temp = Path(root) / ".tmp"
    temp.mkdir(parents=True, exist_ok=True)
    for name in ("TEMP", "TMP", "TMPDIR"):
        os.environ[name] = str(temp)
    return temp


class Renderer:
    """单例浏览器，整轮生成复用。用法::

        with Renderer(cfg.images) as renderer:
            renderer.render(html, "out.png")
    """

    def __init__(
        self,
        config: ImageConfig,
        *,
        logger: logging.Logger | None = None,
        page_timeout_ms: int = 20000,
    ) -> None:
        self._config = config
        self._logger = logger or logging.getLogger("xhs.render")
        self._page_timeout = page_timeout_ms
        self._pw = None
        self._browser = None
        self._context = None
        self._page = None
        self.channel: str | None = None

    # -- 生命周期 ---------------------------------------------------------
    def __enter__(self) -> "Renderer":
        self.start()
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def start(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # pragma: no cover - 环境问题
            raise RenderError(
                "没有安装 playwright，请先执行：pip install -r requirements.txt"
            ) from exc

        # Playwright 启动时会在系统临时目录建 playwright-artifacts-*；
        # 受限环境里（容器、沙箱、Temp 权限异常）这一步直接 EPERM，浏览器根本起不来。
        # 统一把临时目录指到项目内，调用方（CLI / Web / 测试）都不必再自己准备。
        prepare_browser_env(Path(__file__).resolve().parents[2])

        try:
            self._pw = sync_playwright().start()
        except Exception as exc:
            raise RenderError(
                f"Playwright 启动失败：{exc}\n"
                "常见原因：当前进程没有权限创建管道/临时目录（受限环境），"
                "或在服务/容器里运行。请在普通终端里运行本程序。"
            ) from exc
        last_error: Exception | None = None
        for channel in channel_candidates(self._config.browser_channel):
            try:
                self._browser = self._pw.chromium.launch(
                    channel=channel, headless=True
                )
                self.channel = channel or "chromium"
                self._logger.info("浏览器已启动：%s", self.channel)
                break
            except Exception as exc:
                last_error = exc
                self._logger.debug("浏览器渠道 %s 启动失败：%s", channel or "chromium", exc)
        if self._browser is None:
            self._pw.stop()
            self._pw = None
            raise RenderError(
                "找不到可用的浏览器。请安装 Chrome/Edge，"
                "或执行 playwright install chromium。\n"
                f"最后一条错误：{last_error}"
            )

        self._context = self._browser.new_context(
            viewport={"width": self._config.width, "height": self._config.height},
            device_scale_factor=self._config.device_scale_factor,
        )
        # 渲染只依赖 HTML 本身，外网请求一律拦截，避免图片挂起或内容漂移
        self._context.route("**/*", self._route)
        self._page = self._context.new_page()
        self._page.set_default_timeout(self._page_timeout)

    def close(self) -> None:
        for closer in (
            lambda: self._context and self._context.close(),
            lambda: self._browser and self._browser.close(),
            lambda: self._pw and self._pw.stop(),
        ):
            try:
                closer()
            except Exception:
                pass
        self._context = self._browser = self._pw = self._page = None

    @staticmethod
    def _route(route) -> None:
        url = route.request.url or ""
        if url.startswith(("data:", "about:", "blob:")):
            route.continue_()
        else:
            route.abort()

    # -- 渲染 -------------------------------------------------------------
    def render(self, model_output: str, out_path: str | Path) -> RenderResult:
        if self._page is None:
            raise RenderError("Renderer 还没启动，请用 with Renderer(...) 或先调用 start()")

        fragment = sanitize_html(extract_fragment(model_output))
        if not fragment:
            raise RenderError("模型没有返回可用的 HTML 片段")
        if not re.search(r"<[a-zA-Z]", fragment):
            raise RenderError(f"返回内容里没有 HTML 标签：{fragment[:120]!r}")

        doc = build_document(fragment, self._config.width, self._config.height)
        self._page.set_content(doc, wait_until="load")

        # 等字体就绪，避免截图时中文还在回退字体
        try:
            self._page.evaluate("() => document.fonts && document.fonts.ready")
        except Exception:
            pass

        metrics = self._page.evaluate(
            """() => {
                const el = document.getElementById('xhs-canvas');
                if (!el) return null;
                return {sw: el.scrollWidth, sh: el.scrollHeight,
                        cw: el.clientWidth, ch: el.clientHeight};
            }"""
        )
        clipped = False
        if metrics is None:
            raise RenderError("画布元素 #xhs-canvas 不存在（不应发生）")
        if metrics["sh"] > metrics["ch"] * 1.02 or metrics["sw"] > metrics["cw"] * 1.02:
            clipped = True
            self._logger.warning(
                "配图内容溢出画布（内容 %sx%s / 画布 %sx%s），超出部分被裁掉",
                metrics["sw"], metrics["sh"], metrics["cw"], metrics["ch"],
            )

        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        canvas = self._page.locator(f"#{CANVAS_ID}")
        # 注意：png 截图不能传 quality，传了会报
        # "options.quality is unsupported for the png screenshots"
        canvas.screenshot(path=str(out_path), animations="disabled", caret="hide")

        width, height = png_size(out_path)
        return RenderResult(
            path=str(out_path),
            width=width,
            height=height,
            size=out_path.stat().st_size,
            clipped=clipped,
        )


def probe_browser(config: ImageConfig, *, logger: logging.Logger | None = None) -> str:
    """doctor 用：只验证浏览器能不能起来，然后立刻关掉。"""
    with Renderer(config, logger=logger) as renderer:
        return renderer.channel or "unknown"
