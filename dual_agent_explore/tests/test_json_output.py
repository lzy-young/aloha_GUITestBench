import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from dual_agent_explore.agents import DetectorAgent, ExplorerAgent
from dual_agent_explore.config import Limits, Profile, builtin_profiles
from dual_agent_explore.models import (Budget, BudgetExhausted, ModelClient, ModelError,
    ModelFormatError, Request, Response, call_json, json_object)
from dual_agent_explore.tests import test_framework as fixtures
from dual_agent_explore.tests.test_framework import decision, detection, target


class JsonExtractionTests(unittest.TestCase):
    def test_wrappers_and_explicit_final_revision(self):
        expected = {"classification": "bug", "reason": 'escaped " } { and ``` inside a string'}
        value = json.dumps(expected)
        draft = '{"classification":"ok"}'
        for text in (
            '\ufeff ' + value,
            'Here is the result: ' + value + '\nEnd of response.',
            '~~~json\n' + value + '\n~~~',
            '```application/json\n' + value + '\n```',
            '<think>draft {bad JSON}</think>\n' + value,
            '<analysis>draft {bad JSON}</analysis>\n' + value,
            draft + '\nFinal JSON construction.\n\n' + value,
            '```json\n' + draft + '\n```\n**Final answer:**\n```json\n' + value + '\n```',
            draft + '\n最终结果：\n' + value,
            value + '\n```json\n' + value + '\n```',
        ):
            with self.subTest(text=text):
                self.assertEqual(json_object(Response(text)), expected)

    def test_never_salvages_conflicting_invalid_or_truncated_output(self):
        for text in (
            '{}\n{"different": true}',
            '{}\nFinal answer:\n{"partial":',
            '{}\nFinal answer:\n```json\n{"partial":\n```',
            '{}\nFinal answer:\n```json\n{}',
            '{"nested": {"valid": true}, "broken": }',
            '{"action": "click", "action": "delete"}',
            '```json\n{"action": "click", "action": "delete"}\n```',
            '{"x": NaN}', '{"x": Infinity}',
            '<think>unclosed\n{"valid":true}',
            'Explanation\n[{"nested":true}]',
        ):
            with self.subTest(text=text):
                with self.assertRaises(ModelFormatError):
                    json_object(Response(text))


class BuiltinStructuredOutputTests(unittest.TestCase):
    def test_ds_and_qwen_roles_share_general_parser_and_three_format_retries(self):
        summary = {"state_summary": {}, "experiences": []}
        for name in ("ds_v41_flash", "qwen_38_max"):
            for purpose, expected in (("decision", decision()), ("step_detection", detection(1)),
                                      ("summary", summary)):
                with self.subTest(profile=name, purpose=purpose):
                    profile = Profile(**builtin_profiles()[name])
                    bodies = []
                    # A clearly labelled final revision after reasoning and a
                    # conflicting draft exercises the same generalized parser.
                    final = ('<think>reasoning {not JSON}</think>\n```json\n{}\n```\n'
                             'Final answer:\n~~~json\n' + json.dumps(expected) + '\n~~~')
                    replies = iter(('not JSON', '{"partial":', '[]', final))
                    def transport(url, headers, body, timeout):
                        bodies.append(body)
                        return {"model": profile.model, "choices": [{"message": {"content": next(replies)},
                                                                      "finish_reason": "stop"}]}
                    client = ModelClient(profile, Budget(Limits()), transport,
                                         api_keys={profile.api_key_env: "fixture"})
                    with patch('dual_agent_explore.models.os.environ', {}), \
                         patch('dual_agent_explore.models.image_data', return_value=('image/png', 'fixture')):
                        if purpose == "decision":
                            actual = ExplorerAgent(client).decide({}, SimpleNamespace(image="fixture.png"))
                        elif purpose == "summary":
                            actual = ExplorerAgent(client).summarize({}, [])
                        else:
                            actual = DetectorAgent(client).detect({"stage": "step", "trajectory": [{"id": 1}]}, [])
                    self.assertEqual(actual, expected)
                    self.assertEqual(len(bodies), 4)
                    self.assertEqual([r["format_attempt"] for r in client.records], [0, 1, 2, 3])
                    self.assertTrue(all(body["response_format"] == {"type": "json_object"} for body in bodies))


