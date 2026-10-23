import io
import json
import os
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from dual_agent_explore.models import (Budget, ModelClient, ModelError, Request,
    ChatAdapter, ResponsesAdapter, AnthropicAdapter, GeminiAdapter)
from dual_agent_explore.streaming import read_sse
from dual_agent_explore.evaluation import DualAgentAdapter
from dual_agent_explore.tests import test_framework as fixtures
from dual_agent_explore.tests.test_framework import decision, detection, target
from dual_agent_explore.config import Limits, Profile
from dual_agent_explore.memory import ExperienceStore
from dual_agent_explore.observation import AndroidAdapter
from GUIAgent.simple_env import SimpleAdbEnv


class SceneRegressions(unittest.TestCase):
    setUp = fixtures.FrameworkTests.setUp
    tearDown = fixtures.FrameworkTests.tearDown
    session = fixtures.FrameworkTests.session

    def test_both_entrances_share_element_ids_and_input_state_identity(self):
        from PIL import Image
        element = SimpleNamespace(text="before", class_name="android.widget.EditText", is_editable=True,
            is_enabled=True, is_clickable=True, is_visible=True, package_name="test",
            bbox_pixels=SimpleNamespace(x_min=10, y_min=20, x_max=30, y_max=40))
        params = SimpleNamespace(logical_screen_size=(100, 200), physical_frame_boundary=(0, 0, 100, 200), orientation=0)
        state = SimpleNamespace(pixels=Image.new("RGB", (100, 200)), ui_elements=[element], activity="test/Main")
        manager = SimpleNamespace(get_state=lambda **kwargs: state, get_params=lambda: params)
        native = AndroidAdapter(manager, "test", self.root)
        first = native.capture()
        evaluation = DualAgentAdapter.__new__(DualAgentAdapter)
        evaluation.session, evaluation.manager, evaluation.count = SimpleNamespace(app="test"), manager, 0
        actual = evaluation.snapshot(SimpleNamespace(url=state.activity, image_dir=first.image,
                                  text_desc=[SimpleNamespace(ui_element=element)]))
        self.assertEqual(first.elements, actual.elements)
        self.assertEqual(first.page_id, actual.page_id)
        self.assertEqual(first.context_id, actual.context_id)
        element.text = "after"
        second = native.capture()
        self.assertEqual(first.page_id, second.page_id)
        self.assertNotEqual(first.context_id, second.context_id)

    def test_empty_ui_tree_keeps_image_change_detection_in_both_entrances(self):
        from PIL import Image
        params = SimpleNamespace(logical_screen_size=(100, 200), physical_frame_boundary=(0, 0, 100, 200), orientation=0)
        state = SimpleNamespace(pixels=Image.new("RGB", (100, 200), "white"), ui_elements=[], activity="test/Main")
        manager = SimpleNamespace(get_state=lambda **kwargs: state, get_params=lambda: params)
        native = AndroidAdapter(manager, "test", self.root)
        first = native.capture()
        evaluation = DualAgentAdapter.__new__(DualAgentAdapter)
        evaluation.session, evaluation.manager, evaluation.count = SimpleNamespace(app="test"), manager, 0
        actual = evaluation.snapshot(SimpleNamespace(url=state.activity, image_dir=first.image, text_desc=[]))
        self.assertEqual(first.context_id, actual.context_id)
        state.pixels = Image.new("RGB", (100, 200), "black")
        self.assertNotEqual(first.context_id, native.capture().context_id)
    def test_unverified_operation_error_cannot_complete_scene(self):
        scene = detection(1, "pass", error=True)
        s = self.session([decision(targets=[target()]), decision(kind="complete"),
                          decision(kind="scope_exhausted")], [detection(1), scene])
        result = s.run()
        self.assertEqual(result["total_methods_tested"], 0)
        self.assertEqual(next(iter(s.graph.targets.values()))["status"], "incomplete")

    def test_scene_budget_does_not_restore_and_keep_acting(self):
        self.config.limits.scenario_actions = 1
        s = self.session([decision(targets=[target()]), ModelError("stop")],
                         [detection(1), detection(1, "pass")])
        s.run()
        self.assertEqual(len(self.adapter.executions), 1)
        self.assertEqual(self.adapter.restores, 0)

    def test_stale_state_is_reobserved_without_executing_old_action(self):
        s = self.session([decision(targets=[target()]), decision()], [detection(1), detection(1)])
        self.config.limits.max_actions = 1
        original = self.adapter.capture
        count = []
        def capture():
            count.append(1)
            if len(count) == 2:
                self.adapter.page = 1
            return original()
        self.adapter.capture = capture
        s.run()
        self.assertEqual(len(s.explorer.client.calls), 2)
        self.assertEqual(len(self.adapter.executions), 1)
        self.assertEqual(s.trace[0]["before"]["page_id"], "1")

    def test_experience_influences_decision_and_summary_failure_is_preserved(self):
        class Memory:
            def recall(self, summary):
                return [{"state_id": "human", "experiences": [{"strategy_description": "create then return"}]}]
            def ingest(self, *args):
                raise RuntimeError("index unavailable")
        summary = {"state_summary": {"description": "notes"}, "experiences": [
            {"strategy_description": "save then return", "evidence_steps": [1]}]}
        s = self.session([decision(targets=[target()]), decision(kind="complete"), summary,
                          decision(kind="scope_exhausted")], [detection(1), detection(1, "pass")], memory=Memory())
        s.run()
        first = json.loads(s.explorer.client.calls[0].text)
        self.assertEqual(first["experience"][0]["state_id"], "human")
        self.assertTrue(any(p["stage"] == "summary" for p in s.pending_work))
        self.assertTrue((s.run_dir / "trajectory.json").exists())

    def test_evaluation_trace_preserves_legacy_action_shape(self):
        s = self.session([decision(targets=[target()])], [detection(1)])
        observation = self.adapter.capture()
        s.next_action(observation)
        self.adapter.execute(s.pending["action"], observation)
        s.after_action(self.adapter.capture())
        adapter = DualAgentAdapter.__new__(DualAgentAdapter)
        adapter.session = s
        self.assertEqual(json.loads(adapter.extract_steps()[0]["action"]["actions"][0]), s.trace[0]["action"])


