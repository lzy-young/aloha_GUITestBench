"""Logging contracts: the same context, decisions and call counts as execution."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from dual_agent_explore.memory import ExperienceStore
from dual_agent_explore.input_projection import experiences
from dual_agent_explore.evaluation import DualAgentAdapter
from dual_agent_explore.tests import test_framework as fixtures


def events(path, title=None):
    records = []
    for block in path.read_text(encoding="utf-8").split("=" * 72):
        heading, _, payload = block.strip().partition("\n")
        if heading and (title is None or heading.startswith(title)):
            records.append(json.loads(payload))
    return records


class Collection:
    def __init__(self):
        self.rows, self.queries, self.distance = {}, 0, 0.1

    def count(self):
        return len(self.rows)

    def upsert(self, ids, documents, metadatas):
        self.rows[ids[0]] = metadatas[0]

    def query(self, **kwargs):
        self.queries += 1
        sid = next(iter(self.rows))
        return {"ids": [[sid]], "metadatas": [[self.rows[sid]]], "distances": [[self.distance]]}


class RecallLoggingTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.FrameworkTests()
        self.fixture.setUp()
        self.root, self.adapter = self.fixture.root, self.fixture.adapter

    def tearDown(self):
        self.fixture.tearDown()

    def store(self):
        return ExperienceStore(self.root / "bank", self.root / "index", collection=Collection())

    def ingest(self, store):
        return store.ingest({"state_summary": {"page_pattern": "notes", "description": "notes"},
                            "experiences": [{"strategy_description": "先保存再验证列表", "evidence_steps": [1]}]},
                            "human.md", {1})

    def test_real_recall_cache_context_and_duplicate_task_binding(self):
        memory = self.store()
        sid = self.ingest(memory)
        goal = fixtures.target(goal="创建并保存")
        s = self.fixture.session([fixtures.decision(targets=[goal]), fixtures.decision(targets=[goal])],
                                 [fixtures.detection(1), fixtures.detection(2)], memory=memory)
        observation = self.adapter.capture()
        s._observe(observation)
        s.graph.pages[observation.page_id]["description"] = "notes"
        # A valid action can leave the same page visible: this must reuse recall.
        with patch.object(self.adapter, "execute", side_effect=lambda action, before: self.adapter.executions.append(action)):
            for _ in range(2):
                before = self.adapter.capture()
                action = s.next_action(before)
                self.adapter.execute(action, before)
                s.after_action(self.adapter.capture())
        recalls = events(s.recall_log)
        bindings = events(s.explorer.log_path, "Explorer 程序任务绑定")
        self.assertEqual([e["cache_hit"] for e in recalls], [False, True])
        self.assertEqual(memory.collection.queries, 1)
        self.assertEqual(len(s.explorer.client.calls), 2)
        self.assertEqual(len(s.detector.client.calls), 2)
        self.assertEqual(len(self.adapter.executions), 2)
        self.assertEqual(len(s.graph.targets), 1)
        self.assertIsNone(recalls[0]["current_task"])
        self.assertEqual(recalls[1]["current_task"]["id"], s.target["id"])
        for index, record in enumerate(recalls):
            context = json.loads(s.explorer.client.calls[index].text)
            self.assertEqual(experiences(record["experiences"]), context["experience"])
            self.assertIn("_source_trace", record["experiences"][0]["experiences"][0])
            self.assertNotIn("_source_trace", context["experience"][0]["experiences"][0])
            self.assertEqual(record["decision_id"], context["decision_id"])
            self.assertEqual(record["decision_id"], bindings[index]["decision_id"])
            self.assertEqual(record["matches"][0]["state_id"], sid)
            self.assertEqual(record["experiences"][0]["experiences"][0]["_source_trace"], "human.md")
            self.assertEqual(record["matches"][0]["similarity"], 0.9)
            self.assertTrue(Path(record["matches"][0]["file"]).is_file())
            self.assertEqual(record["query"], "notes. notes")
            self.assertEqual((record["top_k"], record["threshold"]), (3, 0.75))
            self.assertGreaterEqual(record["seconds"], 0)
            self.assertEqual(bindings[index]["本次绑定任务"]["id"], s.target["id"])
            self.assertEqual(bindings[index]["action_status"], "prepared")

    def test_empty_reasons_and_retrieval_failure_leave_original_error(self):
        empty, unmatched, failing = self.store(), self.store(), self.store()
        self.ingest(unmatched)
        unmatched.threshold = 0.95
        self.ingest(failing)
        for memory, reason in ((None, "memory_unavailable"), (empty, "empty_store"), (unmatched, "no_match")):
            with self.subTest(reason=reason):
                s = self.fixture.session([fixtures.decision(targets=[fixtures.target()])], [], memory=memory)
                s.next_action(self.adapter.capture())
                event = events(s.recall_log)[0]
                self.assertEqual(event["empty_reason"], reason)
                self.assertEqual(event["experiences"], [])
                self.assertEqual(json.loads(s.explorer.client.calls[0].text)["experience"], [])
        s = self.fixture.session([], [], memory=failing)
        original = RuntimeError("检索连接中断")
        with patch.object(failing.collection, "query", side_effect=original), self.assertRaises(RuntimeError) as caught:
            s.next_action(self.adapter.capture())
        self.assertIs(caught.exception, original)
        event = events(s.recall_log)[0]
        self.assertEqual(event["empty_reason"], "error")
        self.assertIn("检索连接中断", event["error"])
        self.assertEqual(s.explorer.client.calls, [])
        self.assertEqual(failing.last_recall["empty_reason"], "error")

    def test_navigation_and_invalid_action_are_not_logged_as_executed(self):
        s = self.fixture.session([fixtures.decision(), fixtures.decision(action={"action_type": "click", "element_id": 99})], [])
        before = self.adapter.capture()
        s._observe(before)
        tid = s.graph.add_targets([fixtures.target()], before)[0]
        self.adapter.page = 1
        s.next_action(self.adapter.capture())
        self.assertTrue(s.navigating)
        # The prepared action was rejected as stale by the host, so re-decide.
        s.pending = None
        with self.assertRaises(ValueError):
            s.next_action(self.adapter.capture())
        records = events(s.explorer.log_path, "Explorer 程序任务绑定")
        self.assertEqual([r["action_status"] for r in records], ["prepared", "not_prepared"])
        self.assertTrue(all(r["是否正在导航"] for r in records))
        self.assertTrue(all(r["本次绑定任务"]["id"] == tid for r in records))
        recalls = events(s.recall_log)
        self.assertTrue(all(r["current_task"]["id"] == tid for r in recalls))
        self.assertEqual(s.trace, [])
        self.assertEqual(self.adapter.executions, [])

    def test_finishing_new_task_keeps_binding_after_current_is_cleared(self):
        s = self.fixture.session([fixtures.decision(targets=[fixtures.target()], kind="blocked")], [])
        self.assertIsNone(s.next_action(self.adapter.capture()))
        self.assertIsNone(s.target)
        record = events(s.explorer.log_path, "Explorer 程序任务绑定")[0]
        self.assertEqual(record["本次绑定任务"]["id"], next(iter(s.graph.targets)))
        self.assertEqual(record["本次绑定任务"]["status"], "blocked")
        self.assertEqual(record["action_status"], "no_action")

    def test_benchmark_entry_uses_same_logs_and_only_host_executes(self):
        s = self.fixture.session([fixtures.decision()], [], task="验证保存")
        adapter = DualAgentAdapter.__new__(DualAgentAdapter)
        adapter.session = s
        adapter.snapshot = lambda observation: observation
        observation = self.adapter.capture()
        action = adapter.call(observation)
        self.assertEqual(json.loads(action[0])["action_type"], "click")
        self.assertEqual(self.adapter.executions, [])
        recall = events(s.recall_log)[0]
        binding = events(s.explorer.log_path, "Explorer 程序任务绑定")[0]
        self.assertEqual(recall["current_task"]["goal"], "验证保存")
        self.assertEqual(recall["current_task"]["id"], binding["本次绑定任务"]["id"])
        self.assertEqual(recall["decision_id"], binding["decision_id"])


class RecallDiagnosticsTests(unittest.TestCase):
    def test_empty_cache_and_index_unavailable(self):
        with tempfile.TemporaryDirectory() as root:
            store = ExperienceStore(root, root, collection=Collection())
            with patch.object(store.collection, "count", wraps=store.collection.count) as count:
                for cached in (False, True):
                    self.assertEqual(store.recall({"description": "empty"}), [])
                    self.assertEqual(store.last_recall["cache_hit"], cached)
                    self.assertEqual(store.last_recall["empty_reason"], "empty_store")
                self.assertEqual(count.call_count, 1)
            no_index = ExperienceStore(root, root, use_chroma=False)
            no_index.recall({"description": "test"})
            self.assertEqual(no_index.last_recall["empty_reason"], "index_unavailable")
            no_index.recall({})
            self.assertEqual(no_index.last_recall["empty_reason"], "empty_query")

    def test_ingest_and_rebuild_invalidate_cache_diagnostics(self):
        with tempfile.TemporaryDirectory() as root:
            store = ExperienceStore(root, root, collection=Collection())
            summary = {"description": "saved"}
            self.assertEqual(store.recall(summary), [])
            store.ingest({"state_summary": summary, "experiences": [{"strategy_description": "save"}]}, "human")
            self.assertEqual(store.cache_diagnostics, {})
            self.assertTrue(store.recall(summary))
            self.assertFalse(store.last_recall["cache_hit"])
            store.rebuild()
            self.assertEqual(store.cache_diagnostics, {})
            store.recall(summary)
            self.assertFalse(store.last_recall["cache_hit"])
