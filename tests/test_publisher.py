"""发布对接层测试：转换规则（纯函数）与 XHSNote 约束。

这里不启动浏览器、不联网 —— Selenium 那段只有真机扫码才能验证。
"""
from __future__ import annotations

import dataclasses
import unittest

from tests._util import cleanup, make_workdir
from src.creator import text
from src.creator.config import load_config
from src.creator.publisher import (
    MAX_CONTENT_CHARS,
    MAX_TOPICS,
    MAX_TOPIC_CHARS,
    PublishError,
    ToolkitPublisher,
    fit_content,
    normalize_topics,
)
from src.creator.store import NoteRecord


def make_note(**overrides) -> NoteRecord:
    base = dict(
        id=1,
        title="深夜食堂",
        body="好吃\n\n#美食 #探店",
        tags=["美食", "探店"],
        theme="美食",
        style="专业",
        audience="所有人",
        status="ready",
        fail_reason=None,
        prompt_version="v-test",
        created_at="2026-01-01T00:00:00+08:00",
        updated_at="2026-01-01T00:00:00+08:00",
        image_paths=[],
    )
    base.update(overrides)
    return NoteRecord(**base)


class FitContentTests(unittest.TestCase):
    def test_strips_hashtags_from_body(self):
        content, clipped = fit_content("正文内容\n\n#美食 #探店")
        self.assertNotIn("#", content)
        self.assertFalse(clipped)

    def test_short_body_untouched(self):
        content, clipped = fit_content("一两句话。")
        self.assertEqual(content, "一两句话。")
        self.assertFalse(clipped)

    def test_long_body_is_trimmed_within_limit(self):
        long_body = "这是一句很长的话，" * 200
        content, clipped = fit_content(long_body)
        self.assertTrue(clipped)
        self.assertLessEqual(text.count_graphemes(content), MAX_CONTENT_CHARS)

    def test_trim_keeps_sentence_boundary(self):
        body = "。".join(["这是第%d句话内容比较长一点" % i for i in range(200)])
        content, _ = fit_content(body)
        self.assertTrue(content.endswith(("。", "…")), content[-20:])

    def test_empty_body(self):
        self.assertEqual(fit_content("")[0], "")


class NormalizeTopicsTests(unittest.TestCase):
    def test_strips_hash_and_dedupes(self):
        self.assertEqual(
            normalize_topics(["#美食", "美食", "##探店#"]), ["美食", "探店"]
        )

    def test_drops_empty(self):
        self.assertEqual(normalize_topics(["", "  ", "#"]), [])

    def test_caps_count(self):
        tags = [f"话题{i}" for i in range(20)]
        self.assertEqual(len(normalize_topics(tags)), MAX_TOPICS)

    def test_truncates_long_topic(self):
        long_topic = "超" * 40
        result = normalize_topics([long_topic])
        self.assertLessEqual(text.count_graphemes(result[0]), MAX_TOPIC_CHARS)

    def test_handles_none(self):
        self.assertEqual(normalize_topics(None), [])


class BuildNoteTests(unittest.TestCase):
    """build_note 会真正构造工具包的 XHSNote，等于验证其校验能过。"""

    @classmethod
    def setUpClass(cls):
        cls.base_config = load_config()

    def setUp(self):
        self.dir = make_workdir("publisher")
        self.images_dir = self.dir / "images"
        self.images_dir.mkdir(parents=True, exist_ok=True)
        for index in range(3):
            (self.images_dir / f"img_{index}.png").write_bytes(b"not really a png")
        self.config = dataclasses.replace(self.base_config, root=self.dir)
        self.publisher = ToolkitPublisher(self.config)

    def tearDown(self):
        cleanup(self.dir)

    def _note_with_images(self, count=3, **overrides):
        paths = [f"images/img_{i}.png" for i in range(count)]
        return make_note(image_paths=paths, **overrides)

    def test_builds_valid_note(self):
        note = self.publisher.build_note(self._note_with_images())
        self.assertEqual(note.title, "深夜食堂")
        self.assertEqual(note.topics, ["美食", "探店"])
        self.assertEqual(len(note.images), 3)
        self.assertTrue(all(("\\" in image or "/" in image) for image in note.images))

    def test_images_are_absolute(self):
        note = self.publisher.build_note(self._note_with_images())
        from pathlib import Path

        for image in note.images:
            self.assertTrue(Path(image).is_absolute(), image)

    def test_hashtags_not_left_in_content(self):
        note = self.publisher.build_note(self._note_with_images())
        self.assertNotIn("#", note.content)
        self.assertEqual(note.topics, ["美食", "探店"])

    def test_missing_image_raises(self):
        note = make_note(image_paths=["images/nope.png"])
        with self.assertRaises(PublishError):
            self.publisher.build_note(note)

    def test_no_images_raises(self):
        note = make_note(image_paths=[])
        with self.assertRaises(PublishError) as ctx:
            self.publisher.build_note(note)
        self.assertIn("至少需要 1 张图", str(ctx.exception))

    def test_more_than_nine_images_truncated(self):
        for index in range(3, 12):
            (self.images_dir / f"img_{index}.png").write_bytes(b"x")
        note = self.publisher.build_note(self._note_with_images(count=11))
        self.assertEqual(len(note.images), 9)

    def test_long_content_is_fitted(self):
        body = "这是一句很长的话，" * 200
        note = self.publisher.build_note(self._note_with_images(body=body))
        self.assertLessEqual(text.count_graphemes(note.content), MAX_CONTENT_CHARS)

    def test_preflight_returns_issues_list(self):
        issues = self.publisher.preflight()
        self.assertIsInstance(issues, list)
        # 没登录时至少要报出登录态问题
        if issues:
            self.assertTrue(all(hasattr(item, "describe") for item in issues))


if __name__ == "__main__":
    unittest.main()
