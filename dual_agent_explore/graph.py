import heapq
from collections import Counter, deque
from .task_memory import TaskLedger
from .exploration_policy import task_priority
from .utils import atomic_json


class ExplorationGraph:
    def __init__(self):
        self.pages, self.edges, self.targets, self.current = {}, [], {}, {}
        self.adjacency = {}
        self.completed_scenarios = 0
        self.ledger = TaskLedger(self.targets, self.pages)
        self.last_admissions = []

    def observe(self, observation):
        fresh = observation.page_id not in self.pages
        page = self.pages.setdefault(observation.page_id, {
            "id": observation.page_id, "app": observation.app, "activity": observation.activity,
            "fingerprint": observation.structural_fingerprint or observation.page_id,
            "description": "", "entries": {}, "visits": 0,
            "screenshots": []})
        page["visits"] += 1
        page["screenshots"].append(observation.image)
        for e in observation.elements:
            if e.get("is_enabled") is not False and (e.get("is_clickable") or e.get("is_editable") or e.get("is_scrollable")):
                page["entries"].setdefault(e["locator_key"], {"locator": dict(e), "target_ids": []})
        self.current["page"] = observation.page_id
        return fresh

    def add_targets(self, values, observation, reviews=None):
        added = []
        self.last_admissions = []
        for index, value in enumerate(values[:3]):
            entry = value.get("entry")
            entry_key = None
            if entry is not None:
                if type(entry) is not int or not 0 <= entry < len(observation.elements):
                    raise ValueError("Target entry is not in current observation")
                element = observation.elements[entry]
                entry_key = element["locator_key"]
            canonical = None
            review = (reviews or {}).get(index)
            if review and review.get("exact_rejection"):
                target, reason, test_id, matched = (None, review["exact_rejection"],
                    self.ledger.key(value["task_identity"]), review.get("matched_execution_id"))
            elif review and review.get("relation") == "covered_subset":
                matched_target = self.targets.get(review.get("matched_task_id"))
                if matched_target is None:
                    raise ValueError("covered_subset matched task is unavailable")
                target, reason = None, "already_verified_subset"
                test_id, matched = matched_target["test_id"], matched_target["id"]
            else:
                if review:
                    from .task_review import apply_review
                    value, canonical = apply_review(value, review, self.targets, self.last_admissions)
                target, reason, test_id, matched = self.ledger.admit(value, canonical)
            event = {"stage": "admission", "candidate_index": index,
                     "task_identity": value["task_identity"], "test_id": test_id,
                     "accepted": target is not None, "reason": reason,
                     "retry_of": value.get("retry_of"), "retry_reason": value.get("retry_reason"),
                     "matched_execution_id": matched, "target_id": target["id"] if target else None}
            if review:
                event["review"] = review
                event["proposed_task_identity"] = value.get("proposed_task_identity", value["task_identity"])
                event["canonical_definitions"] = value.get("canonical_definitions", {
                    k: value[k] for k in ("preconditions", "verification_points")})
            self.last_admissions.append(event)
            self.ledger.event(**event)
            if target is None:
                # Associate equivalent, already registered work with this entry,
                # without claiming it was executed or verified on this page.
                if matched in self.targets and reason in ("already_verified", "already_pending", "already_running",
                                                          "retry_basis_required", "attempt_limit"):
                    self.ledger.touch(self.targets[matched], observation.page_id)
                    if entry_key in self.pages[observation.page_id]["entries"]:
                        ids = self.pages[observation.page_id]["entries"][entry_key]["target_ids"]
                        if matched not in ids:
                            ids.append(matched)
                continue
            tid = target["id"]
            for key in ("recovery_of", "recovery_plan", "started_order", "coverage_focus"):
                target.pop(key, None)  # Scheduling metadata is program-owned.
            target.update(page=observation.page_id, entry_key=entry_key,
                          status="pending", verdict="inconclusive", created_order=len(self.targets),
                          attempts=0, steps=[], summary_status="pending")
            self.targets[tid] = target
            self.ledger.touch(target, observation.page_id)
            if entry_key in self.pages[observation.page_id]["entries"]:
                self.pages[observation.page_id]["entries"][entry_key]["target_ids"].append(tid)
            added.append(tid)
        return added

    def transfer(self, before, after, action, step, success, locator=None):
        edge = {"source": before.page_id, "target": after.page_id, "action": action,
                "locator": locator, "evidence_step": step, "success": success}
        self.edges.append(edge)
        if success and before.page_id != after.page_id:
            self.adjacency.setdefault(before.page_id, []).append(len(self.edges) - 1)

    def distances(self, source):
        distances, queue = {source: 0}, [(0, source)]
        while queue:
            distance, page = heapq.heappop(queue)
            if distance != distances[page]:
                continue
            for index in self.adjacency.get(page, []):
                edge = self.edges[index]
                if not edge["success"]:
                    continue
                target = edge["target"]
                if distance + 1 < distances.get(target, float("inf")):
                    distances[target] = distance + 1
                    heapq.heappush(queue, (distance + 1, target))
        return distances

    def select(self, page, prefer_uncovered=False):
        for target in self.targets.values():
            if target["status"] == "pending":
                reason, matched = self.ledger.start_allowed(target)
                if reason:
                    target.update(status="skipped", end_reason=reason)
                    self.ledger.touch(target)
                    self.ledger.event(stage="pre_execution", target_id=target["id"], test_id=target["test_id"],
                                      accepted=False, reason=reason, matched_execution_id=matched)
        pending = [t for t in self.targets.values() if t["status"] == "pending"]
        if not pending:
            return None
        distance = self.distances(page)
        if prefer_uncovered:
            return min(pending, key=lambda target: task_priority(self, target, page, distance))
        feasible = [t for t in pending if t["page"] in distance]
        if self.completed_scenarios and self.completed_scenarios % 3 == 0 and feasible:
            return min(feasible, key=lambda t: t["created_order"])
        return min(pending, key=lambda t: (distance.get(t["page"], float("inf")), t["created_order"]))

    def uncovered(self):
        return [{"page": pid, "entry": key, "locator": entry["locator"]}
                for pid, page in self.pages.items() for key, entry in page["entries"].items()
                if not entry["target_ids"]]

    def generation_frontier(self, page, limit=30, offset=0):
        """Budgeted breadth hints; the model chooses the business goal."""
        distance = self.distances(page)
        pages = sorted(self.pages, key=lambda pid: (pid != page, distance.get(pid, float("inf")),
                                                   self.pages[pid].get("visits", 0), pid))
        remote = [pid for pid in pages if pid != page]
        if remote:
            pivot = offset % len(remote)
            remote = remote[pivot:] + remote[:pivot]
        pages = ([page] if page in self.pages else []) + remote
        def pattern(activity, locator):
            return (activity, *(locator.get(k) or "" for k in
                    ("class_name", "resource_id", "content_description", "text")))
        used = {pattern(self.pages[e["source"]]["activity"], e["locator"])
                for e in self.edges if e["success"] and e.get("locator")}
        seen, queues = set(), []
        for pid in pages:
            entries = []
            for key, entry in self.pages[pid]["entries"].items():
                mark = pattern(self.pages[pid]["activity"], entry["locator"])
                if entry["target_ids"] or mark in used or mark in seen:
                    continue
                seen.add(mark)
                entries.append({"page": pid, "entry": key, "activity": self.pages[pid]["activity"],
                                "description": (self.pages[pid].get("description") or "")[:240], "locator": entry["locator"]})
            if entries:
                pivot = offset % len(entries)
                queues.append(deque(entries[pivot:] + entries[:pivot]))
        result = []
        while queues and len(result) < limit:
            remaining = []
            for queue in queues:
                if len(result) >= limit:
                    break
                result.append(queue.popleft())
                if queue:
                    remaining.append(queue)
            queues = remaining
        return result

    def public(self):
        return {"version": 4, "pages": self.pages, "edges": self.edges, "targets": self.targets,
                "current": self.current, "adjacency": self.adjacency,
                "task_ledger": self.ledger.public(),
                "completed_scenarios": self.completed_scenarios}

    def save(self, path):
        atomic_json(path, self.public())
