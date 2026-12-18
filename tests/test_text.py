"""文本处理层测试：grapheme 截断 / 话题标签 / 配图段落。"""
from __future__ import annotations

import unittest

from src.creator import text


class GraphemeTests(unittest.TestCase):
    def test_ascii(self):
        self.assertEqual(text.graphemes("abc"), ["a", "b", "c"])

    def test_zwj_emoji_is_one_cluster(self):
        family = "👨\u200d👩\u200d👧"
        self.assertEqual(len(text.graphemes(family)), 1)
        self.assertEqual(text.count_graphemes(family), 1)

    def test_flag_is_one_cluster(self):
        self.assertEqual(text.count_graphemes("🇨🇳"), 1)

    def test_combining_mark_attaches(self):
        self.assertEqual(text.count_graphemes("e\u0301"), 1)

    def test_skin_tone_attaches(self):
        self.assertEqual(text.count_graphemes("👍🏽"), 1)

    def test_cjk_counts_per_character(self):
        self.assertEqual(text.count_graphemes("人文摄影"), 4)


class TruncateTests(unittest.TestCase):
    def test_short_text_untouched(self):
        self.assertEqual(text.truncate_graphemes("短文", 19), "短文")

    def test_does_not_split_zwj_sequence(self):
        family = "👨\u200d👩\u200d👧"
        value = "ab" + family + "cdef"
        result = text.truncate_graphemes(value, 4, prefer_punctuation=False)
        self.assertIn(family, result)
        self.assertLessEqual(text.count_graphemes(result), 4)

    def test_respects_limit(self):
        value = "🔥" * 30
        result = text.truncate_graphemes(value, 19)
        self.assertEqual(text.count_graphemes(result), 19)

    def test_prefers_punctuation_boundary(self):
        value = "这是第一句话。这是第二句很长的内容需要被截断掉的"
        result = text.truncate_graphemes(value, 12)
        self.assertTrue(result.endswith("。"), result)

    def test_ellipsis_fits_in_budget(self):
        result = text.truncate_graphemes("一二三四五六七八九十", 5, ellipsis="…")
        self.assertLessEqual(text.count_graphemes(result), 5)
        self.assertTrue(result.endswith("…"))


class TitleCleanTests(unittest.TestCase):
    def test_strips_fence_and_quotes(self):
        self.assertEqual(text.clean_title('```\n"街头光影"\n```'), "街头光影")

    def test_strips_title_prefix(self):
        self.assertEqual(text.clean_title("标题：街头光影"), "街头光影")

    def test_keeps_first_line_only(self):
        self.assertEqual(text.clean_title("街头光影\n说明文字"), "街头光影")

    def test_dedupe_normalization_ignores_emoji_and_punctuation(self):
        a = text.normalize_for_dedupe("街头光影📸，")
        b = text.normalize_for_dedupe("街头光影")
        self.assertEqual(a, b)


class HashtagTests(unittest.TestCase):
    def test_extracts_three_styles(self):
        body = "正文 #人文摄影[话题]# 还有 #街头 和 #光影#"
        self.assertEqual(text.extract_hashtags(body), ["人文摄影", "街头", "光影"])

    def test_dedupes(self):
        self.assertEqual(text.extract_hashtags("#美食 #美食 #探店"), ["美食", "探店"])

    def test_strip_removes_them(self):
        self.assertNotIn("#", text.strip_hashtags("好吃 #美食 #探店"))

    def test_format(self):
        self.assertEqual(text.format_hashtags(["a", "b"]), "#a #b")


class SegmentTests(unittest.TestCase):
    BODY = (
        "第一段讲的是光线怎么用，清晨和黄昏最好。多观察街边的反光。\n\n"
        "第二段讲构图，三分法只是起点。别把人放在正中间。\n\n"
        "第三段讲等待，好照片都是等出来的。别急着按快门。\n\n"
        "第四段讲后期，克制一点。别把对比度拉满。\n\n"
        "第五段讲心态，拍自己真正感兴趣的。 #人文摄影 #街头"
    )

    def test_returns_requested_count(self):
        segments = text.pick_image_segments(self.BODY, 3)
        self.assertEqual(len(segments), 3)

    def test_no_hashtag_left(self):
        for segment in text.pick_image_segments(self.BODY, 3):
            self.assertNotIn("#", segment)

    def test_no_duplicates(self):
        segments = text.pick_image_segments(self.BODY, 3)
        self.assertEqual(len(segments), len(set(segments)))

    def test_segments_start_at_sentence_boundary(self):
        for segment in text.pick_image_segments(self.BODY, 3):
            self.assertFalse(segment.startswith(("，", "。", "、")), segment)

    def test_short_body_returns_fewer(self):
        self.assertEqual(len(text.pick_image_segments("只有一句话。", 3)), 1)

    def test_zero_count(self):
        self.assertEqual(text.pick_image_segments(self.BODY, 0), [])

    def test_does_not_split_long_sentence(self):
        long_sentence = "这是一句非常长的话，" * 12 + "。"
        segments = text.pick_image_segments(long_sentence, 3)
        # 句子本身超长时允许整段返回，但绝不能被从中间切断
        for segment in segments:
            self.assertIn(segment[-1], "。！？!?；;…", segment)


if __name__ == "__main__":
    unittest.main()
