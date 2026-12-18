"""配置层测试：默认值、路径解析、校验报错、未知项告警。"""
from __future__ import annotations

import unittest

from tests._util import cleanup, make_workdir
from src.creator import config as config_mod

VALID = """
[llm]
base_url = "https://example.com/v1"
model = "test-model"
temperature = 0.5
timeout = 30
max_retries = 2
backoff = 0.1

[content]
theme = "测试主题"
style = "轻松"
target_audience = "所有人"
title_max_chars = 12
tags_min = 2
tags_max = 4

[images]
per_note = 2
width = 800
height = 1000
browser_channel = "chromium"
device_scale_factor = 1

[output]
dir = "out"
state_db = "out/state.db"
log_file = "out/logs/app.log"

[logging]
level = "DEBUG"
max_bytes = 1024
backup_count = 1
"""


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.dir = make_workdir("config")
        self.path = self.dir / "config.toml"

    def tearDown(self):
        cleanup(self.dir)

    def write(self, content: str) -> None:
        self.path.write_text(content, encoding="utf-8")

    def test_loads_values(self):
        self.write(VALID)
        cfg = config_mod.load_config(self.path)
        self.assertEqual(cfg.content.theme, "测试主题")
        self.assertEqual(cfg.images.per_note, 2)
        self.assertEqual(cfg.llm.max_retries, 2)
        self.assertEqual(cfg.logging.level, "DEBUG")

    def test_relative_paths_resolve_against_config_dir(self):
        self.write(VALID)
        cfg = config_mod.load_config(self.path)
        self.assertEqual(cfg.output.dir, (self.dir / "out").resolve())
        self.assertEqual(cfg.output.state_db, (self.dir / "out/state.db").resolve())
        self.assertEqual(cfg.root, self.dir.resolve())

    def test_missing_file_is_reported(self):
        with self.assertRaises(config_mod.ConfigError) as ctx:
            config_mod.load_config(self.dir / "nope.toml")
        self.assertIn("找不到配置文件", str(ctx.exception))

    def test_out_of_range_value_is_reported_with_key(self):
        self.write(VALID.replace("title_max_chars = 12", "title_max_chars = 999"))
        with self.assertRaises(config_mod.ConfigError) as ctx:
            config_mod.load_config(self.path)
        self.assertIn("content.title_max_chars", str(ctx.exception))

    def test_wrong_type_is_reported(self):
        self.write(VALID.replace("per_note = 2", 'per_note = "两张"'))
        with self.assertRaises(config_mod.ConfigError) as ctx:
            config_mod.load_config(self.path)
        self.assertIn("images.per_note", str(ctx.exception))

    def test_bad_choice_is_reported(self):
        self.write(VALID.replace('browser_channel = "chromium"', 'browser_channel = "firefox"'))
        with self.assertRaises(config_mod.ConfigError) as ctx:
            config_mod.load_config(self.path)
        self.assertIn("images.browser_channel", str(ctx.exception))

    def test_tags_min_greater_than_max_is_reported(self):
        self.write(VALID.replace("tags_min = 2", "tags_min = 5"))
        with self.assertRaises(config_mod.ConfigError) as ctx:
            config_mod.load_config(self.path)
        self.assertIn("tags_min", str(ctx.exception))

    def test_unknown_key_becomes_warning(self):
        self.write(VALID.replace("title_max_chars = 12", "title_max_chars = 12\nunknown_key = 1"))
        cfg = config_mod.load_config(self.path)
        self.assertTrue(any("unknown_key" in w for w in cfg.warnings), cfg.warnings)

    def test_multiple_errors_reported_together(self):
        broken = VALID.replace("title_max_chars = 12", "title_max_chars = 999").replace(
            "per_note = 2", "per_note = 0"
        )
        self.write(broken)
        with self.assertRaises(config_mod.ConfigError) as ctx:
            config_mod.load_config(self.path)
        message = str(ctx.exception)
        self.assertIn("title_max_chars", message)
        self.assertIn("per_note", message)

    def test_broken_toml_is_reported(self):
        self.write("[llm\nbase_url = 1")
        with self.assertRaises(config_mod.ConfigError) as ctx:
            config_mod.load_config(self.path)
        self.assertIn("格式错误", str(ctx.exception))

    def test_api_key_missing_message(self):
        self.write(VALID)
        cfg = config_mod.load_config(self.path)
        import os

        os.environ.pop("DEEPSEEK_API_KEY", None)
        with self.assertRaises(config_mod.ConfigError) as ctx:
            config_mod.resolve_api_key(cfg)
        self.assertIn("DEEPSEEK_API_KEY", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
