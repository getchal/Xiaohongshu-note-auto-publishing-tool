"""状态库测试：写入、状态流转、断点续跑、判重用的历史标题。"""
from __future__ import annotations

import unittest

from tests._util import cleanup, make_workdir
from src.creator.store import Store


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.dir = make_workdir("store")
        self.db_path = self.dir / "state.db"
        self.store = Store(self.db_path)

    def tearDown(self):
        self.store.close()
        cleanup(self.dir)

    def _create(self, title="标题", body="正文 #标签"):
        return self.store.create_note(
            title=title,
            body=body,
            tags=["标签"],
            theme="主题",
            style="风格",
            audience="受众",
            prompt_version="v-test",
        )

    def test_create_and_read(self):
        note_id = self._create()
        note = self.store.get_note(note_id)
        self.assertIsNotNone(note)
        self.assertEqual(note.title, "标题")
        self.assertEqual(note.tags, ["标签"])
        self.assertEqual(note.status, "draft")
        self.assertEqual(note.image_count, 0)

    def test_images_are_ordered(self):
        note_id = self._create()
        self.store.add_image(note_id, 1, "b.png", width=10, height=20, size=30)
        self.store.add_image(note_id, 0, "a.png", width=10, height=20, size=30)
        note = self.store.get_note(note_id)
        self.assertEqual(note.image_paths, ["a.png", "b.png"])

    def test_add_image_is_idempotent(self):
        note_id = self._create()
        self.store.add_image(note_id, 0, "a.png")
        self.store.add_image(note_id, 0, "a2.png")
        note = self.store.get_note(note_id)
        self.assertEqual(note.image_paths, ["a2.png"])

    def test_status_transitions(self):
        note_id = self._create()
        self.store.mark_ready(note_id)
        self.assertEqual(self.store.get_note(note_id).status, "ready")

        self.store.mark_failed(note_id, "接口超时")
        note = self.store.get_note(note_id)
        self.assertEqual(note.status, "failed")
        self.assertEqual(note.fail_reason, "接口超时")

        self.store.mark_published(note_id, "https://example.com/note/1")
        note = self.store.get_note(note_id)
        self.assertEqual(note.status, "published")
        self.assertEqual(note.note_url, "https://example.com/note/1")
        self.assertIsNone(note.fail_reason)
        self.assertIsNotNone(note.published_at)

    def test_find_incomplete_returns_draft(self):
        draft_id = self._create(title="草稿")
        ready_id = self._create(title="就绪")
        self.store.mark_ready(ready_id)

        found = self.store.find_incomplete()
        self.assertIsNotNone(found)
        self.assertEqual(found.id, draft_id)

    def test_find_incomplete_none_when_all_ready(self):
        note_id = self._create()
        self.store.mark_ready(note_id)
        self.assertIsNone(self.store.find_incomplete())

    def test_next_ready_returns_ready_only(self):
        draft_id = self._create(title="草稿")
        ready_id = self._create(title="就绪")
        self.store.mark_ready(ready_id)

        found = self.store.next_ready()
        self.assertIsNotNone(found)
        self.assertEqual(found.id, ready_id)
        self.assertNotEqual(found.id, draft_id)

    def test_recent_titles_newest_first(self):
        self._create(title="第一篇")
        self._create(title="第二篇")
        titles = self.store.recent_titles()
        self.assertEqual(titles[0], "第二篇")

    def test_counts(self):
        first = self._create()
        self._create()
        self.store.mark_ready(first)
        self.assertEqual(self.store.counts(), {"draft": 1, "ready": 1})

    def test_persists_across_reconnect(self):
        note_id = self._create(title="持久化")
        self.store.close()
        reopened = Store(self.db_path)
        try:
            self.assertEqual(reopened.get_note(note_id).title, "持久化")
        finally:
            reopened.close()
        # 让 tearDown 的 close 无害
        self.store = Store(self.db_path)

    def test_empty_store_queries(self):
        self.assertEqual(self.store.list_notes(), [])
        self.assertIsNone(self.store.find_incomplete())
        self.assertIsNone(self.store.next_ready())
        self.assertEqual(self.store.counts(), {})


if __name__ == "__main__":
    unittest.main()
