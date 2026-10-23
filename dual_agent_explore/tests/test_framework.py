import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image
from dual_agent_explore.config import Config, Profile, Limits
from dual_agent_explore.models import (Budget, Response, Request, ModelClient, ModelError,
    BudgetExhausted, ChatAdapter, ResponsesAdapter, AnthropicAdapter, GeminiAdapter, register_adapter, json_object)
from dual_agent_explore.observation import Snapshot, convert_action
from dual_agent_explore.graph import ExplorationGraph
from dual_agent_explore.engine import ExplorationSession
from dual_agent_explore.memory import ExperienceStore


def target(goal="create and save", entry=0, preconditions=None):
    return {"goal": goal, "entry": entry, "strategy": "business", "preconditions": preconditions or [],
            "verification_points": ["saved item appears"], "experience_sources": [],
            "task_identity": {"business_key": goal, "condition_keys": list(preconditions or []),
                              "verification_keys": ["saved_visible"]},
            "test_design": {"method": "use_case", "rationale": "Verify a user-visible business outcome",
                            "coverage_items": [goal], "oracle_basis": "The fixture supplies the expected verification points",
                            "evidence_contract": {"baseline": [], "observable_delta": ["saved item appears"],
                                                  "boundary": "in_app"}},
            "retry_of": None, "retry_reason": None}


def decision(action=None, targets=None, kind="action"):
    return {"decision": kind, "action": action or {"action_type": "click", "element_id": 0},
            "expected": "open/save", "new_targets": targets or [], "progress": "continue",
            "description": "notes", "reason": "checked"}


def detection(step, verdict="inconclusive", error=False):
    return {"classification": "operation_error" if error else "ok", "verification": verdict, "progress": True,
            "checks": [{"point": "saved item appears", "verdict": verdict, "evidence_steps": [step]}],
            "evidence_steps": [step], "bugs": [], "suggestion": "", "reason": "observed"}


class ScriptedClient:
    def __init__(self, budget, values):
        self.budget, self.values, self.calls = budget, list(values), []

    def call(self, request):
        self.budget.request()
        self.calls.append(request)
        value = self.values.pop(0)
        if isinstance(value, Exception):
            raise value
        return Response(json.dumps(value), "fixture", {})


class JsonObjectTests(unittest.TestCase):
    def test_complete_object_with_optional_analysis_and_fence(self):
        value = {"reason": "Braces { and } in text", "nested": {"steps": [1]}}
        payload = json.dumps(value)
        for content in (payload, '\n```json\n' + payload + '\n```',
                        'Analysis.\n```JSON\n' + payload + '\n```\nExplanation.',
                        'Analysis.\r\n```\r\n' + payload + '\r\n```'):
            with self.subTest(content=content):
                self.assertEqual(json_object(Response(content)), value)

    def test_invalid_truncated_or_ambiguous_payloads_are_rejected(self):
        for content in ('Not JSON', '{"partial":',
                        '```json\n{"partial":\n```', '```json\n{}',
                        '```json\n{"a":1}\n```\n```json\n{"a":2}\n```',
                        '```python\n{}\n```', '[]', '```json\n[]\n```',
                        '```json\n{} {}\n```'):
            with self.subTest(content=content):
                with self.assertRaises(ModelError):
                    json_object(Response(content))


class FakeAndroid:
    def __init__(self, root):
        self.root, self.page, self.executions, self.restores, self.closed = root, 0, [], 0, False
        self.reopens = 0
        self.fail_execute = self.fail_after = False

    def capture(self):
        if self.fail_after and self.executions:
            raise RuntimeError("disconnected")
        image = self.root / f"screen{self.page}.png"
        Image.new("RGB", (100, 200), "white").save(image)
        elements = [{"id": 0, "bounds": [10, 20, 30, 40], "is_enabled": True, "is_clickable": True,
                     "is_editable": False, "is_scrollable": False, "text": "Save", "locator_key": "save"}]
        return Snapshot(str(self.page), str(self.page), str(self.page), str(image), elements,
                        (100, 200), (100, 200), (0, 0, 100, 200), 0, "test", "test/Main", time.monotonic())

    def execute(self, action, observation):
        self.executions.append(action)
        if self.fail_execute:
            raise RuntimeError("execution failed")
        self.page += 1

    def restore(self):
        self.restores += 1
        self.page = 0
        return self.capture()

    def in_app(self, observation):
        return True

    def reopen(self):
        self.reopens += 1
        self.page = 0

    def close(self):
        self.closed = True


class FrameworkTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.config = Config(overrides={"max_actions": 10})
        self.config.task_memory.mode = "exact"  # Existing suite exercises legacy call counts.
        self.config.task_memory.recovery_enabled = False  # Recovery has its own scheduling suite.
        self.adapter = FakeAndroid(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def session(self, explorer, detector, **kwargs):
        session = ExplorationSession(self.config, "test", self.root / "output", adapter=self.adapter, **kwargs)
        session.explorer.client = ScriptedClient(session.budget, explorer)
        session.detector.client = ScriptedClient(session.budget, detector)
        return session

    def test_explorer_log_contains_task_action_evidence_and_summary_without_extra_calls(self):
        generated = target(goal="创建食谱并验证保存")
        summary = {"state_summary": {"description": "食谱列表"}, "experiences": []}
        s = self.session([decision(targets=[generated]), summary], [])
        observation = self.adapter.capture()
        s.next_action(observation)
        text = (s.run_dir / "explorer.log").read_text(encoding="utf-8")
        self.assertIn(observation.image, text)
        self.assertIn('"new_targets"', text)
        self.assertIn("创建食谱并验证保存", text)
        self.assertIn('"expected"', text)
        self.assertEqual(len(s.explorer.client.calls), 1)
        s.explorer.summarize(s.target, [])
        text = (s.run_dir / "explorer.log").read_text(encoding="utf-8")
        self.assertIn("调用用途: summary", text)
        self.assertIn("总结任务: 创建食谱并验证保存", text)
        self.assertIn(f"任务 ID: {s.target['id']}", text)
        self.assertIn("决策编号: D000001", text)
        self.assertEqual(len(s.explorer.client.calls), 2)
        self.assertEqual(s.detector.client.calls, [])

    def test_explorer_log_preserves_invalid_raw_response_and_model_failure(self):
        s = self.session([], [])
        observation = self.adapter.capture()
        raw = "unexpected model output: 非 JSON"
        with patch.object(s.explorer.client, "call", return_value=Response(raw, "fixture")) as call:
            with self.assertRaises(ModelError):
                s.next_action(observation)
            self.assertEqual(call.call_count, 5)
        with patch.object(s.explorer.client, "call", side_effect=ModelError("service unavailable")):
            with self.assertRaises(ModelError):
                s.next_action(observation)
        text = (s.run_dir / "explorer.log").read_text(encoding="utf-8")
        self.assertIn(raw, text)
        self.assertIn("Expected a complete JSON object", text)
        self.assertIn("service unavailable", text)
        self.assertIn("Explorer #5", text)
        self.assertIn("格式重试次数: 3", text)
        self.assertEqual(text.count(raw), 5)
        self.assertEqual(text.count("决策编号: D000001"), 5)
        self.assertEqual((s.run_dir / "experience_recall.log").read_text(encoding="utf-8").count('"decision_id"'), 2)
        self.assertNotIn("已准备执行", text)
        self.assertIsNone(s.pending)

    def test_continuous_multistep_and_last_step_detection(self):
        s = self.session([decision(targets=[target()]), decision(), decision(kind="complete"),
            decision(kind="scope_exhausted")], [detection(1), detection(2), detection(2, "pass")])
        # New pages also have the same entry; explicitly represent its scenario coverage.
        original_observe = s.graph.observe
        def observe(o):
            fresh = original_observe(o)
            if o.page_id != "0":
                s.graph.pages[o.page_id]["entries"] = {}
            return fresh
        s.graph.observe = observe
        result = s.run()
        self.assertEqual(len(self.adapter.executions), 2)
        self.assertEqual(self.adapter.restores, 0)
        self.assertEqual(result["total_methods_tested"], 1)
        self.assertEqual(result["stop_reason"], "known_scope_exhausted")
        self.assertTrue(all(t["detection_status"] == "completed" for t in s.trace))
        self.assertEqual([(e["source"], e["target"]) for e in s.graph.edges], [("0", "1"), ("1", "2")])
        self.assertTrue(self.adapter.closed)
        from dual_agent_explore.tests.test_recall_logging import events
        executed = events(s.run_dir / "execution.log")
        self.assertEqual([v["step_id"] for v in executed], [1, 2])
        self.assertEqual([v["action"] for v in executed], self.adapter.executions)
        self.assertTrue(all(v["detection"] and v["control"]["text"] == "Save" for v in executed))
        self.assertTrue(all(Path(v["before"]["image"]).is_file() for v in executed))
        for name in ("explorer_log", "experience_recall_log"):
            self.assertTrue(Path(result["artifacts"][name]).is_file())

    def test_detector_analysis_with_json_continues_without_extra_calls(self):
        s = self.session([decision(targets=[target()]), decision()], [])
        replies = [Response('Analysis before the result.\n```json\n' + json.dumps(detection(i))
                            + '\n```\nAdditional explanation.') for i in (1, 2)]
        with patch.object(s.detector.client, "call", side_effect=replies) as call:
            for _ in range(2):
                before = self.adapter.capture()
                s.next_action(before)
                self.adapter.execute(s.pending["action"], before)
                s.after_action(self.adapter.capture())
            self.assertEqual(call.call_count, 2)
            self.assertEqual([c.args[0].purpose for c in call.call_args_list],
                             ["step_detection", "step_detection"])
        self.assertIsNone(s.stop_reason)
        self.assertEqual(s.pending_work, [])
        self.assertTrue(all(step["detection_status"] == "completed" for step in s.trace))
        self.assertEqual(len(self.adapter.executions), 2)

    def test_detector_parse_errors_are_reported_in_result(self):
        s = self.session([decision(targets=[target()])], [])
        with patch.object(s.detector.client, "call", return_value=Response('Not JSON')):
            result = s.run()
        self.assertEqual(result["stop_reason"], "error")
        self.assertEqual([error["stage"] for error in result["errors"]],
                         ["step_detection", "scenario_detection"])
        self.assertTrue(all(error["error"] == "Expected a complete JSON object"
                            for error in result["errors"]))
        self.assertEqual(result["total_methods_tested"], 0)
        self.assertEqual(s.trace[0]["detection_status"], "pending")

    def test_final_action_budget_does_not_skip_detector(self):
        self.config.limits.max_actions = 1
        s = self.session([decision(targets=[target()])], [detection(1), detection(1, "pass")])
        result = s.run()
        self.assertEqual(result["stop_reason"], "budget_exhausted")
        self.assertEqual(s.trace[-1]["detection_status"], "completed")
        self.assertEqual(result["total_methods_tested"], 0)
        self.assertEqual(len(self.adapter.executions), 1)

    def test_failure_is_not_success_and_environment_closes(self):
        self.adapter.fail_execute = True
        s = self.session([decision(targets=[target()]), ModelError("no model")],
                         [detection(1, "pass"), detection(1, "pass")])
        result = s.run()
        self.assertEqual(result["total_methods_tested"], 0)
        self.assertEqual(s.trace[0]["detection"]["verification"], "inconclusive")
        self.assertFalse(s.graph.edges[0]["success"])
        self.assertEqual(self.adapter.restores, 0)
        self.assertTrue(self.adapter.closed)

    def test_disconnect_retains_last_available_evidence(self):
        self.adapter.fail_after = True
        s = self.session([decision(targets=[target()])], [])
        result = s.run()
        self.assertEqual(result["stop_reason"], "error")
        self.assertTrue(s.trace[0]["before"]["image"])
        self.assertIsNone(s.trace[0]["after"])
        self.assertTrue(result["pending_work"])
        self.assertTrue(self.adapter.closed)

    def test_graph_dedup_preconditions_and_oldest_target(self):
        graph = ExplorationGraph()
        o = self.adapter.capture()
        graph.observe(o)
        first = graph.add_targets([target(), target(), target(preconditions=["has item"])], o)
        self.assertEqual(len(first), 2)
        graph.completed_scenarios = 3
        self.assertEqual(graph.select(o.page_id)["id"], first[0])
        self.assertEqual(graph.edges, [])  # discovery never fabricates a transition

    def test_action_grounding_and_coordinate_scaling(self):
        o = self.adapter.capture()
        self.assertEqual(convert_action({"action_type": "click", "element_id": 0}, o)["x"], 20)
        o.image_size = (200, 400)
        self.assertEqual(convert_action({"action_type": "click", "x": 100, "y": 200}, o)["x"], 50)
        for action in ({"action_type": "click", "element_id": 1},
                       {"action_type": "click", "x": -1, "y": 1},
                       {"action_type": "input_text", "text": ""},
                       {"action_type": "navigate_home"}):
            with self.assertRaises(ValueError):
                convert_action(action, o)

    def test_step_and_scenario_bug_records_merge_one_event(self):
        s = self.session([], [])
        observation = self.adapter.capture()
        s.graph.observe(observation)
        target_id = s.graph.add_targets([target()], observation)[0]
        s.target = s.graph.targets[target_id]
        s._record_bugs({"bugs": [{"type": "UTR", "description": "the same ingredient did not change",
                                  "evidence_steps": [1]}]}, "step")
        s._record_bugs({"bugs": [{"type": "UTR",
                                  "description": "the same ingredient did not change after confirmation",
                                  "evidence_steps": [1, 2]}]}, "scenario")
        self.assertEqual(s.raw_bug_count, 2)
        self.assertEqual(len(s.bugs), 1)
        self.assertEqual(s.bugs[0]["occurrences"], 2)
        self.assertEqual(s.bugs[0]["sources"], ["step", "scenario"])
        self.assertEqual(s.bugs[0]["evidence_steps"], [1, 2])
        s._record_bugs({"bugs": [{"type": "ONR", "description": "a different control did not respond",
                                  "evidence_steps": [3]}]}, "step")
        self.assertEqual(len(s.bugs), 2)

    def test_no_double_action_or_feedback(self):
        s = self.session([decision(targets=[target()])], [detection(1)])
        o = self.adapter.capture()
        s.next_action(o)
        with self.assertRaises(RuntimeError):
            s.next_action(o)
        self.adapter.execute(s.pending["action"], o)
        s.after_action(self.adapter.capture())
        with self.assertRaises(RuntimeError):
            s.after_action(self.adapter.capture())
        self.assertEqual(len(self.adapter.executions), 1)

    def test_model_failure_keeps_pending_detection(self):
        s = self.session([decision(targets=[target()])], [ModelError("timeout"), ModelError("timeout")])
        result = s.run()
        self.assertEqual(result["stop_reason"], "error")
        self.assertEqual(result["total_methods_tested"], 0)
        self.assertEqual(s.trace[0]["detection_status"], "pending")

    def test_false_scope_completion_rejected(self):
        s = self.session([decision(kind="scope_exhausted")], [])
        result = s.run()
        self.assertEqual(result["stop_reason"], "error")
        self.assertTrue(s.graph.uncovered())
        self.assertEqual(len(self.adapter.executions), 0)


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.image = Path(self.temp.name) / "test.png"
        Image.new("RGB", (10, 10)).save(self.image)
        self.request = Request("system", "JSON please", [str(self.image)])

    def tearDown(self):
        self.temp.cleanup()

    def test_four_protocols_keep_image_input_and_parse_outputs(self):
        cases = [(ChatAdapter(), {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]}),
                 (ResponsesAdapter(), {"output": [{"type": "message", "content": [{"type": "output_text", "text": "{}"}]}]}),
                 (AnthropicAdapter(), {"content": [{"type": "text", "text": "{}"}]}),
                 (GeminiAdapter(), {"candidates": [{"content": {"parts": [{"text": "{}"}]}}]})]
        p = Profile("openai_chat", "test", "https://example.test/v1", "TEST_KEY")
        for adapter, payload in cases:
            url, headers, body = adapter.build(p, self.request, "secret")
            if isinstance(adapter, GeminiAdapter):
                import base64
                inline = body["contents"][0]["parts"][1]["inlineData"]
                self.assertEqual(base64.b64decode(inline["data"]), self.image.read_bytes())
            else:
                self.assertIn("base64", json.dumps(body).lower())
            self.assertNotIn("secret", json.dumps(body))
            self.assertEqual(adapter.parse(payload).text, "{}")

    def test_bounded_retry_and_auth_error(self):
        import urllib.error
        count = []
        def transport(*args):
            count.append(1)
            raise urllib.error.HTTPError("https://example.test", 401, "Unauthorized", {}, None)
        client = ModelClient(Profile("openai_chat", "test", "https://example.test", "TEST_KEY"), Budget(Limits()), transport)
        with patch.dict(os.environ, {"TEST_KEY": "test"}), self.assertRaises(ModelError):
            client.call(self.request)
        self.assertEqual(len(count), 1)
        self.assertEqual(client.records[0]["error"], "HTTP 401")

    def test_request_cap_and_truncation(self):
        p = Profile("openai_chat", "test", "https://example.test", "TEST_KEY")
        b = Budget(Limits(max_requests=1))
        client = ModelClient(p, b, lambda *a: {"choices": [{"message": {"content": "{"}, "finish_reason": "length"}]})
        with patch.dict(os.environ, {"TEST_KEY": "test"}):
            with self.assertRaises(ModelError):
                client.call(self.request)
            with self.assertRaises(BudgetExhausted):
                client.call(self.request)

    def test_new_protocol_registration_needs_no_agent_change(self):
        class Custom(ChatAdapter):
            pass
        name = "fixture_" + str(time.monotonic_ns())
        register_adapter(name, Custom)
        client = ModelClient(Profile(name, "custom", "https://example.test", "TEST_KEY"), Budget(Limits()),
             lambda *a: {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]})
        with patch.dict(os.environ, {"TEST_KEY": "test"}):
            self.assertEqual(client.call(self.request).text, "{}")
        self.assertIsNone(client.records[0]["usage"])

    def test_unsupported_images_are_never_silently_dropped(self):
        client = ModelClient(Profile("openai_chat", "test", "https://example.test", "TEST_KEY", vision=False), Budget(Limits()))
        with self.assertRaises(ModelError):
            client.call(self.request)


