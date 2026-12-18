"""OpenAI 风格聊天接口客户端（默认指向 DeepSeek）。

原版的问题：非 200 直接抛异常，而历史日志里 "Read timed out" 反复出现，
一次网络抖动就让整轮生成失败。这里补上：
- 连接/读取超时有明确默认值；
- 429/5xx/超时/连接错误做指数退避 + 抖动重试；
- 401/400 这类"重试也没用"的错误立刻失败并给出可读原因；
- 每次请求的耗时与 token 用量写进日志。
"""
from __future__ import annotations

import logging
import random
import time
from typing import Any

import requests

from .config import LLMConfig

_RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}
_CONNECT_TIMEOUT = 15.0


class LLMError(RuntimeError):
    """接口调用最终失败（已重试过）。"""


class ChatClient:
    def __init__(
        self,
        config: LLMConfig,
        api_key: str,
        *,
        logger: logging.Logger | None = None,
        session: requests.Session | None = None,
        sleep=time.sleep,
    ) -> None:
        self._config = config
        self._api_key = api_key
        self._logger = logger or logging.getLogger("xhs.llm")
        self._session = session or requests.Session()
        self._sleep = sleep
        self._url = config.base_url.rstrip("/") + "/chat/completions"

    # -- 生命周期 ---------------------------------------------------------
    def close(self) -> None:
        try:
            self._session.close()
        except Exception:
            pass

    def __enter__(self) -> "ChatClient":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    # -- 对外接口 ---------------------------------------------------------
    def chat(
        self,
        prompt: str,
        *,
        system: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> str:
        messages: list[dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        payload: dict[str, Any] = {
            "model": self._config.model,
            "messages": messages,
            "temperature": self._config.temperature if temperature is None else temperature,
        }
        if max_tokens:
            payload["max_tokens"] = max_tokens

        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        timeout = (_CONNECT_TIMEOUT, self._config.timeout)

        last_reason = "未知原因"
        for attempt in range(1, self._config.max_retries + 1):
            started = time.monotonic()
            try:
                response = self._session.post(
                    self._url, headers=headers, json=payload, timeout=timeout
                )
            except requests.RequestException as exc:
                last_reason = f"{type(exc).__name__}: {exc}"
                self._logger.warning(
                    "LLM 请求异常（第 %d/%d 次）：%s", attempt, self._config.max_retries, last_reason
                )
            else:
                elapsed = time.monotonic() - started
                if response.status_code == 200:
                    text = self._extract_content(response)
                    self._logger.debug(
                        "LLM 调用成功：%.1fs，%d 字 -> %d 字",
                        elapsed, len(prompt), len(text),
                    )
                    return text

                body = (response.text or "")[:300]
                if response.status_code not in _RETRYABLE_STATUS:
                    # 鉴权/参数错误，重试没有意义
                    raise LLMError(
                        f"接口返回 HTTP {response.status_code}，这个错误重试也不会好：{body}"
                    )
                last_reason = f"HTTP {response.status_code}: {body}"
                self._logger.warning(
                    "LLM 返回 %d（第 %d/%d 次）：%s",
                    response.status_code, attempt, self._config.max_retries, body,
                )
                wait = self._retry_after(response)
                if attempt < self._config.max_retries:
                    # 服务端给了 Retry-After 就听它的，否则走指数退避
                    self._sleep(wait if wait is not None else self._backoff_delay(attempt))
                    continue

            if attempt < self._config.max_retries:
                self._sleep(self._backoff_delay(attempt))

        raise LLMError(
            f"接口调用失败，已重试 {self._config.max_retries} 次：{last_reason}"
        )

    # -- 内部方法 ---------------------------------------------------------
    def _backoff_delay(self, attempt: int) -> float:
        base = self._config.backoff * (2 ** (attempt - 1))
        return base + random.uniform(0, base * 0.25)

    @staticmethod
    def _retry_after(response: requests.Response) -> float | None:
        """返回服务端建议的等待秒数；没有该头时返回 None（交给指数退避）。"""
        raw = response.headers.get("Retry-After", "")
        if not raw:
            return None
        try:
            return min(max(float(raw), 0.0), 30.0)
        except (TypeError, ValueError):
            return None

    def _extract_content(self, response: requests.Response) -> str:
        try:
            data = response.json()
        except ValueError as exc:
            raise LLMError(f"接口返回的不是 JSON：{(response.text or '')[:200]}") from exc

        choices = data.get("choices") or []
        if not choices:
            raise LLMError(f"接口响应里没有 choices：{str(data)[:300]}")
        message = choices[0].get("message") or {}
        content = (message.get("content") or "").strip()
        if not content:
            raise LLMError(f"接口返回内容为空：{str(data)[:300]}")

        usage = data.get("usage") or {}
        if usage:
            self._logger.debug(
                "token 用量：prompt=%s completion=%s total=%s",
                usage.get("prompt_tokens"),
                usage.get("completion_tokens"),
                usage.get("total_tokens"),
            )
        return content
