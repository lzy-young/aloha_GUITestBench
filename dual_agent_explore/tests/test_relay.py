"""Relay contracts, including the real HTTP transport against a local gateway."""
import base64
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from PIL import Image
import yaml

from dual_agent_explore.config import Config, Profile, Limits
from dual_agent_explore.models import (Budget, ChatAdapter, ResponsesAdapter, AnthropicAdapter,
    GeminiAdapter, ModelClient, ModelError, Request)


class RelayTests(unittest.TestCase):
    def test_root_version_and_full_endpoint_are_not_duplicated(self):
        for protocol, adapter, method in (
            ("openai_chat", ChatAdapter(), "chat/completions"),
            ("openai_responses", ResponsesAdapter(), "responses"),
            ("anthropic", AnthropicAdapter(), "messages"),
        ):
            for base in ("https://relay.invalid", "https://relay.invalid/v1/",
                         f"https://relay.invalid/v1/{method}/"):
                with self.subTest(protocol=protocol, base=base):
                    profile = Profile(protocol, "relay-alias", base, "KEY", normalize_base_url=True)
                    url, _, body = adapter.build(profile, Request("system", "user"), "fixture")
                    self.assertEqual(url, f"https://relay.invalid/v1/{method}")
                    self.assertEqual(body["model"], "relay-alias")

    def test_gateway_prefix_and_query_are_preserved(self):
        for base in ("https://relay.invalid/gateway", "https://relay.invalid/gateway/v1",
                     "https://relay.invalid/gateway/v1/chat/completions"):
            profile = Profile("openai_chat", "model", base + "?tenant=test", "KEY", normalize_base_url=True)
            url, _, _ = ChatAdapter().build(profile, Request("s", "u"), "fixture")
            self.assertEqual(url, "https://relay.invalid/gateway/v1/chat/completions?tenant=test")
        profile = Profile("openai_chat", "model", "https://relay.invalid/v2", "KEY", normalize_base_url=True)
        self.assertEqual(ChatAdapter().build(profile, Request("s", "u"), "fixture")[0],
                         "https://relay.invalid/v2/chat/completions")

    def test_custom_endpoint_and_existing_unnormalized_profiles(self):
        profile = Profile("openai_chat", "model", "https://relay.invalid/root", "KEY",
                          endpoint_url="https://relay.invalid/custom/inference?route=test")
        self.assertEqual(ChatAdapter().build(profile, Request("s", "u"), "fixture")[0], profile.endpoint_url)
        profile.endpoint_url = None
        self.assertEqual(ChatAdapter().build(profile, Request("s", "u"), "fixture")[0],
                         "https://relay.invalid/root/chat/completions")

    def test_gemini_relay_streaming_query_and_version(self):
        profile = Profile("gemini", "model", "https://relay.invalid?tenant=test", "KEY",
                          normalize_base_url=True, options={"stream": True})
        url, _, _ = GeminiAdapter().build(profile, Request("s", "u"), "fixture")
        self.assertEqual(url, "https://relay.invalid/v1beta/models/model:streamGenerateContent?tenant=test&alt=sse")

    def test_auth_override_retains_version_headers_and_never_duplicates_keys(self):
        for auth_type, auth_header, value in (("auto", "x-api-key", "fixture"),
                ("bearer", "Authorization", "Bearer fixture"),
                ("x-goog-api-key", "x-goog-api-key", "fixture")):
            with self.subTest(auth_type=auth_type):
                observed = []
                profile = Profile("anthropic", "alias", "https://relay.invalid", "RELAY_KEY",
                                  normalize_base_url=True, auth_type=auth_type, headers={"X-Route": "test"})
                def transport(url, headers, body, timeout):
                    observed.append(headers)
                    return {"content": [{"type": "text", "text": "{}"}], "model": "actual-relay"}
                with patch.dict(os.environ, {}, clear=True):
                    client = ModelClient(profile, Budget(Limits()), transport=transport, api_keys={"RELAY_KEY": "fixture"})
                    client.call(Request("s", "u"))
                self.assertEqual(observed[0][auth_header], value)
                self.assertEqual(observed[0]["anthropic-version"], "2023-06-01")
                self.assertEqual(observed[0]["X-Route"], "test")
                self.assertEqual(sum(k.lower() in ("authorization", "x-api-key", "x-goog-api-key")
                                     for k in observed[0]), 1)
                self.assertNotIn("fixture", json.dumps(client.records))

    def test_aloha_key_names_and_model_alias_file_environment_precedence(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {}, clear=True):
            root = Path(temp)
            (root / "api_keys.json").write_text(json.dumps({"OPENAI_API_KEY": "fixture",
                "OPENAI_BASE_URL": "https://relay.invalid/v1", "OPENAI_MODEL": "file-alias",
                "RELAY_ENDPOINT": "https://relay.invalid/custom"}), encoding="utf-8")
            data = {"explorer_model": "relay", "detector_model": "relay", "profiles": {"relay": {
                "adapter": "openai_chat", "model": "default-alias", "model_env": "OPENAI_MODEL",
                "base_url": "https://default.invalid/v1", "base_url_env": "OPENAI_BASE_URL",
                "api_key_env": "OPENAI_API_KEY", "normalize_base_url": True,
                "endpoint_url_env": "RELAY_ENDPOINT"}}}
            path = root / "config.yaml"
            path.write_text(yaml.safe_dump(data), encoding="utf-8")
            config = Config(path)
            self.assertEqual(config.profiles["relay"].model, "file-alias")
            self.assertEqual(config.profiles["relay"].base_url, "https://relay.invalid/v1")
            self.assertEqual(config.profiles["relay"].endpoint_url, "https://relay.invalid/custom")
            self.assertTrue(config.credentials_present()["explorer"])
            self.assertNotIn("fixture", json.dumps(config.snapshot()))
            os.environ["OPENAI_MODEL"] = "env-alias"
            self.assertEqual(Config(path).profiles["relay"].model, "env-alias")

    def test_actual_http_preserves_relay_image_auth_model_and_failure_evidence(self):
        observed = []
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                observed.append((self.path, self.headers["Authorization"], body))
                unauthorized = body["model"] == "auth-error"
                payload = {"error": "rejected"} if unauthorized else {"model": "gateway-actual-model",
                    "choices": [{"message": {"content": '{"ok":true}'}, "finish_reason": "stop"}]}
                data = json.dumps(payload).encode()
                self.send_response(401 if unauthorized else 200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {}, clear=True):
                image = Path(temp) / "image.png"
                Image.new("RGB", (10, 20), "white").save(image)
                profile = Profile("openai_chat", "gateway-model-alias", f"http://127.0.0.1:{server.server_port}",
                                  "OPENAI_API_KEY", normalize_base_url=True)
                client = ModelClient(profile, Budget(Limits()), api_keys={"OPENAI_API_KEY": "fixture-key"})
                response = client.call(Request("s", "u", [str(image)]))
                self.assertEqual(observed[0][0], "/v1/chat/completions")
                self.assertEqual(observed[0][1], "Bearer fixture-key")
                self.assertEqual(observed[0][2]["model"], "gateway-model-alias")
                encoded = observed[0][2]["messages"][1]["content"][1]["image_url"]["url"].split(",")[1]
                self.assertEqual(base64.b64decode(encoded), image.read_bytes())
                self.assertEqual(response.model, "gateway-actual-model")
                profile.model = "auth-error"
                with self.assertRaisesRegex(ModelError, "HTTP 401"):
                    client.call(Request("s", "u"))
                self.assertEqual(len(observed), 2)  # No retry or fallback on auth failure.
                self.assertNotIn("fixture-key", json.dumps(client.records))
                self.assertEqual(client.records[-1]["status"], "error")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
