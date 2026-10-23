"""Continuous scenario engine; device execution and feedback are explicit phases."""
import json
import copy
import hashlib
import re
import time
import uuid
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from .agents import ExplorerAgent, DetectorAgent, validate_targets
from .graph import ExplorationGraph
from .models import Budget, BudgetExhausted, RuntimeExhausted, ModelClient, ModelError
from .memory import ExperienceStore
from .observation import convert_action
from .utils import atomic_json, append_log
from .task_review import TaskIndex, factual_reflection, validate_intent
from .exploration_policy import generation_guidance, coverage_statistics, workflow_coverage


class ExplorationSession:
    def __init__(self, config, app, output, adapter=None, memory=None, task=None, clients=None):
        self.config, self.app, self.adapter, self.memory = config, app, adapter, memory
        self.output = Path(output)
        self.run_id = datetime.now().strftime("%Y%m%d-%H%M%S-%f") + "-" + uuid.uuid4().hex[:8]
        self.run_dir = self.output / "runs" / app / self.run_id
        self.run_dir.mkdir(parents=True, exist_ok=False)
        self.graph, self.budget, self.model_records = ExplorationGraph(), Budget(config.limits), []
        clients = clients or {role: ModelClient.for_role(config, role, self.budget, self.model_records)
                             for role in ("explorer", "detector")}
        for role, client in clients.items():
            client.role = role
        task_settings = replace(config.task_memory, mode="exact") if task else config.task_memory
        self.semantic_tasks = task_settings.mode == "semantic"
        self.local_reflection = self.semantic_tasks and task_settings.local_reflection
        self.task_index = TaskIndex() if self.semantic_tasks else None
        self.task_reviews, self.task_feedback = [], []
        self.explorer = ExplorerAgent(clients["explorer"], self.run_dir / "explorer.log", config.input, task_settings)
        self.decision_sequence = 0
        self.task_event_cursor = self.generation_stalls = 0
        self.recovery_evaluated, self.task_recoveries = set(), []
        self.application_recoveries, self.resume_work_requested = [], False
        self.recall_log = self.run_dir / "experience_recall.log"
        self.recall_log.touch()
        self.explorer.log_path.touch()
        self.detector = DetectorAgent(clients["detector"], config.input, self.run_dir / "detector.log")
        self.target = self.pending = self.last_observation = None
        self.task, self.trace, self.bugs, self.pending_work, self.errors = task, [], [], [], []
        self.raw_bug_count = 0
        self.stop_reason = None
        self.no_progress = self.same_action_count = self.navigation_count = 0
        self.last_action = None
        self.navigating = False
        self.finalized = False
        self.stage_times = []
        self.related_experience = []
        atomic_json(self.run_dir / "config.json", config.snapshot())
        atomic_json(self.run_dir / "prompts.json", {"explorer": self.explorer.system, "detector": self.detector.system})

    def checkpoint(self):
        self.graph.current.update(task=self.target["id"] if self.target else None,
                                  actions=self.budget.actions, requests=self.budget.requests,
                                  stop_reason=self.stop_reason,
                                  remaining_actions=max(0, self.config.limits.max_actions - self.budget.actions),
                                  remaining_requests=max(0, self.config.limits.max_requests - self.budget.requests),
                                  remaining_seconds=max(0, self.budget.deadline - time.monotonic()),
                                  finishing=self.budget.finishing, no_progress=self.no_progress,
                                  repeated_action_count=self.same_action_count, navigation_actions=self.navigation_count)
        self.graph.save(self.run_dir / "graph.json")
        atomic_json(self.run_dir / "trajectory.json", self.trace)
        atomic_json(self.run_dir / "bugs.json", self.bugs)
        atomic_json(self.run_dir / "model_requests.json", self.model_records)
        atomic_json(self.run_dir / "pending_work.json", self.pending_work)
        atomic_json(self.run_dir / "task_recoveries.json", self.task_recoveries)
        atomic_json(self.run_dir / "application_recoveries.json", self.application_recoveries)
        if self.semantic_tasks:
            atomic_json(self.run_dir / "task_reviews.json", self.task_reviews)

    def _observe(self, observation):
        fresh = self.graph.observe(observation)
        self.last_observation = observation
        if self.task and not self.graph.targets:
            key = hashlib.sha256(self.task.encode()).hexdigest()[:16]
            self.graph.add_targets([{"goal": self.task, "strategy": "benchmark_task", "entry": None,
                 "preconditions": [], "verification_points": [self.task], "experience_sources": [],
                 "task_identity": {"business_key": "benchmark." + key, "condition_keys": [],
                                   "verification_keys": ["specified_result"]},
                 "retry_of": None, "retry_reason": None}], observation)
        if self.target:
            self.graph.ledger.touch(self.target, observation.page_id)
        return fresh

    def _start_target(self, target):
        if target["status"] != "pending":
            raise RuntimeError("Only a pending task can be started")
        reason, matched = self.graph.ledger.start_allowed(target)
        if reason:
            target.update(status="skipped", end_reason=reason)
            self.graph.ledger.touch(target)
            self.graph.ledger.event(stage="pre_execution", target_id=target["id"], test_id=target["test_id"],
                                    accepted=False, reason=reason, matched_execution_id=matched)
            return False
        self.target = target
        target["started_order"] = 1 + sum(t["attempts"] for t in self.graph.targets.values())
        target.update(status="running", attempts=target["attempts"] + 1)
        self.graph.ledger.touch(target)
        self.no_progress = self.same_action_count = self.navigation_count = 0
        self.last_action = None
        destination = target["page"]
        self.navigating = destination != self.graph.current.get("page")
        return True

    @staticmethod
    def _task_log(target):
        return {key: target.get(key) for key in ("id", "goal", "status", "verification_points")} if target else None

    def _recall(self, summary, observation, decision_id):
        started, experience, error = time.monotonic(), [], None
        try:
            experience = self.memory.recall(summary) if self.memory else []
            return experience
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            details = dict(getattr(self.memory, "last_recall", None) or {})
            reason = ("error" if error else "memory_unavailable" if self.memory is None
                      else details.get("empty_reason") or ("no_match" if not experience else None))
            append_log(self.recall_log, "经验召回原文（实际注入内容见模型请求 input.text）", {
                "decision_id": decision_id, "page_id": observation.page_id, "screenshot": observation.image,
                "current_task": self._task_log(self.target), "navigating": self.navigating,
                "query": details.get("query", ExperienceStore.text(summary)),
                "top_k": details.get("top_k", self.config.memory["top_k"]),
                "threshold": details.get("threshold", self.config.memory["threshold"]),
                "cache_hit": details.get("cache_hit"), "seconds": time.monotonic() - started,
                "empty_reason": reason,
                "空结果说明": {"memory_unavailable": "未接入经验库", "index_unavailable": "经验索引未接入",
                    "empty_store": "经验库为空", "empty_query": "查询文本为空",
                    "no_match": "没有满足条件的匹配", "error": "检索失败"}.get(reason),
                "returned_count": len(experience), "matches": details.get("matches", []),
                "experiences": experience, "error": error or details.get("error")})

    def next_action(self, observation):
        if self.stop_reason:
            return None
        if self.pending:
            raise RuntimeError("Feedback is required before asking for another action")
        self.budget.check(action=True)
        self.decision_sequence += 1
        decision_id = f"D{self.decision_sequence:06d}"
        self._observe(observation)
        if self.target and observation.page_id == self.target["page"]:
            self.navigating = False
        selection_started = time.monotonic()
        if not self.target:
            if self.resume_work_requested:
                self._requeue_unstarted_work()
            chosen = self.graph.select(observation.page_id, prefer_uncovered=self.task is None)
            if chosen:
                self._start_target(chosen)
                self.resume_work_requested = False
            elif self.resume_work_requested:
                # Reopening resumes registered work before asking for new goals.
                # A skipped recovery candidate does not hide the remaining ones.
                if self._restore_pending_candidates(observation, decision_id):
                    self.checkpoint()
                    return None
                if self._recovery_candidates(observation, after_reopen=True):
                    added = self._recover_task(observation, decision_id, after_reopen=True)
                    self.resume_work_requested = not added
                    self.checkpoint()
                    return None
                self.resume_work_requested = False
        if not self.target and self.task is None and self._recovery_candidates(observation):
            # One recoverable failure gets the next boundary before fresh goals.
            if self._recover_task(observation, decision_id):
                self.checkpoint()
                return None
        selection_seconds = time.monotonic() - selection_started
        allow_new_targets = self.target is None and self.task is None
        page = self.graph.pages[observation.page_id]
        summary = {"page_pattern": page["description"], "description": page["description"]}
        if not summary["description"]:
            summary["description"] = "; ".join(str(e.get("text") or e.get("content_description") or e.get("class_name"))
                                                 for e in observation.elements)[:3000]
        experience = self._recall(summary, observation, decision_id)
        self.related_experience = experience
        context = {"decision_id": decision_id, "navigating": self.navigating,
                   "observation": observation.public(), "current_target": self.target,
                   "task_constraint": self.task, "experience": experience,
                   "history": self.trace[-2:] if allow_new_targets else self.trace[-8:],
                   "allow_new_targets": allow_new_targets,
                   "uncovered_entries": [],
                   "navigation_reference": []}
        memory_started = time.monotonic()
        if allow_new_targets:
            context["coverage_guidance"] = generation_guidance(self.graph)
            context["uncovered_entries"] = self.graph.generation_frontier(
                observation.page_id, offset=self.decision_sequence - 1)
            settings = self.config.task_memory
            context["task_memory"] = self.graph.ledger.context(
                observation, settings.prompt_max_chars, settings.facts_max_chars,
                settings.detail_max_chars, settings.detail_max_records)
            if self.semantic_tasks:
                context["task_feedback"] = self.task_feedback
        if self.navigating:
            context["navigation_reference"] = self.graph.edges[-20:]
        memory_seconds = time.monotonic() - memory_started
        bound_target, bound_navigation, decision_error = self.target, self.navigating, None
        admission_seconds = 0
        try:
            decision = self.explorer.decide(context, observation)
            # A response received during shutdown is evidence to retain, not
            # permission to enqueue or execute another Android operation.
            self.budget.check(action=True)
            page["description"] = decision.get("description", page["description"])
            admission_started = time.monotonic()
            if allow_new_targets:
                added = self._admit_candidates(decision.get("new_targets", []), observation, decision_id)
                first = self.graph.last_admissions[0] if self.graph.last_admissions else None
                # An action/termination belongs to the ORIGINAL first candidate.
                # If rejected, do not bind it to a different admitted candidate.
                if first and first["accepted"]:
                    self._start_target(self.graph.targets[first["target_id"]])
                self.generation_stalls = 0 if added else self.generation_stalls + 1
                if not added and not any(t["status"] == "pending" for t in self.graph.targets.values()):
                    if self._recover_task(observation, decision_id):
                        # The generating response belongs to no admitted task.
                        # Recovery only enqueues work; never reuse that response's action.
                        self.checkpoint()
                        return None
            elif decision.get("new_targets"):
                self.graph.ledger.event(stage="generation_disabled", accepted=False,
                                        reason="current_or_fixed_task", candidates=decision["new_targets"])
            admission_seconds = time.monotonic() - admission_started
            bound_target, bound_navigation = self.target, self.navigating
            kind = decision["decision"]
            recovery_remaining = bool(self._recovery_candidates(observation)) if allow_new_targets else False
            if kind == "scope_exhausted":
                if (self.target or any(t["status"] == "pending" for t in self.graph.targets.values())
                        or self.graph.uncovered() or recovery_remaining):
                    if not allow_new_targets or self.target:
                        raise ModelError("Premature scope exhaustion: unhandled goals or entries remain")
                else:
                    self.stop_reason = ("blocked" if any(t["status"] in ("blocked", "incomplete") for t in self.graph.targets.values())
                                        else "known_scope_exhausted")
                    self.checkpoint()
                    return None
            if allow_new_targets and self.target is None:
                if self.generation_stalls >= 3 and not recovery_remaining:
                    self.stop_reason = "task_generation_stalled"
                self.checkpoint()
                return None
            if kind in ("complete", "blocked"):
                if not self.target:
                    raise ModelError("No current scenario to finish")
                self.finish_target("completed" if kind == "complete" else "blocked", decision.get("reason", ""))
                self.checkpoint()
                return None
            if not self.target:
                raise ModelError("Explorer must generate an evidence-checkable target before acting")
            action = convert_action(decision["action"], observation)
            self.pending = {"before": observation, "action": action, "decision": decision,
                            "started": observation.captured,
                            "phase": "navigation" if self.navigating else "testing",
                            "locator": observation.elements[decision["action"]["element_id"]]
                            if "element_id" in decision["action"] else None}
            self.checkpoint()
            return action
        except Exception as exc:
            decision_error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            events = self.graph.ledger.events[self.task_event_cursor:]
            self.task_event_cursor = len(self.graph.ledger.events)
            append_log(self.explorer.log_path, "Explorer 任务记忆选择与查重", {
                "decision_id": decision_id, "allow_new_targets": allow_new_targets,
                "selection_seconds": selection_seconds, "memory_selection_seconds": memory_seconds,
                "admission_seconds": admission_seconds, "events": events,
                "coverage_guidance": context.get("coverage_guidance"),
                "consecutive_generation_stalls": self.generation_stalls})
            status = "not_prepared" if decision_error else "prepared" if self.pending else "no_action"
            self.explorer.log_task_binding(decision_id, self._task_log(bound_target), bound_navigation,
                                           status, decision_error)

    def _recovery_candidates(self, observation, after_reopen=False):
        if self.task is not None or (not after_reopen and not self.config.task_memory.recovery_enabled):
            return []
        candidates = self.graph.ledger.recovery_candidates(
            observation, self.graph.distances(observation.page_id), self.recovery_evaluated)
        if after_reopen:
            referenced = {w.get("target") for w in self.pending_work if w.get("status") != "resolved"}
            candidates.sort(key=lambda t: t["id"] not in referenced)
        return candidates

    def _requeue_unstarted_work(self):
        """Restore registered but never attempted work, including pending-work references."""
        if self.task is not None:
            return
        referenced = {w.get("target") for w in self.pending_work if w.get("status") != "resolved"}
        items = sorted(self.graph.ledger.items.values(),
                       key=lambda item: not any(eid in referenced for eid in item["execution_ids"]))
        for item in items:
            records = self.graph.ledger.records(item)
            source = records[-1]
            if source["status"] not in ("incomplete", "blocked") or any(t["attempts"] for t in records):
                continue
            reason, _ = self.graph.ledger.start_allowed(source)
            if reason:
                continue
            source["status"] = "pending"
            self.graph.ledger.touch(source)
            self.graph.ledger.event(stage="reopen_selection", target_id=source["id"],
                                    reason="Resume registered untested task", pending_work=source["id"] in referenced)

    def _restore_pending_candidates(self, observation, decision_id):
        """Retry structured admission work, never turn a summary error into a GUI task."""
        if self.task is not None:
            return False
        for work in list(self.pending_work):
            if (work.get("stage") != "task_review" or work.get("resume_attempted")
                    or work.get("status") in ("resolved", "scheduled") or not work.get("candidates")):
                continue
            self.budget.check(action=True)
            work["resume_attempted"] = True
            candidates = copy.deepcopy(work["candidates"])
            try:
                for candidate in candidates:
                    candidate["entry"] = None  # Original observation's IDs are stale after reopening.
                validate_targets(candidates, observation)
            except (ModelError, TypeError) as exc:
                work.update(status="invalid", resume_reason=str(exc))
                continue
            added = self._admit_candidates(candidates, observation, decision_id)
            work.update(status="scheduled" if added else "rejected", resumed_target_ids=added,
                        resume_admissions=copy.deepcopy(self.graph.last_admissions))
            self.graph.ledger.event(stage="pending_work_resume", accepted=bool(added), target_ids=added)
            self.checkpoint()
            if added:
                return True
        return False

    def _recover_task(self, observation, decision_id, after_reopen=False):
        candidates = self._recovery_candidates(observation, after_reopen=after_reopen)
        if not candidates:
            return False
        self.budget.check(action=True)
        source = candidates[0]
        self.recovery_evaluated.add(source["id"])
        event = {"decision_id": decision_id, "source_task_id": source["id"],
                 "candidate_ids": [t["id"] for t in candidates], "status": "planning"}
        self.task_recoveries.append(event)
        fields = ("id", "test_id", "goal", "strategy", "task_identity", "preconditions", "verification_points",
                  "canonical_definitions", "status", "verdict", "attempts", "steps", "end_reason",
                  "scenario_detection", "testing_reflection", "test_design")
        # A planning-only UI summary plus the current screenshot. No old locators
        # or full trajectory are needed to decide whether new evidence is obtainable.
        elements = [{k: copy.deepcopy(e[k]) for k in ("text", "hint_text", "content_description",
                    "resource_id", "is_enabled", "is_checked", "is_selected") if k in e}
                    for e in observation.elements if e.get("text") or e.get("hint_text")
                    or e.get("content_description") or e.get("is_clickable") or e.get("is_editable")]
        context = {"decision_id": decision_id, "target": {k: copy.deepcopy(source[k]) for k in fields if k in source},
                   "observation": {"page_id": observation.page_id, "activity": observation.activity,
                                   "app": observation.app, "elements": elements},
                   "observation_note": "Filtered planning summary; absence here is not proof of UI absence. "
                                       "Use the current screenshot. No actions or element IDs are supplied.",
                   "attempt_count": sum(t["attempts"] for t in self.graph.ledger.records(
                       self.graph.ledger.items[source["test_id"]]))}
        try:
            plan = self.explorer.plan_retry(context, observation)
            self.budget.check(action=True)
            event["plan"] = plan
            if plan["decision"] == "skip":
                event.update(status="skipped", reason=plan["reason"])
                return False
            value = {k: copy.deepcopy(source[k]) for k in
                     ("goal", "task_identity", "preconditions", "verification_points")}
            value.update(copy.deepcopy(source.get("canonical_definitions", {})))
            if "test_design" in source:
                value["test_design"] = copy.deepcopy(source["test_design"])
            value.update(entry=None, strategy=plan["strategy"], experience_sources=[],
                         retry_of=source["id"] if context["attempt_count"] else None,
                         retry_reason=plan["retry_reason"] if context["attempt_count"] else None)
            if self.semantic_tasks:
                value["test_intent"] = copy.deepcopy(source["test_intent"])
                value["test_intent"].update(novelty_basis=plan["retry_reason"], related_task_ids=[source["id"]])
            added = self._admit_candidates([value], observation, decision_id, recovery_source=source["id"])
            if not added:
                event.update(status="rejected", admissions=copy.deepcopy(self.graph.last_admissions))
                return False
            recovered = self.graph.targets[added[0]]
            recovered.update(page=source["page"], entry_key=source.get("entry_key"),
                             recovery_of=source["id"], recovery_plan=copy.deepcopy(plan))
            self.graph.ledger.touch(recovered, source["page"])
            entry = self.graph.pages[source["page"]]["entries"].get(source.get("entry_key"))
            if entry is not None:
                entry["target_ids"].append(recovered["id"])
            self.generation_stalls = 0
            event.update(status="admitted", target_id=recovered["id"])
            return True
        except ValueError as exc:
            if str(exc) != "task_recovery context_over_budget":
                event.update(status="error", reason=str(exc))
                raise
            event.update(status="context_over_budget", reason=str(exc))
            return False
        except BudgetExhausted as exc:
            event.update(status="budget_exhausted", reason=str(exc))
            raise
        except Exception as exc:
            event.update(status="error", reason=str(exc))
            raise
        finally:
            self.graph.ledger.event(stage="recovery", **copy.deepcopy(event))
            append_log(self.explorer.log_path, "Explorer 任务记忆恢复调度", event)
            self.checkpoint()

    def _admit_candidates(self, values, observation, decision_id, recovery_source=None):
        if not self.semantic_tasks or not values:
            return self.graph.add_targets(values, observation)
        ledger, plans, remaining = self.graph.ledger, {}, {}
        event = {"decision_id": decision_id, "candidates": values, "status": "pending"}
        self.task_reviews.append(event)
        try:
            for index, value in enumerate(values):
                validate_intent(value)
                _, reason, _, matched = ledger.probe(value)
                if reason in ("already_verified", "already_running", "already_pending",
                              "attempt_limit", "retry_basis_required"):
                    plans[index] = {"exact_rejection": reason, "matched_execution_id": matched}
                else:
                    remaining[index] = value
            event["exact_checks"] = plans.copy()
            if remaining:
                retrieval_started = time.monotonic()
                context = self.task_index.context(remaining, ledger, decision_id,
                                                  self.config.task_memory.review_max_chars)
                event["retrieval_seconds"] = time.monotonic() - retrieval_started
                event["retrieval"] = context["retrieval_info"]
                event["related_test_ids"] = [r["id"] for r in context["related_tests"]]
                self.budget.check(action=True)
                result = self.detector.review_tasks(context)
                self.budget.check(action=True)
                plans.update({r["candidate_index"]: r for r in result["reviews"]})
                if recovery_source is not None:
                    for index in remaining:
                        review = plans[index]
                        if review.get("relation") != "retry" or review.get("matched_task_id") != recovery_source:
                            plans[index] = {"exact_rejection": "recovery_scope_changed",
                                            "matched_execution_id": recovery_source, "review": review}
            event.update(status="reviewed", reviews=copy_reviews(plans))
            added = self.graph.add_targets(values, observation, plans)
            event["admissions"] = list(self.graph.last_admissions)
            self.task_feedback = [{"candidate_index": a["candidate_index"], "accepted": a["accepted"],
                                   "reason": a["reason"], "matched_execution_id": a["matched_execution_id"],
                                   "review": plans[a["candidate_index"]]} for a in self.graph.last_admissions]
            self.task_index.sync(ledger)
            return added
        except Exception as exc:
            event.update(status="error", error=f"{type(exc).__name__}: {exc}")
            self.pending_work.append({"stage": "task_review", "decision_id": decision_id,
                                      "candidates": values, "reason": str(exc)})
            raise
        finally:
            append_log(self.run_dir / "task_review.log", "Task admission review", event)
            self.checkpoint()

    def recover_outside_app(self, observation):
        """Reopen the APK, preserve evidence, and resume the run's remaining work."""
        if self.stop_reason:
            return None
        self.budget.check(action=True)
        self.pending = None
        # Record the outside state without creating a fixed benchmark goal on it.
        self.graph.observe(observation)
        self.last_observation = observation
        interrupted = self.target
        reason = "Foreground application left target boundary; reopened APK to continue remaining tests"
        event = {"status": "reopening", "source_task_id": interrupted["id"] if interrupted else None,
                 "before": {"page": observation.page_id, "activity": observation.activity, "image": observation.image},
                 "attempts": []}
        self.application_recoveries.append(event)
        try:
            returned = None
            for attempt in range(1, 4):
                self.budget.check(action=True)
                outcome = {"attempt": attempt}
                event["attempts"].append(outcome)
                try:
                    cleanup = self.adapter.reopen()
                    if isinstance(cleanup, dict):
                        outcome["window_cleanup"] = cleanup
                    self.budget.check(action=True)
                    current = self.adapter.capture()
                    self.budget.check(action=True)
                    outcome.update(activity=current.activity, in_app=self.adapter.in_app(current))
                    if outcome["in_app"]:
                        returned = current
                        break
                except BudgetExhausted:
                    raise
                except Exception as exc:
                    outcome["error"] = f"{type(exc).__name__}: {exc}"
            if returned is None:
                raise RuntimeError("Unable to return to target APK after three reopen attempts")
            if interrupted and self.task is None:
                # Let the normal evidence gate decide complete vs incomplete.
                # System choosers can already demonstrate the intended result.
                # Keep last_observation on the original external evidence until
                # scenario detection has finished; reopening is not test evidence.
                contract = interrupted.get("test_design", {}).get("evidence_contract", {})
                external = (contract.get("boundary") == "external" or
                            observation.app not in (None, self.app))
                self.finish_target("incomplete" if external else "completed", reason)
                event.update(task_status=interrupted["status"], task_verdict=interrupted["verdict"])
                if external:
                    checks = (interrupted.get("scenario_detection") or {}).get("checks", [])
                    passed = [c["point"] for c in checks if c.get("verdict") in ("pass", "bug")]
                    interrupted["boundary_result"] = {
                        "in_app_checks": passed,
                        "external_checks": [p for p in interrupted["verification_points"] if p not in passed],
                        "reason": "external_application_boundary"}
                    self.pending_work.append({"stage": "external_boundary", "target": interrupted["id"],
                                              "status": "pending", "reason": reason})
                elif interrupted["verdict"] not in ("pass", "bug"):
                    self.pending_work.append({"stage": "application_boundary", "target": interrupted["id"],
                                              "status": "pending", "reason": reason})
            self.budget.check(action=True)
            self._observe(returned)
            self.resume_work_requested = self.target is None
            if self.target:  # A fixed task retains its goal instead of generating unrelated work.
                self.navigating = self.target["page"] != returned.page_id
            self.no_progress = self.same_action_count = self.navigation_count = self.generation_stalls = 0
            self.last_action = None
            event.update(status="reopened", after={"page": returned.page_id, "activity": returned.activity,
                                                    "image": returned.image})
            return returned
        except BudgetExhausted as exc:
            event.update(status="budget_exhausted", reason=str(exc))
            raise
        except Exception as exc:
            event.update(status="error", reason=f"{type(exc).__name__}: {exc}")
            self.stop_reason = "error"
            self.errors.append({"stage": "application_reopen", "error": event["reason"]})
            self.pending_work.append({"stage": "application_reopen", "target": event["source_task_id"],
                                      "reason": event["reason"]})
            return None
        finally:
            append_log(self.run_dir / "execution.log", "Application reopened to continue testing", event)
            self.checkpoint()

    def after_action(self, after, execution_error=None, execution_seconds=0):
        if not self.pending:
            raise RuntimeError("No pending action; an action may only receive one feedback event")
        pending, self.pending = self.pending, None
        before = pending["before"]
        step_id = len(self.trace) + 1
        self.budget.actions += 1
        fresh = self._observe(after) if after else False
        step = {"id": step_id, "target_id": self.target["id"], "before": before.public(),
                "after": after.public() if after else None, "action": pending["action"],
                "locator": pending["locator"], "expected": pending["decision"]["expected"],
                "explorer_progress": pending["decision"].get("progress", ""),
                "execution_error": execution_error, "execution_seconds": execution_seconds,
                "observation_seconds": before.capture_seconds + (after.capture_seconds if after else 0),
                "phase": pending["phase"],
                "detection_status": "pending"}
        self.trace.append(step)
        self.target["steps"].append(step_id)
        if after:
            self.graph.transfer(before, after, pending["action"], step_id, not execution_error, pending["locator"])
        self.checkpoint()  # Persist executed evidence before model feedback can fail.
        if not self.budget.finishing and time.monotonic() >= self.budget.deadline:
            self.stop_reason = "runtime_exhausted"
            self.budget.begin_finish("runtime_exhausted")
        elif self.budget.actions >= self.config.limits.max_actions:
            self.stop_reason = "budget_exhausted"
            self.budget.begin_finish()
        if not after:
            self.stop_reason = "error"
            self.errors.append({"stage": "step_detection", "step": step_id, "error": "Missing after observation"})
            self.pending_work.append({"stage": "step_detection", "step": step_id, "reason": "Missing after observation"})
        else:
            try:
                result = self.detector.detect({"stage": "step", "target": self.target,
                    "experience": self.related_experience,
                    "trajectory": self.step_detection_trace(), "execution_error": execution_error}, [before.image, after.image])
                step.update(detection=result, detection_status="completed")
                self._record_bugs(result, "step")
            except Exception as exc:
                step["detection_error"] = str(exc)
                if not isinstance(exc, BudgetExhausted):
                    self.errors.append({"stage": "step_detection", "step": step_id, "error": str(exc)})
                self.pending_work.append({"stage": "step_detection", "step": step_id, "reason": str(exc)})
                self.stop_reason = ("runtime_exhausted" if isinstance(exc, RuntimeExhausted) else
                                    "budget_exhausted" if isinstance(exc, BudgetExhausted) else "error")
        if self.budget.stop_reason == "runtime_exhausted" and self.stop_reason != "error":
            self.stop_reason = "runtime_exhausted"
        step["total_seconds"] = time.monotonic() - pending["started"]
        append_log(self.run_dir / "execution.log", "设备实际执行与检测", {
            "step_id": step_id, "target_id": step["target_id"], "task": self.target["goal"],
            "verification_points": self.target["verification_points"],
            "action": step["action"], "control": step["locator"], "expected": step["expected"],
            "before": {"page": before.page_id, "image": before.image},
            "after": {"page": after.page_id, "image": after.image} if after else None,
            "execution_error": execution_error, "detection": step.get("detection"),
            "detection_error": step.get("detection_error"), "trajectory": str(self.run_dir / "trajectory.json"),
            "detector_log": str(self.run_dir / "detector.log"), "request_views": str(self.run_dir / "requests")})
        progressed = fresh or bool(step.get("detection", {}).get("progress"))
        self.no_progress = 0 if progressed else self.no_progress + 1
        signature = json.dumps([pending["action"], pending["locator"]], sort_keys=True)
        unchanged = after and before.context_id == after.context_id
        self.same_action_count = self.same_action_count + 1 if signature == self.last_action and unchanged else int(bool(unchanged))
        self.last_action = signature
        if after and self.navigating:
            self.navigation_count += 1
            if after.page_id == self.target["page"]:
                self.navigating = False
        if execution_error and not self.stop_reason:
            self.finish_target("blocked", execution_error)
        if self.target and not self.stop_reason and len(self.target["steps"]) >= self.config.limits.scenario_actions:
            self.finish_target("incomplete", "Scenario action budget exhausted")
        elif self.target and not self.stop_reason and (self.no_progress >= 8 or self.same_action_count >= 3
                or (self.navigating and self.navigation_count >= self.config.limits.navigation_actions)):
            self.finish_target("incomplete", "Attempt reached progress/action limit")
        self.checkpoint()

    def scene_trace(self):
        return [step for step in self.trace if self.target and step["target_id"] == self.target["id"]]

    def step_detection_trace(self):
        """Keep early observations citable without resending all their metadata."""
        trajectory = self.scene_trace()
        if self.config.input.mode == "readable":
            return trajectory  # Deduplicate full observations without losing UI flags.
        compact = []
        element_fields = ("id", "text", "hint_text", "content_description", "class_name", "resource_id",
                          "bounds", "is_enabled", "is_checked", "is_selected", "is_editable")
        for step in trajectory[:-8]:
            evidence = {key: step[key] for key in ("id", "target_id", "action", "locator", "expected",
                        "execution_error", "phase", "detection_status") if key in step}
            for name in ("before", "after"):
                observation = step.get(name)
                evidence[name] = None if observation is None else {
                    "page_id": observation["page_id"], "activity": observation["activity"],
                    "elements": [{key: element[key] for key in element_fields
                                  if key in element and element[key] is not None and element[key] != ""}
                                 for element in observation["elements"]]}
            compact.append(evidence)
        return compact + trajectory[-8:]

    @staticmethod
    def _same_bug_event(left, right):
        if left.get("type") != right.get("type"):
            return False
        left_steps = set(left.get("evidence_steps", []))
        right_steps = set(right.get("evidence_steps", []))
        if left_steps and right_steps and left_steps & right_steps:
            return True
        def words(value):
            return set(re.findall(r"\w+", str(value).casefold()))
        a, b = words(left.get("description", "")), words(right.get("description", ""))
        return bool(a and b) and len(a & b) / len(a | b) >= 0.7

    def _record_bugs(self, result, stage):
        for bug in result.get("bugs", []):
            self.raw_bug_count += 1
            record = {**bug, "target_id": self.target["id"]}
            match = next((item for item in self.bugs
                          if item.get("target_id") == record["target_id"]
                          and self._same_bug_event(item, record)), None)
            if match is None:
                record.update(sources=[stage], occurrences=1)
                self.bugs.append(record)
                continue
            match.setdefault("sources", [match.get("source", "unknown")])
            if stage not in match["sources"]:
                match["sources"].append(stage)
            match["evidence_steps"] = sorted(set(match.get("evidence_steps", [])) |
                                             set(record.get("evidence_steps", [])))
            if len(record.get("description", "")) > len(match.get("description", "")):
                match["description"] = record["description"]
            match["occurrences"] = match.get("occurrences", 1) + 1

    def finish_target(self, requested_status, reason):
        target = self.target
        if not target:
            return
        trajectory = self.scene_trace()
        verified_steps = {s["id"] for s in trajectory if s["detection_status"] == "completed" and not s["execution_error"]}
        result = None
        try:
            if trajectory and self.last_observation:
                result = self.detector.detect({"stage": "scenario", "target": target, "trajectory": trajectory,
                      "experience": self.related_experience,
                      "execution_error": any(s["execution_error"] for s in trajectory)},
                      [trajectory[0]["before"]["image"], self.last_observation.image])
                self._record_bugs(result, "scenario")
        except Exception as exc:
            if not isinstance(exc, BudgetExhausted):
                self.errors.append({"stage": "scenario_detection", "target": target["id"], "error": str(exc)})
            self.pending_work.append({"stage": "scenario_detection", "target": target["id"], "reason": str(exc)})
        target.update(status=requested_status, verdict="inconclusive", end_reason=reason)
        if result:
            checks = {c["point"]: c for c in result.get("checks", [])}
            all_verified = all(point in checks and checks[point]["verdict"] in ("pass", "bug")
                               and set(checks[point].get("evidence_steps", [])) <= verified_steps
                               for point in target["verification_points"])
            if (trajectory and all_verified and result["verification"] in ("pass", "bug")
                    and requested_status == "completed" and len(verified_steps) == len(trajectory)):
                target["verdict"] = "bug" if any(checks[p]["verdict"] == "bug" for p in target["verification_points"]) else "pass"
                self.graph.completed_scenarios += 1
            elif requested_status == "completed":
                target["status"] = "incomplete"
            target["scenario_detection"] = result
        elif requested_status == "completed":
            target["status"] = "incomplete"
        if target["verdict"] in ("pass", "bug"):
            source_ids = {target["id"], target.get("recovery_of")}
            for work in self.pending_work:
                if (work.get("target") in source_ids and work.get("target") is not None
                        and (work.get("stage") == "application_boundary" or
                             (work.get("stage") == "summary" and work.get("reason") == "Business result remains unverified"))):
                    work.update(resolved_by=target["id"], status="resolved")
        self.graph.ledger.touch(target)
        if self.local_reflection:
            target["testing_reflection"] = factual_reflection(target)
        if self.memory and verified_steps and target["verdict"] in ("pass", "bug"):
            try:
                summary = (self.explorer.summarize(target, trajectory, reflect=True) if self.local_reflection
                           else self.explorer.summarize(target, trajectory))
                if self.local_reflection:
                    reflection = summary.pop("testing_reflection")
                    # Generated text is only advice. Verified facts are program-derived above.
                    for key in ("open_questions", "suggested_tests", "avoid_repeats"):
                        target["testing_reflection"][key] = reflection[key]
                self.memory.ingest(summary, str(self.run_dir / "trajectory.json"), verified_steps)
                target["summary_status"] = "completed"
            except Exception as exc:
                self.pending_work.append({"stage": "summary", "target": target["id"], "reason": str(exc)})
        elif self.memory and trajectory:
            self.pending_work.append({"stage": "summary", "target": target["id"], "reason": "Business result remains unverified"})
        if self.task and not self.stop_reason:
            self.stop_reason = "known_scope_exhausted" if target["status"] == "completed" else "blocked"
        self.target = None
        self.navigating = False
        self.checkpoint()

    def run(self):
        stale_decisions = 0
        try:
            observation = self.adapter.capture()
            while not self.stop_reason:
                self.budget.check(action=True)
                if not self.adapter.in_app(observation):
                    observation = self.recover_outside_app(observation)
                    if observation is None:
                        break
                    stale_decisions = 0
                    continue
                action = self.next_action(observation)
                if not action:
                    observation = self.last_observation
                    continue
                # Revalidate against a fresh state, including changed input and checked state.
                current = self.adapter.capture()
                if not self.adapter.in_app(current):
                    observation = self.recover_outside_app(current)
                    if observation is None:
                        break
                    stale_decisions = 0
                    continue
                if current.context_id != observation.context_id:
                    self.pending = None
                    observation = current
                    stale_decisions += 1
                    if stale_decisions >= 3:
                        raise RuntimeError("State changed before three consecutive decisions")
                    continue
                stale_decisions = 0
                self.budget.check(action=True)
                self.pending["before"] = current
                started, error = time.monotonic(), None
                try:
                    self.adapter.execute(action, current)
                except Exception as exc:
                    error = str(exc)
                execution_seconds = time.monotonic() - started
                try:
                    after = self.adapter.capture()
                except Exception as exc:
                    after = None
                    error = error or f"State read failed: {exc}"
                self.after_action(after, error, execution_seconds)
                observation = self.last_observation
        except KeyboardInterrupt:
            self.stop_reason = "interrupted"
        except RuntimeExhausted:
            self.stop_reason = "runtime_exhausted"
        except BudgetExhausted:
            self.stop_reason = "budget_exhausted"
        except Exception as exc:
            self.stop_reason = "error"
            self.errors.append({"stage": "run", "error": str(exc)})
        finally:
            try:
                result = self.finalize()
            finally:
                self.adapter.close()
        return result

    def finalize(self, reason=None):
        try:
            return self._finalize(reason)
        finally:
            if self.task_index and not self.task_index.closed:
                error = self.task_index.close()
                cleanup = {"closed": True, "error": error, "persistent_task_index": False}
                append_log(self.run_dir / "task_review.log", "Task index cleanup", cleanup)
                if hasattr(self, "result"):
                    self.result["task_index_cleanup"] = cleanup
                    atomic_json(self.run_dir / "result.json", self.result)
                    atomic_json(self.output / f"{self.app}_v1_result.json", self.result)

    def _finalize(self, reason=None):
        if self.finalized:
            return self.result
        self.stop_reason = reason or self.stop_reason or "interrupted"
        # Snapshot before scenario finalization adds more model requests, so
        # the reply that was in flight at the runtime limit remains easy to find.
        last_inference = dict(self.model_records[-1]) if self.model_records else None
        self.budget.begin_finish()
        self.pending = None
        if self.target:
            self.finish_target("incomplete", self.stop_reason)
        for target in self.graph.targets.values():
            if target["status"] in ("pending", "running"):
                target["status"] = "incomplete"
                self.graph.ledger.touch(target)
        self.checkpoint()
        self.result = {"version": 2, "run_id": self.run_id, "app_name": self.app,
            "stop_reason": self.stop_reason, "total_methods_tested": self.graph.completed_scenarios,
            "pages_discovered": len(self.graph.pages), "actions": self.budget.actions,
            "model_requests": self.budget.requests, "finalization_requests": self.budget.final_requests,
            "bugs": self.bugs, "bug_count": len(self.bugs),
            "raw_bug_count": self.raw_bug_count, "errors": self.errors,
            "last_inference": last_inference,
            "pending_work": self.pending_work, "online_acceptance": "not_completed",
            "exploration_coverage": coverage_statistics(self.graph),
            "application_recovery_statistics": {
                "reopened": sum(e["status"] == "reopened" for e in self.application_recoveries),
                "failed": sum(e["status"] == "error" for e in self.application_recoveries)},
            "task_recovery_statistics": {
                "evaluated": len(self.task_recoveries),
                "admitted": sum(e["status"] == "admitted" for e in self.task_recoveries),
                "verified": sum(bool(t.get("recovery_of")) and t["status"] == "completed"
                                and t["verdict"] in ("pass", "bug") for t in self.graph.targets.values())},
            "models": {role: vars(self.config.profiles[name]) for role, name in self.config.roles.items()},
            "elapsed_seconds": time.monotonic() - self.budget.started, "stage_times": self.stage_times,
            "artifacts": {name: str(self.run_dir / filename) for name, filename in {
                "graph": "graph.json", "trajectory": "trajectory.json", "bugs": "bugs.json",
                "model_requests": "model_requests.json", "pending_work": "pending_work.json",
                "last_inference": "last_inference.json", "task_recoveries": "task_recoveries.json",
                "application_recoveries": "application_recoveries.json", "explorer_log": "explorer.log",
                "experience_recall_log": "experience_recall.log", "detector_log": "detector.log",
                "execution_log": "execution.log", "request_views": "requests"}.items()}}
        durations = sorted(s["total_seconds"] for s in self.trace if "total_seconds" in s)
        self.result["phase_seconds"] = {phase: sum(s.get("total_seconds", 0) for s in self.trace if s["phase"] == phase)
                                        for phase in ("testing", "navigation")}
        self.result["request_statistics"] = {"errors": sum(r["status"] == "error" for r in self.model_records),
            "retries": sum(r["attempt"] > 0 or r.get("format_attempt", 0) > 0 for r in self.model_records),
            "transport_retries": sum(r["attempt"] > 0 for r in self.model_records),
            "format_retries": sum(r["attempt"] == 0 and r.get("format_attempt", 0) > 0 for r in self.model_records),
            "seconds_by_purpose": {purpose: sum(r["seconds"] for r in self.model_records if r["purpose"] == purpose)
                                   for purpose in {r["purpose"] for r in self.model_records}}}
        generation = [r for r in self.model_records
                      if r.get("purpose") == "decision"
                      and r.get("input", {}).get("metadata", {}).get("allow_new_targets")]
        chars = sorted(r.get("input_text_chars", 0) for r in generation)
        workflow = workflow_coverage(self.graph)
        self.result["task_generation_statistics"] = {
            "requests": len(generation),
            "max_context_chars": chars[-1] if chars else 0,
            "p95_context_chars": chars[max(0, (len(chars) * 95 + 99) // 100 - 1)] if chars else 0,
            "format_repairs": sum(r.get("purpose") == "format_repair" for r in self.model_records),
            "registered_tests": len(self.graph.ledger.items),
            "core_tasks": sum((t.get("test_intent") or {}).get("kind", "business") != "entry"
                              for t in self.graph.targets.values() if t["attempts"]),
            "recent_operations": workflow["recent_operations"],
            "required_next": workflow["required_next"],
            "recoveries_promoted": sum(e.get("status") == "admitted" for e in self.task_recoveries),
            "external_boundaries": sum("boundary_result" in t for t in self.graph.targets.values())}
        def percentile(fraction):
            import math
            return durations[max(0, math.ceil(len(durations) * fraction) - 1)] if durations else None
        self.result["step_latency"] = {"count": len(durations), "p50_seconds": percentile(0.5),
            "p95_seconds": percentile(0.95), "mean_seconds": sum(durations) / len(durations) if durations else None}
        if self.semantic_tasks:
            self.result["task_review_statistics"] = {
                "batches": len(self.task_reviews),
                "reviewed_batches": sum(e["status"] == "reviewed" for e in self.task_reviews),
                "review_errors": sum(e["status"] == "error" for e in self.task_reviews),
                "backend": dict(self.task_index.diagnostic),
                "global_semantic_uniqueness_guaranteed": False}
            self.result["artifacts"].update(task_reviews=str(self.run_dir / "task_reviews.json"),
                                           task_review_log=str(self.run_dir / "task_review.log"))
        atomic_json(self.run_dir / "last_inference.json", last_inference)
        atomic_json(self.run_dir / "result.json", self.result)
        atomic_json(self.output / f"{self.app}_v1_result.json", self.result)
        self.finalized = True
        return self.result


def copy_reviews(plans):
    """Freeze the audit before admissions attach derived canonical definitions."""
    return json.loads(json.dumps(plans, ensure_ascii=False))