class MemoryTests(unittest.TestCase):
    def test_shared_memory_initialization_keeps_absolute_bank_and_imported_records(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = Config()
            config.memory.update(db_dir=str(root / "bank"), chroma_dir="index", use_chroma=False)
            document = {"state_summary": {"description": "saved"},
                        "experiences": [{"strategy_description": "save then verify list"}]}
            first = ExperienceStore.from_config(config, root / "one-output")
            sid = first.ingest(document, "human")
            second = ExperienceStore.from_config(config, root / "other-output")
            self.assertEqual(second.db_dir, first.db_dir)
            self.assertTrue((second.db_dir / f"{sid}.json").exists())
            self.assertEqual(second.rebuild(), 1)

    def test_import_summary_and_recall_without_legacy_imports(self):
        class Collection:
            def __init__(self):
                self.rows = {}
            def count(self):
                return len(self.rows)
            def upsert(self, ids, documents, metadatas):
                self.rows[ids[0]] = (documents[0], metadatas[0])
            def query(self, **kwargs):
                sid = next(iter(self.rows))
                return {"ids": [[sid]], "metadatas": [[self.rows[sid][1]]], "distances": [[0.1]]}
        with tempfile.TemporaryDirectory() as root:
            store = ExperienceStore(root, root, collection=Collection())
            doc = {"state_summary": {"page_pattern": "notes", "description": "save"},
                   "experiences": [{"strategy_description": "create then return to list", "evidence_steps": [1]}]}
            store.ingest(doc, "scene", {1})
            found = store.recall(doc["state_summary"])
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0]["experiences"][0]["_source_trace"], "scene")
            with self.assertRaises(ValueError):
                store.ingest(doc, "unverified", {2})
            path = Path(root) / "human.json"
            path.write_text(json.dumps(doc), encoding="utf-8")
            store.import_json(path)
            self.assertEqual(store.rebuild(), 2)


if __name__ == "__main__":
    unittest.main()
