"""LLM 客户端测试：成功、可重试错误、不可重试错误、退避与超时。

全部用假 session，不打网络。
"""
from __future__ import annotations

import unittest

import requests

from src.creator.config import LLMConfig
from src.creator.llm import ChatClient, LLMError

OK_PAYLOAD = {
    "choices": [{"message": {"content": "  街头光影  "}}],
    "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
}


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text="", headers=None):
        self.status_code = status_code
        self._payload = payload
        self.text = text
        self.headers = headers or {}

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


class FakeSession:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0
        self.requests = []
        self.closed = False

    def post(self, url, headers=None, json=None, timeout=None):
        self.calls += 1
        self.requests.append({"url": url, "headers": headers, "json": json, "timeout": timeout})
        item = self.outcomes.pop(0) if self.outcomes else FakeResponse(500, text="exhausted")
        if isinstance(item, Exception):
            raise item
        return item

    def close(self):
        self.closed = True


def make_config(**overrides) -> LLMConfig:
    base = dict(
        base_url="https://api.example.com/v1",
        model="test",
        temperature=0.7,
        timeout=42.0,
        max_retries=3,
        backoff=2.0,
        api_key_env="TEST_KEY",
    )
    base.update(overrides)
    return LLMConfig(**base)


class ChatClientTests(unittest.TestCase):
    def make_client(self, outcomes, **cfg_overrides):
        self.sleeps = []
        session = FakeSession(outcomes)
        client = ChatClient(
            make_config(**cfg_overrides),
            "sk-test",
            session=session,
            sleep=self.sleeps.append,
        )
        return client, session

    def test_success_on_first_try(self):
        client, session = self.make_client([FakeResponse(200, OK_PAYLOAD)])
        self.assertEqual(client.chat("hi"), "街头光影")
        self.assertEqual(session.calls, 1)
        self.assertEqual(self.sleeps, [])

    def test_url_and_auth_header(self):
        client, session = self.make_client([FakeResponse(200, OK_PAYLOAD)])
        client.chat("hi")
        request = session.requests[0]
        self.assertEqual(request["url"], "https://api.example.com/v1/chat/completions")
        self.assertEqual(request["headers"]["Authorization"], "Bearer sk-test")

    def test_sends_configured_timeout(self):
        client, session = self.make_client([FakeResponse(200, OK_PAYLOAD)])
        client.chat("hi")
        connect, read = session.requests[0]["timeout"]
        self.assertGreater(connect, 0)
        self.assertEqual(read, 42.0)

    def test_retries_on_500_then_success(self):
        client, session = self.make_client(
            [FakeResponse(500, text="boom"), FakeResponse(200, OK_PAYLOAD)]
        )
        self.assertEqual(client.chat("hi"), "街头光影")
        self.assertEqual(session.calls, 2)
        self.assertEqual(len(self.sleeps), 1)

    def test_retries_on_timeout_then_success(self):
        client, session = self.make_client(
            [requests.Timeout("read timed out"), FakeResponse(200, OK_PAYLOAD)]
        )
        self.assertEqual(client.chat("hi"), "街头光影")
        self.assertEqual(session.calls, 2)

    def test_retries_on_429(self):
        client, session = self.make_client(
            [FakeResponse(429, text="slow down"), FakeResponse(200, OK_PAYLOAD)]
        )
        self.assertEqual(client.chat("hi"), "街头光影")
        self.assertEqual(session.calls, 2)

    def test_auth_error_fails_immediately(self):
        client, session = self.make_client([FakeResponse(401, text="bad key")])
        with self.assertRaises(LLMError) as ctx:
            client.chat("hi")
        self.assertIn("401", str(ctx.exception))
        self.assertEqual(session.calls, 1)
        self.assertEqual(self.sleeps, [])

    def test_bad_request_fails_immediately(self):
        client, session = self.make_client([FakeResponse(400, text="invalid model")])
        with self.assertRaises(LLMError):
            client.chat("hi")
        self.assertEqual(session.calls, 1)

    def test_gives_up_after_max_retries(self):
        client, session = self.make_client([FakeResponse(503, text="down")] * 5)
        with self.assertRaises(LLMError) as ctx:
            client.chat("hi")
        self.assertEqual(session.calls, 3)
        self.assertEqual(len(self.sleeps), 2)
        self.assertIn("已重试 3 次", str(ctx.exception))

    def test_backoff_grows(self):
        client, _ = self.make_client([FakeResponse(500, text="x")] * 5, backoff=2.0)
        with self.assertRaises(LLMError):
            client.chat("hi")
        # 第 1 次退避 2s，第 2 次 4s（都带 0~25% 抖动）
        self.assertGreaterEqual(self.sleeps[0], 2.0)
        self.assertLess(self.sleeps[0], 2.6)
        self.assertGreaterEqual(self.sleeps[1], 4.0)
        self.assertLess(self.sleeps[1], 5.1)

    def test_retry_after_header_is_honoured(self):
        client, _ = self.make_client(
            [
                FakeResponse(429, text="slow", headers={"Retry-After": "7"}),
                FakeResponse(200, OK_PAYLOAD),
            ]
        )
        client.chat("hi")
        self.assertEqual(self.sleeps, [7.0])

    def test_empty_content_raises(self):
        payload = {"choices": [{"message": {"content": "   "}}]}
        client, _ = self.make_client([FakeResponse(200, payload)])
        with self.assertRaises(LLMError):
            client.chat("hi")

    def test_no_choices_raises(self):
        client, _ = self.make_client([FakeResponse(200, {"choices": []})])
        with self.assertRaises(LLMError):
            client.chat("hi")

    def test_non_json_body_raises(self):
        client, _ = self.make_client([FakeResponse(200, None, text="<html>502</html>")])
        with self.assertRaises(LLMError):
            client.chat("hi")

    def test_system_prompt_included(self):
        client, session = self.make_client([FakeResponse(200, OK_PAYLOAD)])
        client.chat("hi", system="你是助手")
        messages = session.requests[0]["json"]["messages"]
        self.assertEqual(messages[0], {"role": "system", "content": "你是助手"})
        self.assertEqual(messages[-1]["role"], "user")

    def test_close_is_safe(self):
        client, session = self.make_client([FakeResponse(200, OK_PAYLOAD)])
        client.close()
        self.assertTrue(session.closed)


if __name__ == "__main__":
    unittest.main()
