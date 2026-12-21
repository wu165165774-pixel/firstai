from __future__ import annotations

import unittest

from app.llm.retry_policy import is_insufficient_balance_error


class ProviderStatusError(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__(f"provider returned {status_code}")
        self.status_code = status_code


class LLMRetryPolicyTests(unittest.TestCase):
    def test_http_402_is_not_automatically_retryable(self) -> None:
        self.assertTrue(is_insufficient_balance_error(ProviderStatusError(402)))

    def test_rate_limits_and_transient_errors_keep_the_retry_path(self) -> None:
        self.assertFalse(is_insufficient_balance_error(ProviderStatusError(429)))
        self.assertFalse(is_insufficient_balance_error(TimeoutError("timeout")))
        self.assertTrue(is_insufficient_balance_error("Error code: 402 - Insufficient Balance"))

    def test_wrapped_provider_error_is_found_without_unbounded_traversal(self) -> None:
        wrapped = RuntimeError("workflow agent failed")
        wrapped.__cause__ = ProviderStatusError(402)
        self.assertTrue(is_insufficient_balance_error(wrapped))

    def test_cyclic_exception_chain_terminates(self) -> None:
        first = RuntimeError("first")
        second = RuntimeError("second")
        first.__cause__ = second
        second.__cause__ = first
        self.assertFalse(is_insufficient_balance_error(first))