class FormatRetryTests(unittest.TestCase):
    def client(self, outputs, limits=None):
        self.bodies = []
        replies = iter(outputs)
        def transport(url, headers, body, timeout):
            self.bodies.append(body)
            reply = next(replies)
            if isinstance(reply, Exception):
                raise reply
            text, reason = reply if isinstance(reply, tuple) else (reply, "stop")
            return {"model": "fixture", "choices": [{"message": {"content": text}, "finish_reason": reason}]}
        return ModelClient(Profile("openai_chat", "fixture", "https://example.invalid", "FIXTURE_KEY",
                                   json_mode=True, retries=0), Budget(limits or Limits()), transport,
                           api_keys={"FIXTURE_KEY": "fixture"})

    def test_three_retries_then_success_preserves_evidence_and_records_errors(self):
        client = self.client(['no JSON', '{"partial":', '[]', '{"ok":true}'])
        request = Request("Return JSON", "original evidence", purpose="step_detection")
        self.assertEqual(call_json(client, request), {"ok": True})
        self.assertEqual(client.budget.requests, 4)
        self.assertEqual([r["format_attempt"] for r in client.records], [0, 1, 2, 3])
        self.assertEqual([r["status"] for r in client.records], ["error"] * 3 + ["ok"])
        self.assertTrue(all(r["error_kind"] == "output_format" for r in client.records[:3]))
        for body in self.bodies[1:]:
            self.assertEqual(body["messages"][1], self.bodies[0]["messages"][1])
            self.assertIn("exactly ONE final JSON", body["messages"][0]["content"])
            self.assertEqual(body["response_format"], {"type": "json_object"})

    def test_generation_syntax_repair_uses_minimal_request_before_regeneration(self):
        valid = decision()
        client = self.client(['{"decision":"action"', json.dumps(valid)])
        value = call_json(client, Request("schema", "evidence", purpose="decision",
                                          metadata={"allow_new_targets": True}))
        self.assertEqual(value, valid)
        self.assertEqual([r["purpose"] for r in client.records], ["decision", "format_repair"])
        self.assertEqual(client.records[0]["error_kind"], "output_format")

    def test_stops_after_three_retries(self):
        client = self.client(['invalid'] * 5)
        with self.assertRaises(ModelFormatError):
            call_json(client, Request("JSON", "evidence"))
        self.assertEqual(len(self.bodies), 4)

    def test_budget_and_auth_failures_are_not_format_retries(self):
        client = self.client(['invalid'] * 4, Limits(max_requests=2))
        with self.assertRaises(BudgetExhausted):
            call_json(client, Request("JSON", "evidence"))
        self.assertEqual(len(self.bodies), 2)
        import urllib.error
        client = self.client([urllib.error.HTTPError('https://example.invalid', 401, 'Unauthorized', {}, None)])
        with self.assertRaisesRegex(ModelError, "HTTP 401"):
            call_json(client, Request("JSON", "evidence"))
        self.assertEqual(len(self.bodies), 1)

    def test_empty_and_truncated_outputs_retry_but_refusals_do_not(self):
        client = self.client(['', ('{}', 'length'), '{"ok":true}'])
        self.assertEqual(call_json(client, Request("JSON", "evidence")), {"ok": True})
        self.assertEqual(len(self.bodies), 3)
        client = self.client([('', 'content_filter')])
        with self.assertRaises(ModelError):
            call_json(client, Request("JSON", "evidence"))
        self.assertEqual(len(self.bodies), 1)

    def test_invalid_api_envelope_retries_as_format_error(self):
        client = self.client([])
        valid = {"choices": [{"message": {"content": '{}'}, "finish_reason": "stop"}]}
        with patch.object(client, "transport", side_effect=[{"choices": []}, valid]):
            self.assertEqual(call_json(client, Request("JSON", "evidence")), {})
        self.assertEqual(client.budget.requests, 2)
        self.assertEqual(client.records[0]["error_kind"], "output_format")

    def test_detector_schema_errors_retry(self):
        malformed = detection(1)
        malformed["checks"] = ["not an object"]
        client = self.client([json.dumps(malformed), json.dumps(detection(1))])
        value = DetectorAgent(client).detect({"stage": "step", "trajectory": [{"id": 1}]}, [])
        self.assertEqual(value["classification"], "ok")
        self.assertEqual(len(self.bodies), 2)

    def test_explorer_and_summary_schema_errors_retry(self):
        client = self.client(['{"decision":"unknown"}', json.dumps(decision())])
        with patch('dual_agent_explore.models.image_data', return_value=('image/png', 'fixture')):
            value = ExplorerAgent(client).decide({}, SimpleNamespace(image="fixture.png"))
        self.assertEqual(value["decision"], "action")
        self.assertEqual(len(self.bodies), 2)
        client = self.client(['{}', '{"state_summary":{},"experiences":[]}'])
        self.assertEqual(ExplorerAgent(client).summarize({}, [])["experiences"], [])
        self.assertEqual(len(self.bodies), 2)

    def test_finalization_has_room_for_format_retries_and_remains_bounded(self):
        client = self.client(['invalid'] * 3 + ['{}'] + ['invalid'] * 3 + ['{}'])
        client.budget.begin_finish()
        deadline = client.budget.deadline
        for _ in range(2):
            self.assertEqual(call_json(client, Request("JSON", "evidence")), {})
        self.assertEqual(client.budget.final_requests, 8)
        self.assertEqual(client.budget.deadline, deadline)
        with self.assertRaises(BudgetExhausted):
            call_json(client, Request("JSON", "evidence"))


class ActionRetryTests(unittest.TestCase):
    setUp = fixtures.FrameworkTests.setUp
    tearDown = fixtures.FrameworkTests.tearDown
    session = fixtures.FrameworkTests.session

    def test_detector_retry_does_not_repeat_device_action(self):
        session = self.session([decision(targets=[target()])], [])
        replies = [Response('invalid')] * 3 + [Response(json.dumps(detection(1)))]
        before = self.adapter.capture()
        session.next_action(before)
        self.adapter.execute(session.pending["action"], before)
        with patch.object(session.detector.client, "call", side_effect=replies) as call:
            session.after_action(self.adapter.capture())
        self.assertEqual(call.call_count, 4)
        self.assertEqual(len(self.adapter.executions), 1)
        self.assertEqual(session.trace[0]["detection_status"], "completed")
        self.assertIsNone(session.stop_reason)
