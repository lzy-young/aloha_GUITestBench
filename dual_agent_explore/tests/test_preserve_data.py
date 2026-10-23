import json
import unittest
from unittest.mock import Mock, patch

from dual_agent_explore.agents import EXPLORER_SYSTEM
from dual_agent_explore.evaluation import DualAgentAdapter
from dual_agent_explore.observation import AndroidAdapter
from dual_agent_explore.tests import test_framework as fixtures
from dual_agent_explore.tests.test_framework import decision, detection, target


class PreserveRunDataTests(unittest.TestCase):
    setUp = fixtures.FrameworkTests.setUp
    tearDown = fixtures.FrameworkTests.tearDown
    session = fixtures.FrameworkTests.session

    def perform(self, session):
        before = self.adapter.capture()
        action = session.next_action(before)
        self.adapter.execute(action, before)
        session.after_action(self.adapter.capture())

    def test_legacy_clean_data_flags_cannot_rollback_newly_saved_data(self):
        first = decision(targets=[target()])
        following = decision()
        first['needs_clean_data'] = following['needs_clean_data'] = True
        session = self.session([first, following], [detection(1), detection(2)])
        saved_items = []
        original_execute = self.adapter.execute
        def execute(action, before):
            original_execute(action, before)
            if not saved_items:
                saved_items.append('Explorer Test Dish')
        self.adapter.execute = execute
        self.perform(session)
        self.perform(session)
        self.assertEqual(saved_items, ['Explorer Test Dish'])
        self.assertEqual(self.adapter.restores, 0)
        self.assertEqual(len(self.adapter.executions), 2)
        self.assertEqual([edge['action']['action_type'] for edge in session.graph.edges], ['click', 'click'])
        self.assertNotIn('needs_clean_data', EXPLORER_SYSTEM)
        self.assertNotIn('restores', session.target)

    def test_model_blocked_goal_keeps_state_and_records_reason(self):
        blocked = decision(kind='blocked')
        blocked['reason'] = 'Required category is unavailable'
        session = self.session([decision(targets=[target()]), blocked], [detection(1), detection(1)])
        self.perform(session)
        page = self.adapter.page
        self.assertIsNone(session.next_action(self.adapter.capture()))
        finished = next(iter(session.graph.targets.values()))
        self.assertEqual(finished['status'], 'blocked')
        self.assertEqual(finished['end_reason'], blocked['reason'])
        self.assertEqual(self.adapter.page, page)
        self.assertEqual(self.adapter.restores, 0)

    def test_progress_repeat_and_navigation_limits_end_goal_without_restore(self):
        for kind, count in (('repeated', 3), ('no_progress', 8), ('navigation', 2)):
            with self.subTest(limit=kind):
                actions = [decision(action={'action_type': 'long_press' if kind == 'no_progress' and i % 2 else 'click',
                                            'element_id': 0}, targets=[target()] if not i else []) for i in range(count)]
                reports = [dict(detection(i), progress=False) for i in range(1, count + 1)]
                session = self.session(actions, reports + [detection(count)])
                self.adapter.page = 0
                self.adapter.executions = []
                self.adapter.execute = lambda action, before: self.adapter.executions.append(action)
                for i in range(count):
                    before = self.adapter.capture()
                    action = session.next_action(before)
                    if kind == 'navigation':
                        session.navigating = True
                        session.target['page'] = 'unreachable'
                        self.config.limits.navigation_actions = count
                    self.adapter.execute(action, before)
                    session.after_action(self.adapter.capture())
                finished = next(iter(session.graph.targets.values()))
                self.assertEqual(finished['status'], 'incomplete')
                self.assertEqual(finished['end_reason'], 'Attempt reached progress/action limit')
                self.assertEqual(len(self.adapter.executions), count)
                self.assertEqual(self.adapter.restores, 0)
                self.assertFalse(any(edge['action']['action_type'] == 'restore_snapshot' for edge in session.graph.edges))

    def test_leaving_app_reopens_and_continues_untested_queue_without_restoring(self):
        session = self.session([decision(targets=[target('backup'), target('settings')]), decision(),
                                decision(kind='complete')] + [decision(kind='scope_exhausted')] * 3,
                               [detection(1), detection(1, 'pass'), detection(2), detection(2, 'pass')])
        self.adapter.in_app = lambda observation: observation.page_id == '0' or self.adapter.reopens > 0
        result = session.run()
        finished = list(session.graph.targets.values())
        self.assertNotEqual(result['stop_reason'], 'error')
        self.assertEqual(result['errors'], [])
        self.assertEqual([(t['goal'], t['verdict']) for t in finished], [('backup', 'pass'), ('settings', 'pass')])
        self.assertEqual(self.adapter.restores, 0)
        self.assertEqual(self.adapter.reopens, 1)
        self.assertEqual(len(self.adapter.executions), 2)
        self.assertEqual(result['application_recovery_statistics'], {'reopened': 1, 'failed': 0})
        self.assertTrue(self.adapter.closed)

    def test_evaluation_boundary_reopens_then_reobserves_without_resetting(self):
        session = self.session([], [])
        session._observe(self.adapter.capture())
        self.adapter.page = 1
        self.adapter.in_app = lambda observation: observation.page_id == '0'
        adapter = DualAgentAdapter.__new__(DualAgentAdapter)
        adapter.session = session
        adapter.snapshot = lambda observation: self.adapter.capture()
        self.assertEqual(adapter.call(None), ['REOBSERVE'])
        self.assertIsNone(session.stop_reason)
        self.assertEqual(self.adapter.restores, 0)
        self.assertEqual(self.adapter.reopens, 1)
        self.assertTrue(session.resume_work_requested)

    def test_initial_prepare_still_passes_preset_data_and_opens_app_once(self):
        manager = Mock()
        manager.prepare_environment.return_value = True
        adapter = AndroidAdapter(manager, 'broccoli', self.root)
        # Controlled preset contents verify they reach the existing preparation
        # API; runtime restoration is no longer exposed by this adapter.
        with patch('dual_agent_explore.observation.Path.exists', return_value=True), \
             patch('dual_agent_explore.observation.Path.read_text', return_value=json.dumps({'broccoli': {'recipes': ['preset']}})):
            adapter.prepare()
        manager.prepare_environment.assert_called_once_with('broccoli', db_data={'recipes': ['preset']}, force_reinstall=False)
        manager.open_app.assert_called_once_with('broccoli')
        manager.restore_snapshot.assert_not_called()
        self.assertFalse(hasattr(adapter, 'restore'))
