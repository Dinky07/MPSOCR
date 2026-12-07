"""python3 -m unittest discover -s tests -t .   (from the pipeline folder)   (no GPU or Ollama needed)"""
import os
import sys
import tempfile
import unittest
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import model_call                                   # noqa: E402
from tests.fake_ollama import FakeOllama            # noqa: E402


class ModelCallTest(unittest.TestCase):
    def test_chat_sends_body_unchanged(self):
        body = {"model": "m", "stream": False, "format": "json", "messages": [{"role": "user", "content": "hi"}]}
        with FakeOllama({"message": {"content": '{"a": 1}'}}) as o:
            self.assertEqual(model_call.chat_content(o.url, body, 5), '{"a": 1}')
            self.assertEqual(o.requests, [("POST", "/api/chat", body)])

    def test_generate(self):
        with FakeOllama({"response": "x"}) as o:
            self.assertEqual(model_call.generate(o.url, {"model": "m"}, 5)["response"], "x")
            self.assertEqual(o.requests[0][1], "/api/generate")

    def test_loaded_version_up_unload(self):
        with FakeOllama({"models": [{"name": "qwen"}], "version": "0.9"}) as o:
            self.assertEqual([m["name"] for m in model_call.loaded(o.url)], ["qwen"])
            self.assertEqual(model_call.version(o.url), "0.9")
            self.assertTrue(model_call.is_up(o.url))
            model_call.unload(o.url, "qwen")
            self.assertEqual(o.requests[-1], ("POST", "/api/generate", {"model": "qwen", "keep_alive": 0}))

    def test_thinking_models_get_think_false(self):
        with FakeOllama({"message": {"content": "{}"}, "response": ""}) as o:
            body = {"model": "qwen3.5:9b", "messages": []}
            model_call.chat(o.url, body, 5)
            self.assertEqual(o.requests[-1][2], {"model": "qwen3.5:9b", "messages": [], "think": False})
            self.assertNotIn("think", body)                       # the caller's body is not changed
            model_call.generate(o.url, {"model": "qwen4:latest"}, 5)
            self.assertIs(o.requests[-1][2]["think"], False)
            model_call.chat(o.url, {"model": "qwen3.5:9b", "think": True}, 5)
            self.assertIs(o.requests[-1][2]["think"], True)        # the caller's own choice stands
            for m in ("qwen2.5vl:7b", "qwen3-vl:8b-instruct"):
                model_call.chat(o.url, {"model": m}, 5)
                self.assertEqual(o.requests[-1][2], {"model": m})  # other models: body unchanged

    def test_llamacpp_route(self):
        reply = {"model": "q4", "choices": [{"message": {"content": '{"a": 1}'}, "finish_reason": "stop"}],
                 "usage": {"prompt_tokens": 7, "completion_tokens": 3}}
        with FakeOllama(reply) as o:
            os.environ["MPS_OCR_LLAMACPP_URL"] = o.url
            try:
                body = {"model": "llamacpp/qwen4", "format": {"type": "object"}, "keep_alive": "5m",
                        "options": {"temperature": 0, "num_ctx": 9, "num_predict": 50},
                        "messages": [{"role": "user", "content": "read", "images": ["iVBORxx", "/9j/yy"]}]}
                r = model_call.chat("http://unused", body, 5)
                self.assertEqual(model_call.chat_content("http://unused", body, 5), '{"a": 1}')
            finally:
                del os.environ["MPS_OCR_LLAMACPP_URL"]
            method, path, sent = o.requests[0]
            self.assertEqual(path, "/v1/chat/completions")
            self.assertEqual(sent["model"], "qwen4")
            self.assertEqual(sent["max_tokens"], 50)
            self.assertEqual(sent["chat_template_kwargs"], {"enable_thinking": False})
            self.assertEqual(sent["response_format"]["json_schema"]["schema"], {"type": "object"})
            c = sent["messages"][0]["content"]
            self.assertEqual(c[0], {"type": "text", "text": "read"})
            self.assertEqual(c[1]["image_url"]["url"], "data:image/png;base64,iVBORxx")
            self.assertEqual(c[2]["image_url"]["url"], "data:image/jpeg;base64,/9j/yy")
        self.assertEqual(r["message"]["content"], '{"a": 1}')
        self.assertEqual((r["done_reason"], r["prompt_eval_count"], r["eval_count"]), ("stop", 7, 3))
        model_call.unload("http://127.0.0.1:9", "llamacpp/qwen4")      # nothing to unload, no call

    def test_down(self):
        self.assertFalse(model_call.is_up("http://127.0.0.1:9", timeout=1))
        with self.assertRaises(urllib.error.URLError):
            model_call.loaded("http://127.0.0.1:9", timeout=1)

    def test_http_error_reaches_caller(self):
        with FakeOllama({"error": "bad"}, status=400) as o:
            with self.assertRaises(urllib.error.HTTPError) as e:
                model_call.chat(o.url, {}, 5)
            self.assertEqual(e.exception.code, 400)

    def test_check_length(self):
        model_call.check_length({"done_reason": "stop"}, 10)
        with self.assertRaisesRegex(RuntimeError, "10-token cap"):
            model_call.check_length({"done_reason": "length", "eval_duration": 3e9}, 10)

    def test_image_b64(self):
        with tempfile.NamedTemporaryFile(delete=False) as f:
            f.write(b"abc")
        try:
            self.assertEqual(model_call.image_b64(f.name), "YWJj")
        finally:
            os.unlink(f.name)


if __name__ == "__main__":
    unittest.main()
