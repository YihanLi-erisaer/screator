from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from screator import events
from screator.translation.config import DEFAULTS, validate, from_env
from screator.translation.service import translate, isolated_request, execution_slot
from screator.translation.types import TranslationError
from screator.translation.runtime import manifest
from screator.translation import deepl_provider
from screator.translation.preprocessing import remove_link_sentences


class DescriptionCleanupTests(unittest.TestCase):
    def test_removes_whole_link_sentences_and_preserves_neighbors(self):
        cases = (
            ("First sentence. Visit https://example.com/page for more. Last sentence!",
             "First sentence. Last sentence!"),
            ("第一句。详情见https://example.com/page。最后一句！", "第一句。最后一句！"),
            ("Keep this! Follow https://a.example/x and https://b.example/y? Done.",
             "Keep this! Done."),
            ("Keep. [Watch here](https://example.com/video). Next.", "Keep. Next."),
            ('Keep. Visit "https://example.com". Next.', "Keep. Next."),
            ("Keep. See www.example.com/a. Next.", "Keep. Next."),
            ("Keep. Download FTP://example.com/file.zip now! Next.", "Keep. Next."),
            ("Keep. Details: HTTPS://example.com/a.b?x=1&y=2! Next.", "Keep. Next."),
            ("Keep this line\nMore at https://example.com\nKeep this too", "Keep this line\nKeep this too"),
            ("Paragraph one.\n\nhttps://example.com\nhttps://example.org\n\nParagraph two.",
             "Paragraph one.\n\nParagraph two."),
            ("See https://example.com for more", ""),
            ("https://example.com", ""),
        )
        for source, expected in cases:
            with self.subTest(source=source):
                self.assertEqual(remove_link_sentences(source), expected)

    def test_text_without_links_is_preserved(self):
        source = "Version 2.0.\n\nKeep the M2A1, numbers 123 and original  spacing."
        self.assertEqual(remove_link_sentences(source), source)

    def test_failed_task_description_standalone_social_links(self):
        source = ("Welcome back to the Daily Aviation.\n\n"
                  "Don't forget to subscribe us on Facebook or Twitter.\n"
                  "https://www.facebook.com/DailyAviationArchive\n"
                  "https://twitter.com/DailyMDA\n\n"
                  "You have a question? Send us a message.")
        self.assertEqual(remove_link_sentences(source),
                         "Welcome back to the Daily Aviation.\n\n"
                         "Don't forget to subscribe us on Facebook or Twitter.\n\n"
                         "You have a question? Send us a message.")


class TranslationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.settings = SimpleNamespace(**DEFAULTS, translation_root=Path(self.temp.name), deepl_auth_key="test-key")

    def translate(self, fn, **kwargs):
        return translate(self.settings, "Original", "Description", "en", 80, 1000, request_fn=fn, **kwargs)

    @staticmethod
    def successful(payload, deadline):
        return {"title": "标题", "description": "简介", "provider": payload["provider"]}

    def test_default_local_does_not_even_read_credentials(self):
        self.settings.deepl_key_provider = Mock(side_effect=AssertionError("must not read vault"))
        calls = Mock(side_effect=self.successful)
        result = self.translate(calls)
        self.assertEqual(result.provider, "local_llm")
        self.assertEqual(calls.call_count, 1)
        self.settings.deepl_key_provider.assert_not_called()

    def test_queue_wait_does_not_consume_translation_budget(self):
        # Direct config keeps this regression fast while retaining production's
        # distinction between the local request and total flow deadlines.
        config = {**DEFAULTS, "local_llm_timeout_seconds": 1,
                  "translation_total_timeout_seconds": 2,
                  "translation_fallback_enabled": False}
        seen = {}
        attempting = threading.Event()
        def request(payload, deadline):
            seen["remaining"] = deadline - time.monotonic()
            return self.successful(payload, deadline)
        def queued():
            try:
                attempting.set()
                seen["result"] = self.translate(request, config=config)
            except Exception as exc:
                seen["error"] = exc
        with execution_slot(self.settings.translation_root):
            thread = threading.Thread(target=queued)
            thread.start()
            self.assertTrue(attempting.wait(1))
            time.sleep(1.2)
            self.assertNotIn("remaining", seen)
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertNotIn("error", seen)
        self.assertEqual(seen["result"].provider, "local_llm")
        self.assertGreater(seen["remaining"], 1.5)

    def test_both_fallback_directions_are_bounded(self):
        for primary in ("local_llm", "deepl"):
            with self.subTest(primary=primary):
                self.settings.translation_primary = primary
                seen = []
                def request(payload, deadline):
                    seen.append(payload["provider"])
                    if payload["provider"] == primary:
                        raise TranslationError("UNAVAILABLE", "服务不可用")
                    return self.successful(payload, deadline)
                result = self.translate(request)
                self.assertEqual(seen, [primary, "deepl" if primary == "local_llm" else "local_llm"])
                self.assertTrue(result.fallback_used)
                self.assertEqual(result.fallback_reason, "UNAVAILABLE")

    def test_disabled_fallback_and_double_failure(self):
        for enabled, count in ((False, 1), (True, 2)):
            self.settings.translation_fallback_enabled = enabled
            fn = Mock(side_effect=TranslationError("UNAVAILABLE", "失败"))
            with self.assertRaises(TranslationError) as raised:
                self.translate(fn)
            self.assertEqual(fn.call_count, count)
            self.assertEqual(len(raised.exception.attempts), count)

    def test_deepl_success_does_not_call_local(self):
        self.settings.translation_primary = "deepl"
        fn = Mock(side_effect=self.successful)
        self.assertEqual(self.translate(fn).provider, "deepl")
        self.assertEqual(fn.call_count, 1)

    def test_missing_key_is_not_a_fake_success(self):
        self.settings.deepl_auth_key = ""
        self.settings.translation_primary = "deepl"
        result = self.translate(self.successful)
        self.assertEqual(result.provider, "local_llm")
        self.assertEqual(result.fallback_reason, "CREDENTIAL_MISSING")

    def test_chinese_and_empty_skip_all_services(self):
        fn = Mock(side_effect=AssertionError())
        for title, description, lang in (("原文", "简介", "zh-Hant"), ("", "", "en")):
            result = translate(self.settings, title, description, lang, 80, 1000, request_fn=fn)
            self.assertEqual(result.provider, "none")
        fn.assert_not_called()

    def test_retry_limited_to_two_and_pair_input_preserved(self):
        calls = []
        def request(payload, deadline):
            calls.append(payload)
            if payload["provider"] == "local_llm":
                raise TranslationError("OUTPUT_INVALID", "坏格式", retryable=True)
            return self.successful(payload, deadline)
        result = self.translate(request)
        self.assertEqual([p["provider"] for p in calls], ["local_llm", "local_llm", "deepl"])
        self.assertEqual(calls[0]["source"], calls[-1]["source"])
        self.assertEqual(result.title, "标题")

    def test_cancel_does_not_fallback_or_save_late_result(self):
        cancel = threading.Event()
        calls = Mock(side_effect=lambda payload, deadline: (cancel.set(), self.successful(payload, deadline))[1])
        with events.task_context("task", cancel, lambda *a: None):
            with self.assertRaises(events.Cancelled):
                self.translate(calls)
        self.assertEqual(calls.call_count, 1)

    def test_input_error_never_falls_back(self):
        fn = Mock(side_effect=TranslationError("INPUT_INVALID", "输入过长"))
        with self.assertRaises(TranslationError):
            self.translate(fn)
        self.assertEqual(fn.call_count, 1)

    def test_empty_output_rejected_and_title_clamped(self):
        fn = Mock(return_value={"title": "", "description": "", "provider": "local_llm"})
        with self.assertRaises(TranslationError):
            self.translate(fn)
        result = self.translate(lambda p, d: {"title": "字"*100, "description": "简介", "provider": p["provider"]})
        self.assertEqual(len(result.title), 80)

    def test_input_truncation_recorded(self):
        fn = Mock(side_effect=self.successful)
        result = translate(self.settings, "Title", "x"*2000, "en", 80, 200, request_fn=fn)
        self.assertTrue(result.input_truncated)
        self.assertEqual(len(fn.call_args.args[0]["source"]["description"]), 400)

    def test_link_cleanup_applies_before_truncation_and_to_fallback(self):
        seen = []
        def request(payload, deadline):
            seen.append(payload["source"].copy())
            if payload["provider"] == "local_llm":
                raise TranslationError("UNAVAILABLE", "服务不可用")
            return self.successful(payload, deadline)
        source = "Keep. " + "Visit " + "x" * 500 + " https://example.com for details. Next."
        result = translate(self.settings, "Title", source, "en", 80, 200, request_fn=request)
        self.assertEqual([item["description"] for item in seen], ["Keep. Next."] * 2)
        self.assertEqual([item["title"] for item in seen], ["Title"] * 2)
        self.assertFalse(result.input_truncated)

    def test_chinese_description_is_cleaned_without_request(self):
        fn = Mock(side_effect=AssertionError("must not translate"))
        result = translate(self.settings, "标题", "保留。访问https://example.com。结束。", "zh", 80, 1000, request_fn=fn)
        self.assertEqual(result.description, "保留。结束。")
        fn.assert_not_called()

    def test_description_removed_entirely_does_not_require_nonempty_translation(self):
        fn = Mock(return_value={"title": "译文", "description": "", "provider": "local_llm"})
        result = translate(self.settings, "Title", "Visit https://example.com.", "en", 80, 1000, request_fn=fn)
        self.assertEqual(result.description, "")
        self.assertEqual(fn.call_args.args[0]["source"]["description"], "")
        result = translate(self.settings, "", "https://example.com", "en", 80, 1000, request_fn=fn)
        self.assertEqual(result.skipped_reason, "empty")
        self.assertEqual(fn.call_count, 1)

    def test_invalid_addresses_and_booleans(self):
        for address in ("https://127.0.0.1:10", "http://localhost:11434", "http://127.0.0.1:2@evil.com:80", "http://10.0.0.1:11434", "http://127.0.0.1:11434/path"):
            with self.subTest(address=address), self.assertRaises(Exception):
                validate({"local_llm_mode": "external", "local_llm_base_url": address})
        with self.assertRaises(Exception):
            validate({"translation_fallback_enabled": "false"})
        with patch.dict("os.environ", {"TRANSLATION_FALLBACK_ENABLED": "false"}, clear=True):
            self.assertIs(from_env()["translation_fallback_enabled"], False)

    def test_default_budget_has_headroom_for_hybrid_local_inference(self):
        self.assertGreaterEqual(DEFAULTS["local_llm_timeout_seconds"], 300)
        self.assertGreaterEqual(
            DEFAULTS["translation_total_timeout_seconds"],
            DEFAULTS["local_llm_timeout_seconds"] + 90,
        )

    def test_custom_timeout_budgets_are_validated(self):
        value = validate({"local_llm_timeout_seconds": 240,
                          "translation_total_timeout_seconds": 360})
        self.assertEqual(value["local_llm_timeout_seconds"], 240)
        self.assertEqual(value["translation_total_timeout_seconds"], 360)
        for custom in ({"local_llm_timeout_seconds": 14},
                       {"local_llm_timeout_seconds": 601,
                        "translation_total_timeout_seconds": 700},
                       {"translation_total_timeout_seconds": 1201},
                       {"local_llm_timeout_seconds": 300,
                        "translation_total_timeout_seconds": 300},
                       {"local_llm_timeout_seconds": 120.5,
                        "translation_total_timeout_seconds": 180}):
            with self.subTest(custom=custom), self.assertRaises(Exception):
                validate(custom)

    def test_deepl_whole_pair_and_exceptions(self):
        translator = Mock()
        translator.get_usage.return_value.any_limit_reached = False
        translator.translate_text.side_effect = [SimpleNamespace(text="标题", detected_source_lang="EN"), SimpleNamespace(text="简介", detected_source_lang="EN")]
        payload = {"key": "test", "source": {"title": "title", "description": "description", "source_lang": "en"}}
        with patch.object(deepl_provider.deepl, "Translator", return_value=translator):
            result = deepl_provider.translate(payload)
        self.assertEqual(result["title"], "标题")
        self.assertEqual(translator.translate_text.call_count, 2)
        translator.close.assert_called_once()
        import deepl
        for error, code in ((deepl.AuthorizationException("bad"), "AUTH_FAILED"),
                            (deepl.QuotaExceededException("quota"), "QUOTA_EXCEEDED"),
                            (deepl.TooManyRequestsException("rate"), "RATE_LIMITED")):
            with patch.object(deepl_provider.deepl, "Translator", side_effect=error), self.assertRaises(TranslationError) as raised:
                deepl_provider.translate(payload)
            self.assertEqual(raised.exception.code, code)


class LocalHttpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.delay = 0
        self.ready_delay = 0
        self.content = None
        self.done_reason = "stop"
        self.gpu_size = None
        self.model_size = None
        self.last_body = None
        self.bodies = []
        self.model_name = manifest()["model"]["name"]
        self.model_digest = manifest()["model"]["digest"]
        owner = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def respond(self, value):
                body=json.dumps(value).encode()
                try:
                    self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError): pass
            def do_GET(self):
                if self.path == "/api/version":
                    time.sleep(owner.ready_delay)
                self.respond({"version": "test"} if self.path == "/api/version" else
                             {"models": [{"name": owner.model_name, "digest": owner.model_digest,
                                          **({"size_vram": owner.gpu_size} if self.path == "/api/ps" and owner.gpu_size is not None else {}),
                                          **({"size": owner.model_size} if self.path == "/api/ps" and owner.model_size is not None else {})}]})
            def do_POST(self):
                owner.last_body=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                owner.bodies.append(owner.last_body)
                if owner.content is not None:
                    content = owner.content
                elif owner.last_body["format"]["required"] == ["translation"]:
                    source = json.loads(owner.last_body["messages"][1]["content"])
                    content = json.dumps({"translation": "译文" if source["text"] == "Title" else "正文"})
                else:
                    content = json.dumps({"title": "译文", "description": "正文"})
                time.sleep(owner.delay)
                self.respond({"done": True, "done_reason": owner.done_reason, "message": {"content": content}})
        self.server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.addCleanup(self.server.server_close);self.addCleanup(self.server.shutdown)
        self.config={**DEFAULTS,"local_llm_mode":"external","local_llm_base_url":f"http://127.0.0.1:{self.server.server_port}"}
        self.payload={"provider":"local_llm","root":self.temp.name,"config":self.config,"source":{"title":"Title","description":"Body","source_lang":"en"}}

    def test_real_request_subprocess_uses_structured_no_thinking_request(self):
        result=isolated_request(self.payload,time.monotonic()+10)
        self.assertEqual(result["title"],"译文")
        self.assertEqual(result["description"], "正文")
        self.assertFalse(self.last_body["think"])
        self.assertFalse(self.last_body["stream"])
        self.assertEqual(self.last_body["format"]["required"], ["translation"])
        self.assertEqual([json.loads(body["messages"][1]["content"]) for body in self.bodies],
                         [{"text": "Title"}, {"text": "Body"}])

    def test_hy_mt3_skips_empty_description_without_requesting_translation(self):
        self.payload["source"]["description"] = ""
        result = isolated_request(self.payload, time.monotonic() + 10)
        self.assertEqual(result["description"], "")
        self.assertEqual(len(self.bodies), 1)

    def test_hy_mt3_rejects_omitted_timestamp_even_if_json_is_valid(self):
        self.payload["source"]["description"] = "At 00:42 we turn it off."
        with self.assertRaises(TranslationError) as raised:
            isolated_request(self.payload, time.monotonic() + 10)
        self.assertEqual(raised.exception.code, "OUTPUT_INVALID")
        self.assertTrue(raised.exception.retryable)

    def test_description_with_links_reaches_model_without_link_sentences(self):
        settings = SimpleNamespace(**DEFAULTS, translation_root=Path(self.temp.name), deepl_auth_key="")
        result = translate(settings, "Title", "Body. Follow https://example.com for more.",
                           "en", 80, 1000, config=self.config)
        source = json.loads(self.last_body["messages"][1]["content"])
        self.assertEqual(source, {"text": "Body."})
        self.assertEqual(result.description, "正文")
        self.assertFalse(result.fallback_used)

    def test_legacy_model_snapshot_keeps_its_original_digest(self):
        for model_name, digest in manifest()["compatible_models"].items():
            with self.subTest(model=model_name):
                self.model_name = self.config["local_llm_model"] = model_name
                self.model_digest = self.payload["expected_digest"] = digest
                self.assertEqual(isolated_request(self.payload, time.monotonic() + 10)["model_digest"], digest)
                self.assertEqual(self.last_body["format"]["required"], ["title", "description"])

    def test_reports_actual_inference_device_from_ollama(self):
        self.gpu_size = 1024
        result = isolated_request(self.payload, time.monotonic() + 10)
        self.assertEqual(result["inference_device"], "Apple GPU (Metal)" if sys.platform == "darwin" else "GPU")
        self.gpu_size = 0
        self.assertEqual(isolated_request(self.payload, time.monotonic() + 10)["inference_device"], "CPU")

    def test_cpu_backend_is_sent_to_external_service(self):
        self.config["local_llm_backend"] = "cpu"
        isolated_request(self.payload, time.monotonic() + 10)
        self.assertEqual(self.last_body["options"]["num_gpu"], 0)

    def test_actual_hybrid_allocation_is_reported_without_guessing_vendor(self):
        self.gpu_size = 1024
        self.model_size = 2048
        result = isolated_request(self.payload, time.monotonic() + 10)
        self.assertEqual(result["inference_device"],
                         ("Apple GPU (Metal)" if sys.platform == "darwin" else "GPU") + " + CPU")
        self.assertNotIn("num_gpu", self.last_body["options"])

    def test_local_timeout_starts_after_service_is_ready(self):
        self.ready_delay = 1.4
        self.delay = .3
        settings = SimpleNamespace(**DEFAULTS, translation_root=Path(self.temp.name), deepl_auth_key="")
        config = {**self.config, "local_llm_timeout_seconds": 1,
                  "translation_total_timeout_seconds": 6,
                  "translation_fallback_enabled": False}
        result = translate(settings, "Title", "Body", "en", 80, 1000, config=config)
        self.assertEqual(result.provider, "local_llm")
        self.assertEqual(result.attempts[0]["code"], "OK")

    def test_invalid_json_extra_fields_and_truncation_rejected(self):
        for content in ("```json\n{}\n```", '{}', '{"translation":""}', '{"translation":"a","extra":"c"}'):
            self.content=content
            with self.subTest(content=content), self.assertRaises(TranslationError) as raised:
                isolated_request(self.payload,time.monotonic()+10)
            self.assertEqual(raised.exception.code,"OUTPUT_INVALID")
        self.content='{"translation":"a"}'
        self.done_reason="length"
        with self.assertRaises(TranslationError): isolated_request(self.payload,time.monotonic()+10)

    def test_hard_timeout_and_cancellation_kill_waiting_request(self):
        self.delay=2
        tick=time.monotonic()
        with self.assertRaises(TranslationError) as raised:
            isolated_request(self.payload,tick+.4)
        self.assertEqual(raised.exception.code,"TIMEOUT")
        self.assertLess(time.monotonic()-tick,2)
        cancel=threading.Event();timer=threading.Timer(.4,cancel.set);timer.start()
        with events.task_context("test",cancel,lambda *a:None), self.assertRaises(events.Cancelled):
            isolated_request(self.payload,time.monotonic()+10)
        timer.join()

    def test_digest_mismatch_never_infers(self):
        self.payload["expected_digest"]="wrong"
        with self.assertRaises(TranslationError) as raised:
            isolated_request(self.payload,time.monotonic()+10)
        self.assertEqual(raised.exception.code,"MODEL_DIGEST_MISMATCH")
        self.assertIsNone(self.last_body)
