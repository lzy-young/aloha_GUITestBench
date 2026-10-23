"""Configuration integration: local keys, CLI precedence and credential isolation."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import yaml

from dual_agent_explore.config import Config
from dual_agent_explore.models import Budget, ModelClient, Request
from dual_agent_explore.cli import main


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.path = self.root / "config.yaml"
        self.data = {
            "explorer_model": "test", "detector_model": "test", "api_keys_file": "api_keys.json",
            "profiles": {"test": {"adapter": "openai_chat", "model": "test-model",
                "base_url": "https://model.invalid/v1", "api_key_env": "TEST_API_KEY",
                "base_url_env": "TEST_BASE_URL"}},
            "app": "test", "output": "test-output", "adb_path": "test-adb",
            "console_port": 5558, "grpc_port": 8558,
            "max_actions": 15, "max_runtime_minutes": 4,
            "llm_timeout": 30, "llm_max_retry": 1,
            "experience_retrieve_min_sim": 0.8,
        }
        self.env = patch.dict(os.environ, {}, clear=True)
        self.env.start()
        self.save()

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def save(self):
        self.path.write_text(yaml.safe_dump(self.data), encoding="utf-8")

    def write_keys(self, data):
        (self.root / "api_keys.json").write_text(json.dumps(data), encoding="utf-8")

    def test_flat_yaml_and_role_specific_settings(self):
        self.data.update(explorer_max_tokens=4096, detector_max_tokens=1024)
        self.save()
        config = Config(self.path, {"max_actions": 3})
        self.assertEqual(config.run.console_port, 5558)
        self.assertEqual(config.run.app, "test")
        self.assertEqual(config.limits.max_actions, 3)
        self.assertEqual(config.limits.runtime_seconds, 240)
        self.assertEqual(config.memory["threshold"], 0.8)
        self.assertEqual(config.profiles[config.roles["explorer"]].max_output_tokens, 4096)
        self.assertEqual(config.profiles[config.roles["detector"]].max_output_tokens, 1024)
        self.assertEqual(config.profiles[config.roles["detector"]].timeout, 30)
        self.assertEqual(config.profiles[config.roles["detector"]].retries, 1)

    def test_task_memory_budget_loads_and_rejects_unknown_or_invalid_settings(self):
        self.data["task_memory"] = {"prompt_max_chars": 1200}
        self.save()
        config = Config(self.path)
        self.assertEqual(config.task_memory.prompt_max_chars, 1200)
        self.assertEqual(config.snapshot()["task_memory"], {
            "prompt_max_chars": 1200, "facts_max_chars": 8000, "detail_max_chars": 10000,
            "detail_max_records": 3, "mode": "exact", "review_max_chars": 24000,
            "local_reflection": True, "recovery_enabled": True})
        self.assertEqual(config.memory["top_k"], 3)
        for settings in ({"prompt_max_chars": True}, {"prompt_max_chars": 100}, {"max_tokens": 1200},
                         {"recovery_enabled": "false"}):
            self.data["task_memory"] = settings
            self.save()
            with self.subTest(settings=settings), self.assertRaises((TypeError, ValueError)):
                Config(self.path)

    def test_local_credentials_relative_to_yaml_and_not_exported(self):
        self.write_keys({"TEST_API_KEY": "local-fixture", "TEST_BASE_URL": "https://proxy.invalid/v1"})
        config = Config(self.path)
        self.assertEqual(config.credentials_present(), {"explorer": True, "detector": True})
        self.assertEqual(config.profiles["test"].base_url, "https://proxy.invalid/v1")
        self.assertNotIn("TEST_API_KEY", os.environ)
        self.assertNotIn("local-fixture", json.dumps(config.snapshot()))

    def test_input_settings_load_and_validate(self):
        self.data["input"] = {"mode": "original", "decision_max_chars": 1200}
        self.save()
        config = Config(self.path)
        self.assertEqual(config.input.mode, "original")
        self.assertEqual(config.snapshot()["input"]["decision_max_chars"], 1200)
        self.data["input"]["mode"] = "compact"
        self.save()
        self.assertEqual(Config(self.path).snapshot()["input"]["mode"], "readable")
        for value in ({"mode": "invalid"}, {"step_detection_max_chars": True}, {"unknown": 1}):
            self.data["input"] = value
            self.save()
            with self.assertRaises((TypeError, ValueError)):
                Config(self.path)

    def test_environment_overrides_local_key_and_endpoint(self):
        self.write_keys({"TEST_API_KEY": "local-fixture", "TEST_BASE_URL": "https://local.invalid/v1"})
        os.environ.update(TEST_API_KEY="env-fixture", TEST_BASE_URL="https://env.invalid/v1")
        config = Config(self.path)
        observed = []
        def transport(url, headers, body, timeout):
            observed.append((url, headers["Authorization"]))
            return {"model": "fixture", "choices": [{"message": {"content": '{"ok":true}'}, "finish_reason": "stop"}]}
        client = ModelClient(config.profiles["test"], Budget(config.limits), transport=transport, api_keys=config.api_keys)
        client.call(Request("test", "test"))
        self.assertEqual(observed, [("https://env.invalid/v1/chat/completions", "Bearer env-fixture")])
        self.assertNotIn("env-fixture", json.dumps(client.records))

    def test_local_key_reaches_transport_without_environment_variable(self):
        self.write_keys({"TEST_API_KEY": "local-fixture"})
        config = Config(self.path)
        observed = []
        def transport(url, headers, body, timeout):
            observed.append(headers["Authorization"])
            return {"model": "fixture", "choices": [{"message": {"content": '{"ok":true}'}, "finish_reason": "stop"}]}
        client = ModelClient.for_role(config, "explorer", Budget(config.limits))
        client.transport = transport
        client.call(Request("test", "test"))
        self.assertEqual(observed, ["Bearer local-fixture"])
        self.assertEqual(client.role, "explorer")

    def test_missing_keys_allow_config_and_environment_checks(self):
        config = Config(self.path)
        self.assertEqual(config.credentials_present(), {"explorer": False, "detector": False})

    def test_old_json_configs_still_work(self):
        for name, model in (("ds_v41_flash", "deepseek-flash"), ("qwen_38_max", "qwen3.8-max")):
            with self.subTest(profile=name):
                value = {
                    "profiles": {name: {"adapter": "openai_chat", "model": model,
                        "base_url": "https://legacy.invalid/v1", "api_key_env": "TEST_API_KEY",
                        "vision": True, "max_output_tokens": 4096}},
                    "roles": {"explorer": name, "detector": name},
                    "limits": {"max_actions": 200},
                    "memory": {"db_dir": "experience_db", "chroma_dir": ".chroma",
                        "threshold": 0.75, "top_k": 3},
                }
                path = self.root / (name + ".json")
                path.write_text(json.dumps(value), encoding="utf-8")
                config = Config(path)
                self.assertEqual(config.limits.max_actions, 200)
                self.assertIsNone(config.api_keys_path)
                self.assertEqual(config.roles, value["roles"])
                self.assertEqual(config.profiles[name].model, model)
                self.assertEqual(config.profiles[name].base_url, "https://legacy.invalid/v1")
                self.assertEqual(config.memory, value["memory"])

    def test_json_can_opt_into_separate_local_keys(self):
        self.write_keys({"TEST_API_KEY": "local-fixture"})
        path = self.root / "config.json"
        path.write_text(json.dumps(self.data), encoding="utf-8")
        self.assertTrue(Config(path).credentials_present()["explorer"])

    def test_default_and_environment_config_selection(self):
        self.assertEqual(Config().path.name, "config.yaml")
        os.environ["DUAL_AGENT_CONFIG"] = str(self.path)
        self.assertEqual(Config().run.app, "test")

    def test_check_config_resolves_cli_without_device_api_or_secret_output(self):
        self.write_keys({"TEST_API_KEY": "local-fixture"})
        stream = io.StringIO()
        with patch("dual_agent_explore.cli.smoke_models") as smoke, \
             patch("dual_agent_explore.cli.ExplorationSession") as session, redirect_stdout(stream):
            code = main(["--config", str(self.path), "--check_config", "--app", "cli-app",
                         "--console_port", "5560", "--max_actions", "7", "--max_runtime_minutes", "2"])
        self.assertEqual(code, 0)
        smoke.assert_not_called()
        session.assert_not_called()
        result = json.loads(stream.getvalue())
        self.assertEqual(result["config"]["run"]["app"], "cli-app")
        self.assertEqual(result["config"]["run"]["console_port"], 5560)
        self.assertEqual(result["config"]["run"]["adb_path"], "test-adb")
        self.assertEqual(result["config"]["limits"]["max_actions"], 7)
        self.assertEqual(result["config"]["limits"]["runtime_seconds"], 120)
        self.assertEqual(result["request_endpoints"]["explorer"], "https://model.invalid/v1/chat/completions")
        self.assertNotIn("local-fixture", stream.getvalue())

    def test_invalid_keys_and_misspelled_fields_fail_explicitly(self):
        self.write_keys({"TEST_API_KEY": 123})
        with self.assertRaisesRegex(ValueError, "string values"):
            Config(self.path)
        (self.root / "api_keys.json").unlink()
        self.data["explorer_modle"] = "test"
        self.save()
        with self.assertRaisesRegex(ValueError, "explorer_modle"):
            Config(self.path)

    def test_minimal_config_uses_builtin_models_and_original_limits(self):
        self.data = {"explorer_model": "qwen_38_max", "detector_model": "qwen_38_max"}
        self.save()
        config = Config(self.path)
        self.assertEqual(config.profiles[config.roles["explorer"]].model, "qwen3.8-max")
        for role in ("explorer", "detector"):
            profile = config.profiles[config.roles[role]]
            self.assertTrue(profile.json_mode)
            from dual_agent_explore.models import ChatAdapter
            body = ChatAdapter().build(profile, Request("Return JSON", "test"), "fixture")[2]
            self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertEqual(config.profiles[config.roles["detector"]].max_output_tokens, 8192)
        self.assertEqual(config.limits.scenario_actions, 20)
        self.assertEqual(config.limits.navigation_actions, 10)
        self.assertEqual(config.limits.finish_seconds, 120)
        self.assertEqual(config.memory["top_k"], 3)
        self.assertEqual(set(config.snapshot()["profiles"]), {"qwen_38_max"})

    def test_partial_builtin_override_does_not_change_later_configurations(self):
        self.data = {"profiles": {"ds_v41_flash": {"thinking": False, "reasoning_effort": None}}}
        self.save()
        profile = Config(self.path).profiles["ds_v41_flash"]
        self.assertFalse(profile.thinking)
        self.assertEqual(profile.base_url, "https://api.deepseek.com/v1")
        self.data = {}
        self.save()
        self.assertTrue(Config(self.path).profiles["ds_v41_flash"].thinking)

    def test_complete_legacy_profile_does_not_inherit_builtin_endpoint_lookup(self):
        self.write_keys({"OPENAI_BASE_URL": "https://ignored.invalid/v1", "OPENAI_MODEL": "ignored-model"})
        self.data = {"profiles": {"ds_v41_flash": {"adapter": "openai_chat", "model": "relay-alias",
            "base_url": "https://explicit.invalid/v1", "api_key_env": "TEST_API_KEY"}}}
        self.save()
        profile = Config(self.path).profiles["ds_v41_flash"]
        self.assertEqual(profile.base_url, "https://explicit.invalid/v1")
        self.assertIsNone(profile.base_url_env)
        self.assertIsNone(profile.thinking)

    def test_official_openai_compatible_profiles_use_shared_credentials_url_and_model(self):
        for name in ("ds_v41_flash", "qwen_38_max", "relay_chat", "relay_responses"):
            with self.subTest(profile=name):
                self.data = {"explorer_model": name, "detector_model": name,
                             "api_keys_file": "api_keys.json"}
                self.save()
                self.write_keys({"OPENAI_API_KEY": "shared-fixture",
                    "OPENAI_BASE_URL": "https://official.invalid/v1", "OPENAI_MODEL": "file-model"})
                config = Config(self.path)
                profile = config.profiles[name]
                self.assertEqual(profile.api_key_env, "OPENAI_API_KEY")
                self.assertEqual(profile.base_url, "https://official.invalid/v1")
                self.assertEqual(profile.model, "file-model")
                self.assertTrue(all(config.credentials_present().values()))
                if name == "qwen_38_max":
                    self.assertEqual(profile.options["thinking_field"], "enable_thinking")
                    self.assertFalse(profile.thinking)
                with patch.dict(os.environ, {"OPENAI_MODEL": "env-model",
                        "OPENAI_BASE_URL": "https://env.invalid/v1", "OPENAI_API_KEY": "env-fixture"}):
                    active = Config(self.path)
                    client = ModelClient.for_role(active, "explorer", Budget(active.limits))
                    observed = []
                    def transport(url, headers, body, timeout):
                        observed.append((url, headers["Authorization"], body["model"]))
                        return {"choices": [{"message": {"content": '{"ok":true}'}, "finish_reason": "stop"}]}
                    if name != "relay_responses":
                        client.transport = transport
                        client.call(Request("test", "test"))
                        self.assertEqual(observed, [("https://env.invalid/v1/chat/completions", "Bearer env-fixture", "env-model")])
                    self.assertNotIn("shared-fixture", json.dumps(active.snapshot()))


if __name__ == "__main__":
    unittest.main()
