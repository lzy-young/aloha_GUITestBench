import io
import json
import unittest
import urllib.error
from contextlib import redirect_stdout
from email.message import Message
from unittest.mock import patch

from dual_agent_explore.config import Limits, Profile
from dual_agent_explore.models import Budget, BudgetExhausted, RuntimeExhausted, ModelClient, ModelError, Request, call_json
from dual_agent_explore.cli import print_run_result
from dual_agent_explore.tests import test_framework as fixtures


class ModelFailureTests(unittest.TestCase):
    def client(self, transport, runtime=600, retries=2):
        return ModelClient(Profile('openai_chat', 'fixture', 'https://example.invalid', 'FIXTURE_KEY',
                                   timeout=60, retries=retries), Budget(Limits(runtime_seconds=runtime)),
                           transport, api_keys={'FIXTURE_KEY': 'private-fixture-key'})

    def test_runtime_expiry_during_request_is_budget_exhaustion(self):
        for retries in (0, 2):
            with self.subTest(retries=retries), patch('dual_agent_explore.models.time.monotonic') as clock:
                clock.return_value = 0
                def timeout(*args):
                    clock.return_value = 600
                    raise TimeoutError('deadline reached')
                client = self.client(timeout, retries=retries)
                clock.return_value = 587
                with patch('dual_agent_explore.models.bounded_transport',
                           side_effect=lambda transport, *args: transport(*args)) as transport:
                    with self.assertRaisesRegex(RuntimeExhausted, 'runtime limit reached'):
                        client.call(Request('', 'JSON'))
                self.assertEqual(transport.call_count, 1)
                self.assertEqual(transport.call_args.args[-1], 60)
                self.assertEqual(client.records[-1]['status'], 'incomplete')
                self.assertEqual(client.records[-1]['error_kind'], 'shutdown_timeout')

    def test_already_expired_budget_sends_no_request(self):
        with patch('dual_agent_explore.models.time.monotonic') as clock:
            clock.return_value = 0
            client = self.client(lambda *args: self.fail('No request should be sent'))
            clock.return_value = 600
            with self.assertRaises(BudgetExhausted):
                client.call(Request('', 'JSON'))
            self.assertEqual(client.budget.requests, 0)

    def test_each_request_attempt_gets_full_timeout(self):
        with patch('dual_agent_explore.models.time.monotonic') as clock:
            clock.return_value = 0
            def timeout(*args):
                clock.return_value = 60
                raise TimeoutError('request timeout')
            client = self.client(timeout)
            with patch('dual_agent_explore.models.bounded_transport',
                       side_effect=lambda transport, *args: transport(*args)) as transport, \
                 patch('dual_agent_explore.models.time.sleep'):
                with self.assertRaisesRegex(ModelError, 'TimeoutError') as failure:
                    client.call(Request('', 'JSON'))
            self.assertNotIsInstance(failure.exception, BudgetExhausted)
            self.assertEqual(transport.call_count, 3)
            self.assertEqual([call.args[-1] for call in transport.call_args_list], [60, 60, 60])

    def test_http_403_retains_provider_reason_and_request_id_without_credentials(self):
        headers = Message()
        headers['x-request-id'] = 'request-fixture'
        body = json.dumps({'error': {'message': 'request denied for private-fixture-key', 'code': 'policy_denied'}}).encode()
        def denied(*args):
            raise urllib.error.HTTPError('https://example.invalid', 403, 'Forbidden', headers, io.BytesIO(body))
        client = self.client(denied)
        with self.assertRaisesRegex(ModelError, 'HTTP 403: request denied'):
            client.call(Request('', 'JSON'))
        self.assertEqual(client.budget.requests, 1)
        record = client.records[0]
        self.assertEqual(record['http_status'], 403)
        self.assertEqual(record['http_request_id'], 'request-fixture')
        self.assertIn('policy_denied', record['error_detail'])
        self.assertNotIn('private-fixture-key', json.dumps(client.records))