class ParserRegressions(unittest.TestCase):
    def test_press_button_enum_maps_to_android_keycode(self):
        try:
            from android_env.proto import adb_pb2
        except ImportError as exc:
            self.skipTest(str(exc))
        env = SimpleAdbEnv.__new__(SimpleAdbEnv)
        calls = []
        env._exec = lambda args, timeout: calls.append(args)
        buttons = adb_pb2.AdbRequest.PressButton
        for value in (buttons.HOME, buttons.BACK, buttons.ENTER):
            env.execute_adb_call(adb_pb2.AdbRequest(press_button=buttons(button=value)))
        self.assertEqual([c[-1] for c in calls], ['3', '4', '66'])

    def test_action_adb_failure_propagates_in_execution_scope(self):
        try:
            from android_env.proto import adb_pb2
        except ImportError as exc:
            self.skipTest(str(exc))
        import subprocess
        env = SimpleAdbEnv.__new__(SimpleAdbEnv)
        env._adb_path, env._emulator_id = 'adb', 'fixture'
        failed = subprocess.CalledProcessError(1, 'adb', output=b'ADB output', stderr=b'device offline')
        with patch('GUIAgent.simple_env.subprocess.run', side_effect=failed):
            self.assertEqual(env._exec(['shell', 'input'], 1).status, adb_pb2.AdbResponse.ADB_ERROR)
            env._raise_execution_errors = True
            with self.assertRaises(RuntimeError):
                env._exec(['shell', 'input'], 1)

    def test_real_xml_properties_are_not_default_false(self):
        env = SimpleAdbEnv.__new__(SimpleAdbEnv)
        xml = b'<hierarchy><node class="android.widget.EditText" text="draft" resource-id="app:id/title" package="app" bounds="[0,0][100,200]" clickable="true" enabled="false" checked="true" selected="true" scrollable="true"/></hierarchy>'
        element = env._parse_ui_xml(xml)[0]
        self.assertTrue(element.is_clickable)
        self.assertTrue(element.is_checked)
        self.assertTrue(element.is_scrollable)
        self.assertFalse(element.is_enabled)
        self.assertEqual(element.resource_id, "app:id/title")
        self.assertEqual(element.package_name, "app")
        with self.assertRaises(ValueError):
            env._parse_ui_xml(b"broken")


