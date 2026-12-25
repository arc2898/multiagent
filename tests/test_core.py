"""Fast, dependency-light tests for quota and provider primitives."""
import threading
import unittest
from datetime import datetime, timezone
from email.utils import format_datetime

from multiagent.messages import IMAGE_TOKENS, estimate_tokens, strip_old_images
from multiagent.providers import OpenAICompatProvider, _retry_after, _retry_from_body
from multiagent.quota import QuotaManager, parse_duration
from multiagent.shells import child_env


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
    def test_child_environment_filters_common_credentials(self):
        env = {
            "PATH": "/usr/bin",
            "CI": "true",
            "GEMINI_API_KEY": "secret",
            "GEMINI_API_KEY_2": "secret2",
            "HF_TOKEN": "token",
            "AWS_SECRET_ACCESS_KEY": "secret3",
            "MULTIAGENT_PASSWORD": "vault-password",
        }
        result = child_env(env)
        self.assertEqual(result, {"PATH": "/usr/bin", "CI": "true"})

if __name__ == "__main__":
    unittest.main()
