"""渲染层的纯函数测试（不启动浏览器）。

真正开浏览器的部分由 ``python cli.py render-test`` 覆盖。
"""
from __future__ import annotations

import struct
import unittest

from tests._util import cleanup, make_workdir
from src.creator import render


class ExtractFragmentTests(unittest.TestCase):
    def test_plain_div(self):
        self.assertEqual(render.extract_fragment("<div>hi</div>"), "<div>hi</div>")

    def test_strips_markdown_fence(self):
        raw = "```html\n<div>hi</div>\n```"
        self.assertEqual(render.extract_fragment(raw), "<div>hi</div>")

    def test_strips_leading_prose(self):
        raw = "这是配图：\n<div>hi</div>"
        self.assertEqual(render.extract_fragment(raw), "<div>hi</div>")

    def test_extracts_body_from_full_document(self):
        raw = "<!DOCTYPE html><html><head><style>a{}</style></head><body><div>x</div></body></html>"
        self.assertEqual(render.extract_fragment(raw), "<div>x</div>")

    def test_empty_input(self):
        self.assertEqual(render.extract_fragment(""), "")


class SanitizeTests(unittest.TestCase):
    def test_removes_script(self):
        result = render.sanitize_html("<div>ok</div><script>alert(1)</script>")
        self.assertNotIn("script", result.lower())
        self.assertIn("ok", result)

    def test_removes_iframe(self):
        result = render.sanitize_html("<iframe src='x'></iframe><div>ok</div>")
        self.assertNotIn("iframe", result.lower())

    def test_removes_event_handlers(self):
        result = render.sanitize_html('<div onclick="steal()">ok</div>')
        self.assertNotIn("onclick", result.lower())

    def test_removes_javascript_url(self):
        result = render.sanitize_html('<a href="javascript:alert(1)">x</a>')
        self.assertNotIn("javascript:", result.lower())

    def test_keeps_inline_styles(self):
        raw = '<div style="color:red">ok</div>'
        self.assertEqual(render.sanitize_html(raw), raw)


class BuildDocumentTests(unittest.TestCase):
    def test_contains_canvas_and_size(self):
        doc = render.build_document("<div>hi</div>", 1080, 1440)
        self.assertIn(f'id="{render.CANVAS_ID}"', doc)
        self.assertIn("1080px", doc)
        self.assertIn("1440px", doc)
        self.assertIn("<div>hi</div>", doc)

    def test_has_chinese_font_stack(self):
        doc = render.build_document("<div>hi</div>", 1080, 1440)
        self.assertIn("Microsoft YaHei", doc)


class PngSizeTests(unittest.TestCase):
    def setUp(self):
        self.dir = make_workdir("render")

    def tearDown(self):
        cleanup(self.dir)

    @staticmethod
    def _fake_png(width: int, height: int) -> bytes:
        # 签名 + IHDR 长度 + "IHDR" + 宽高，正好 24 字节，够 png_size 读
        return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(
            ">II", width, height
        )

    def test_reads_dimensions(self):
        path = self.dir / "a.png"
        path.write_bytes(self._fake_png(1080, 1440))
        self.assertEqual(render.png_size(path), (1080, 1440))

    def test_rejects_non_png(self):
        path = self.dir / "b.png"
        path.write_bytes(b"not a png at all, definitely not")
        with self.assertRaises(render.RenderError):
            render.png_size(path)


class ChannelTests(unittest.TestCase):
    def test_auto_order(self):
        self.assertEqual(render.channel_candidates("auto"), ("chrome", "msedge", None))

    def test_explicit_chromium_means_bundled(self):
        self.assertEqual(render.channel_candidates("chromium"), (None,))

    def test_unknown_falls_back_to_auto(self):
        self.assertEqual(render.channel_candidates("nope"), ("chrome", "msedge", None))


if __name__ == "__main__":
    unittest.main()