class EvaluationLifecycleTests(unittest.TestCase):
    def exercise(self, fail_finalize=False):
        try:
            from environment import MobileAgentEnv
        except ImportError as exc:
            self.skipTest(f"Run in the existing Android Python environment: {exc}")
        events = []
        env = MobileAgentEnv.__new__(MobileAgentEnv)
        env.loops = 0
        env.logname = "fixture"
        env.logger = SimpleNamespace(record=lambda **k: None)
        env.observation = SimpleNamespace(image_dir="fixture.png")
        env.get_observation = lambda: events.append("observe")
        env.save_trace = lambda: events.append("save")
        def execute(action, observation):
            events.append("cleanup" if action.action_type == "navigate_home" else "execute")
        env.app_env_manager = SimpleNamespace(execute_adb_action=execute, close=lambda: events.append("close"))
        class Agent:
            logname = "fixture"
            session = SimpleNamespace(stop_reason=None, errors=[])
            calls = 0
            def call(self, observation):
                self.calls += 1
                return [json.dumps({"action_type": "click", "x": 10, "y": 20})] if self.calls == 1 else ["NOOP"]
            def before_action(self, observation):
                events.append("validate")
                return True
            def after_action(self, observation, **kwargs):
                events.append("detect")
            def finalize(self):
                events.append("final_detect")
                if fail_finalize:
                    raise RuntimeError("storage unavailable")
        env.agent = Agent()
        if fail_finalize:
            with self.assertRaises(RuntimeError):
                env.run()
        else:
            env.run()
        self.assertEqual(events.count("execute"), 1)
        self.assertEqual(events.count("detect"), 1)
        self.assertLess(events.index("detect"), events.index("final_detect"))
        self.assertLess(events.index("final_detect"), events.index("cleanup"))
        self.assertEqual(events[-1], "close")

    def test_final_detection_happens_before_cleanup(self):
        self.exercise()

    def test_finalization_failure_still_releases_environment(self):
        self.exercise(True)


class StreamRegressions(unittest.TestCase):
    def stream(self, events, done=False):
        data = "".join("data: " + json.dumps(e) + "\n\n" for e in events)
        if done:
            data += "data: [DONE]\n\n"
        return read_sse(io.BytesIO(data.encode()))

    def test_streams_accumulate_final_answer_and_ignore_thinking(self):
        chat = self.stream([
            {"model": "actual", "choices": [{"delta": {"reasoning_content": "not an action"}}]},
            {"choices": [{"delta": {"content": "{"}}]},
            {"choices": [{"delta": {"content": "}"}, "finish_reason": "stop"}], "usage": {"total_tokens": 12}}], True)
        response = ChatAdapter().parse_stream(chat)
        self.assertEqual(response.text, "{}")
        self.assertEqual(response.usage["total_tokens"], 12)
        responses = self.stream([{"type": "response.completed", "response": {
            "status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": "{}"}]}]}}])
        self.assertEqual(ResponsesAdapter().parse_stream(responses).text, "{}")
        anthropic = self.stream([
            {"type": "message_start", "message": {"model": "actual", "usage": {"input_tokens": 9}}},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking"}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "ignore"}},
            {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": "{"}},
            {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "}"}},
            {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 2}},
            {"type": "message_stop"}])
        self.assertEqual(AnthropicAdapter().parse_stream(anthropic).text, "{}")
        gemini = self.stream([{"candidates": [{"content": {"parts": [{"text": "ignore", "thought": True},
            {"text": "{}"}]}, "finishReason": "STOP"}], "modelVersion": "actual"}])
        self.assertEqual(GeminiAdapter().parse_stream(gemini).text, "{}")

    def test_partial_stream_is_never_an_executable_reply(self):
        with self.assertRaises(ValueError):
            ChatAdapter().parse_stream(self.stream([{"choices": [{"delta": {"content": "{}"}}]}]))

    def test_each_request_attempt_has_a_wall_clock_deadline(self):
        def slow(*args):
            time.sleep(0.3)
            return {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]}
        client = ModelClient(Profile("openai_chat", "fixture", "https://example.test", "TEST_KEY", timeout=0.05),
                             Budget(Limits()), slow)
        started = time.monotonic()
        with patch.dict(os.environ, {"TEST_KEY": "test"}), self.assertRaises(ModelError):
            client.call(Request("", "JSON"))
        self.assertLess(time.monotonic() - started, 0.35)
        self.assertEqual(len(client.records), 3)


if __name__ == "__main__":
    unittest.main()