class SessionBudgetTests(unittest.TestCase):
    setUp = fixtures.FrameworkTests.setUp
    tearDown = fixtures.FrameworkTests.tearDown
    session = fixtures.FrameworkTests.session

    def test_runtime_expiry_is_saved_as_budget_exhausted_with_no_run_error(self):
        session = self.session([], [])
        with patch('dual_agent_explore.models.time.monotonic') as clock:
            clock.return_value = 0
            session.budget.deadline = 600
            def timeout(*args):
                clock.return_value = 600
                raise TimeoutError('runtime expired')
            client = ModelClient(Profile('openai_chat', 'fixture', 'https://example.invalid', 'FIXTURE_KEY'),
                                 session.budget, timeout, api_keys={'FIXTURE_KEY': 'fixture'})
            session.explorer.client = client
            with patch('dual_agent_explore.models.bounded_transport',
                       side_effect=lambda transport, *args: transport(*args)):
                result = session.run()
        self.assertEqual(result['stop_reason'], 'runtime_exhausted')
        self.assertEqual(result['errors'], [])
        self.assertTrue(self.adapter.closed)

    def test_last_inflight_decision_is_saved_and_printed_without_executing_it(self):
        session = self.session([], [])
        output = json.dumps(fixtures.decision(targets=[fixtures.target()]))
        with patch('dual_agent_explore.models.time.monotonic') as clock:
            clock.return_value = 587
            session.budget.deadline = 600
            def late_reply(*args):
                self.assertEqual(args[-1], 60)
                clock.return_value = 605
                return {'choices': [{'message': {'content': output}, 'finish_reason': 'stop'}]}
            session.explorer.client = ModelClient(
                Profile('openai_chat', 'fixture', 'https://example.invalid', 'FIXTURE_KEY'),
                session.budget, late_reply, records=session.model_records, api_keys={'FIXTURE_KEY': 'fixture'})
            with patch('dual_agent_explore.models.bounded_transport', side_effect=lambda transport, *args: transport(*args)):
                result = session.run()
        self.assertEqual(result['stop_reason'], 'runtime_exhausted')
        self.assertEqual(result['errors'], [])
        self.assertEqual(self.adapter.executions, [])
        self.assertEqual(result['last_inference']['output'], output)
        self.assertTrue(result['last_inference']['returned_after_runtime_limit'])
        self.assertEqual(session.budget.deadline, 720)
        self.assertTrue(self.adapter.closed)
        saved = json.loads((session.run_dir / 'last_inference.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['output'], output)
        self.assertIn(output, (session.run_dir / 'explorer.log').read_text(encoding='utf-8'))
        console = io.StringIO()
        with redirect_stdout(console):
            self.assertEqual(print_run_result(result), 0)
        self.assertIn(output, console.getvalue())
        self.assertIn('正常退出', console.getvalue())

    def test_late_detector_reply_is_retained_before_finalization(self):
        session = self.session([fixtures.decision(targets=[fixtures.target()])], [])
        before = self.adapter.capture()
        session.next_action(before)
        self.adapter.execute(session.pending['action'], before)
        output = json.dumps(fixtures.detection(1))
        with patch('dual_agent_explore.models.time.monotonic') as clock:
            clock.return_value = 590
            session.budget.deadline = 600
            def late_reply(*args):
                clock.return_value = 605
                return {'choices': [{'message': {'content': output}, 'finish_reason': 'stop'}]}
            session.detector.client = ModelClient(
                Profile('openai_chat', 'fixture', 'https://example.invalid', 'FIXTURE_KEY'),
                session.budget, late_reply, records=session.model_records, api_keys={'FIXTURE_KEY': 'fixture'})
            with patch('dual_agent_explore.models.bounded_transport', side_effect=lambda transport, *args: transport(*args)):
                session.after_action(self.adapter.capture())
                result = session.finalize()
        self.assertEqual(result['stop_reason'], 'runtime_exhausted')
        self.assertEqual(session.trace[-1]['detection_status'], 'completed')
        self.assertEqual(result['last_inference']['purpose'], 'step_detection')
        self.assertEqual(result['last_inference']['output'], output)
        self.assertEqual(session.model_records[-1]['purpose'], 'scenario_detection')
        self.assertEqual(len(self.adapter.executions), 1)


class ShutdownWaitTests(unittest.TestCase):
    def test_inflight_wait_is_capped_by_remaining_shutdown_time(self):
        with patch('dual_agent_explore.models.time.monotonic') as clock:
            clock.return_value = 0
            budget = Budget(Limits(runtime_seconds=10, finish_seconds=5))
            clock.return_value = 9
            def timeout(*args):
                self.assertEqual(args[-1], 6)
                clock.return_value = 15
                raise TimeoutError('no reply')
            client = ModelClient(Profile('openai_chat', 'fixture', 'https://example.invalid', 'FIXTURE_KEY'),
                                 budget, timeout, api_keys={'FIXTURE_KEY': 'fixture'})
            with patch('dual_agent_explore.models.bounded_transport', side_effect=lambda transport, *args: transport(*args)):
                with self.assertRaises(RuntimeExhausted):
                    client.call(Request('', 'JSON'))
            self.assertEqual(budget.deadline, 15)
            budget.begin_finish()
            self.assertEqual(budget.deadline, 15)
            self.assertEqual(budget.requests, 1)
            self.assertNotEqual(client.records[0]['status'], 'error')

    def test_invalid_late_reply_does_not_start_format_retry(self):
        with patch('dual_agent_explore.models.time.monotonic') as clock:
            clock.return_value = 0
            budget = Budget(Limits(runtime_seconds=10))
            clock.return_value = 9
            def reply(*args):
                clock.return_value = 11
                return {'choices': [{'message': {'content': '{invalid'}, 'finish_reason': 'stop'}]}
            client = ModelClient(Profile('openai_chat', 'fixture', 'https://example.invalid', 'FIXTURE_KEY'),
                                 budget, reply, api_keys={'FIXTURE_KEY': 'fixture'})
            with patch('dual_agent_explore.models.bounded_transport', side_effect=lambda transport, *args: transport(*args)):
                with self.assertRaises(RuntimeExhausted):
                    call_json(client, Request('', 'JSON'))
            self.assertEqual(budget.requests, 1)
            self.assertEqual(client.records[-1]['output'], '{invalid')
