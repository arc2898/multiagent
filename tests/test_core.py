"""Fast, dependency-light tests for quota and provider primitives."""
import threading
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from types import SimpleNamespace
from datetime import datetime, timezone
from email.utils import format_datetime

from multiagent.messages import IMAGE_TOKENS, estimate_tokens, strip_old_images
from multiagent.providers import OpenAICompatProvider, _retry_after, _retry_from_body
from multiagent.quota import QuotaManager, parse_duration
from multiagent.shells import child_env
from multiagent.store import _derive
from multiagent.tools import Tools
from multiagent import websearch


class MessageTests(unittest.TestCase):
    def test_token_estimate_includes_output_reserve(self):
        self.assertEqual(estimate_tokens([{"role": "user", "content": "abcd"}], 8), 3)

    def test_image_cost_is_included(self):
        messages = [{"role": "user", "content": [{"type": "image", "mime": "image/png", "data": "x"}]}]
        self.assertEqual(estimate_tokens(messages, 0), IMAGE_TOKENS)

    def test_old_images_are_removed_but_recent_images_remain(self):
        messages = [
            {"role": "user", "content": [{"type": "text", "text": "one"}, {"type": "image"}]},
            {"role": "user", "content": [{"type": "text", "text": "two"}, {"type": "image"}]},
            {"role": "user", "content": [{"type": "text", "text": "three"}, {"type": "image"}]},
        ]
        strip_old_images(messages, keep=2)
        self.assertIsInstance(messages[0]["content"], str)
        self.assertIn("earlier image omitted", messages[0]["content"])
        self.assertTrue(all(any(p.get("type") == "image" for p in m["content"]) for m in messages[1:]))


class ProviderTests(unittest.TestCase):
    def test_retry_after_seconds_and_http_date(self):
        self.assertEqual(_retry_after("12.5", now=0), 12.5)
        future = datetime.fromtimestamp(10, timezone.utc)
        self.assertEqual(_retry_after(format_datetime(future, usegmt=True), now=0), 10.0)
        self.assertIsNone(_retry_after("not a date", now=0))

    def test_retry_after_body(self):
        self.assertEqual(_retry_from_body("Please retry in 12.5s"), 12.5)

    def test_http_session_is_reused_per_thread(self):
        provider = OpenAICompatProvider("test", "https://example.invalid/v1")
        first = provider._session()
        self.assertIs(first, provider._session())
        adapter = first.get_adapter("https://example.invalid")
        self.assertEqual(adapter._pool_maxsize, 8)
        other = []
        thread = threading.Thread(target=lambda: other.append(provider._session()))
        thread.start()
        thread.join()
        self.assertEqual(len(other), 1)
        self.assertIsNot(first, other[0])


class QuotaTests(unittest.TestCase):
    def test_parse_duration_units(self):
        self.assertEqual(parse_duration("1m30.5s"), 90.5)
        self.assertEqual(parse_duration("250ms"), 0.25)

    def test_actual_usage_reconciles_reserved_tokens(self):
        manager = QuotaManager({
            "provider": {"keys": ["test-key"], "limits": {"default": {"rpm": 10, "tpm": 1000}}}
        })
        slot, ticket, wait = manager.pick([("provider", "model-a")], 20)
        self.assertIsNotNone(slot)
        self.assertEqual(wait, 0)
        slot.release(ticket, 37)
        self.assertEqual(slot.day_tok, 37)
        self.assertEqual(slot.total_tok, 37)

    def test_concurrent_quota_release_is_accounted(self):
        manager = QuotaManager({"provider": {"keys": ["test-key"]}})
        errors = []

        def use_slot():
            try:
                slot, ticket, _ = manager.pick([("provider", "model")], 1)
                manager.release(slot, ticket, 2)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=use_slot) for _ in range(40)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        slot = manager.slots[("provider", "test-key", "model")]
        self.assertEqual(slot.in_flight, 0)
        self.assertEqual(slot.day_tok, 80)
        self.assertEqual(slot.total_tok, 80)

    def test_shared_limit_applies_across_models(self):
        manager = QuotaManager({
            "provider": {"keys": ["test-key"], "shared_limits": {"rpm": 1}}
        })
        slot, ticket, _ = manager.pick([("provider", "model-a")], 1)
        slot.release(ticket, 1)
        ready, _, wait = manager.status("provider", "model-b", 1)
        self.assertFalse(ready)
        self.assertGreater(wait, 0)


class SecurityTests(unittest.TestCase):
    def test_sensitive_tool_is_denied_without_approval_handler(self):
        calls = []
        tools = Tools.__new__(Tools)
        tools.settings = SimpleNamespace(auto_approve=False)
        tools.approve = None
        tools.extras = {}
        tools.t_write_file = lambda **kwargs: calls.append(kwargs) or "written"
        result = tools.call("write_file", {"path": "secret.txt", "content": "x"}, allowed=["write_file"])
        self.assertIn("approval is required", result)
        self.assertEqual(calls, [])

    def test_read_file_streams_requested_line_range(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.txt"
            path.write_text("one\ntwo\nthree\n", encoding="utf-8")
            tools = Tools.__new__(Tools)
            tools.root = Path(directory).resolve()
            self.assertEqual(tools.t_read_file("sample.txt", start_line=2, end_line=3), "2\ttwo\n3\tthree")

    def test_child_environment_filters_common_credentials(self):
        env = {
            "PATH": "/usr/bin",
            "CI": "true",
            "GEMINI_API_KEY": "secret",
            "GEMINI_API_KEY_2": "secret2",
            "HF_TOKEN": "token",
            "AWS_SECRET_ACCESS_KEY": "secret3",
            "AWS_ACCESS_KEY_ID": "secret4",
            "GOOGLE_APPLICATION_CREDENTIALS": "/tmp/gcp.json",
            "SSH_AUTH_SOCK": "/tmp/agent.sock",
            "GIT_CREDENTIALS": "secret5",
            "MULTIAGENT_PASSWORD": "vault-password",
        }
        result = child_env(env)
        self.assertEqual(result, {"PATH": "/usr/bin", "CI": "true"})

    def test_private_host_check_fails_closed_on_resolution_error(self):
        with patch.object(websearch.socket, "getaddrinfo", side_effect=OSError("dns unavailable")):
            self.assertTrue(websearch.is_private_host("unknown.example"))

    def test_fetch_rejects_redirect_to_private_host(self):
        response = SimpleNamespace(
            is_redirect=True, is_permanent_redirect=False,
            headers={"Location": "http://127.0.0.1/admin"}, close=lambda: None,
        )
        with patch.object(websearch, "is_private_host", side_effect=[False, False, True]), \
                patch.object(websearch.requests, "get", return_value=response) as get:
            result = websearch.fetch_url("https://example.com/start")
        self.assertIn("private/local", result)
        get.assert_called_once()

    def test_vault_kdf_parameters_are_bounded(self):
        with self.assertRaises(ValueError):
            _derive("password", b"salt", {"name": "scrypt", "n": 2 ** 40, "r": 8, "p": 1})
        with self.assertRaises(ValueError):
            _derive("password", b"salt", {"name": "pbkdf2", "iter": 10 ** 12})

if __name__ == "__main__":
    unittest.main()
