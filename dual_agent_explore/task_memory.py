"""Run-local coverage facts. No embeddings, model calls, or separate database."""
import copy
import hashlib
import json
import unicodedata


def normalize(value):
    return unicodedata.normalize("NFKC", value).strip().casefold()


def definition(value):
    # Conditions may contain case-sensitive values (passwords, identifiers).
    # Normalize keys, but do not silently change the meaning of their facts.
    return unicodedata.normalize("NFKC", value).strip()


def validate_identity(target):
    identity = target.get("task_identity")
    if not isinstance(identity, dict):
        raise ValueError("Target requires task_identity")
    business = identity.get("business_key")
    if not isinstance(business, str) or not normalize(business):
        raise ValueError("task_identity.business_key must be a nonempty string")
    result = {"business_key": normalize(business)}
    for keys, facts in (("condition_keys", "preconditions"),
                        ("verification_keys", "verification_points")):
        values = identity.get(keys)
        if (not isinstance(values, list) or len(values) != len(target[facts]) or
                not all(isinstance(v, str) and normalize(v) for v in values)):
            raise ValueError(f"task_identity.{keys} must have exactly {len(target[facts])} entries "
                             f"corresponding positionally to {facts}; got "
                             f"{len(values) if isinstance(values, list) else type(values).__name__}")
        result[keys] = [normalize(v) for v in values]
        definitions = {}
        for key, fact in zip(result[keys], target[facts]):
            if key in definitions and definition(definitions[key]) != definition(fact):
                raise ValueError(f"Conflicting definitions for {keys}: {key}")
            definitions[key] = fact
    retry = target.get("retry_of")
    reason = target.get("retry_reason")
    if retry is not None and (not isinstance(retry, str) or not retry.strip()):
        raise ValueError("retry_of must be an execution ID or null")
    if reason is not None and not isinstance(reason, str):
        raise ValueError("retry_reason must be a string or null")
    if retry is not None and (not reason or not reason.strip()):
        raise ValueError("Retry requires a new basis in retry_reason")
    return result


class TaskLedger:
    def __init__(self, targets, pages):
        self.targets, self.pages = targets, pages
        self.items, self.definitions, self.events = {}, {}, []
        self.revision = 0

    @staticmethod
    def key(identity):
        canonical = {"business_key": identity["business_key"],
                     "condition_keys": sorted(set(identity["condition_keys"])),
                     "verification_keys": sorted(set(identity["verification_keys"]))}
        return hashlib.sha256(json.dumps(canonical, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]

    def records(self, item):
        return [self.targets[tid] for tid in item["execution_ids"]]

    def event(self, **value):
        self.events.append(value)

    def touch(self, target, page=None):
        item = self.items[target["test_id"]]
        self.revision += 1
        item["updated_order"] = self.revision
        if page is not None and page not in item["pages"]:
            item["pages"].append(page)

    def rejection(self, item, value, excluding=None):
        records = [t for t in self.records(item) if t["id"] != excluding]
        verified = next((t for t in records if t["status"] == "completed" and
                         t["verdict"] in ("pass", "bug")), None)
        if verified:
            return "already_verified", verified["id"]
        active = next((t for t in records if t["status"] == "running"), None)
        if active:
            return "already_running", active["id"]
        pending = next((t for t in records if t["status"] == "pending" and
                        (excluding is None or t["created_order"] < value["created_order"])), None)
        if pending:
            return "already_pending", pending["id"]
        attempted = [t for t in records if t["attempts"] > 0]
        if sum(t["attempts"] for t in attempted) >= 2:
            return "attempt_limit", attempted[-1]["id"]
        latest = attempted[-1] if attempted else None
        if latest:
            if (latest["status"] not in ("blocked", "incomplete") or
                    value.get("retry_of") != latest["id"] or
                    not (value.get("retry_reason") or "").strip()):
                return "retry_basis_required", latest["id"]
        elif value.get("retry_of") is not None:
            return "invalid_retry_reference", value["retry_of"]
        return None, None

    def probe(self, value, canonical=None):
        """Read-only exact admission check, also used before any semantic request."""
        identity = validate_identity(value if canonical is None else {
            **value, "preconditions": canonical["preconditions"],
            "verification_points": canonical["verification_points"]})
        test_id = self.key(identity)
        business = identity["business_key"]
        existing = self.definitions.get(business, {"conditions": {}, "verifications": {}})
        additions = {"conditions": {}, "verifications": {}}
        for category, keys, facts in (("conditions", "condition_keys", "preconditions"),
                                      ("verifications", "verification_keys", "verification_points")):
            for key, fact in zip(identity[keys], (canonical or value)[facts]):
                if key in existing[category] and definition(existing[category][key]) != definition(fact):
                    return None, "identity_definition_conflict", test_id, None
                additions[category][key] = fact
        item = self.items.get(test_id)
        if item:
            reason, matched = self.rejection(item, value)
            if reason:
                return None, reason, test_id, matched
        elif value.get("retry_of") is not None:
            return None, "invalid_retry_reference", test_id, value["retry_of"]
        return (identity, additions, existing), None, test_id, None

    def admit(self, value, canonical=None):
        checked, reason, test_id, matched = self.probe(value, canonical)
        if reason:
            return None, reason, test_id, matched
        identity, additions, existing = checked
        business = identity["business_key"]
        item = self.items.get(test_id)
        # Commit definitions only after all checks succeed.
        if business not in self.definitions:
            self.definitions[business] = existing
        for category in additions:
            for key, fact in additions[category].items():
                existing[category].setdefault(key, fact)
        if item is None:
            item = {"id": test_id, "execution_ids": [], "pages": [], "updated_order": 0}
            self.items[test_id] = item
        tid = hashlib.sha256(f"{test_id}:{len(item['execution_ids'])}".encode()).hexdigest()[:16]
        item["execution_ids"].append(tid)
        return {**copy.deepcopy(value), "task_identity": identity, "test_id": test_id, "id": tid}, None, test_id, None

    def start_allowed(self, target):
        item = self.items[target["test_id"]]
        return self.rejection(item, target, excluding=target["id"])

    def recovery_candidates(self, observation, distances, evaluated=()):
        """Select full run-local records, independently of the prompt summary budget."""
        candidates = []
        for item in self.items.values():
            records = self.records(item)
            # Match admission's latest attempted execution. A cancelled, never
            # started queue item must not replace the retry reference for it.
            source = ([t for t in records if t["attempts"] > 0] or records)[-1]
            if source["id"] in evaluated or source["status"] not in ("incomplete", "blocked"):
                continue
            boundary = source.get("boundary_result") or source.get("test_design", {}).get(
                "evidence_contract", {}).get("boundary")
            if boundary == "external" or isinstance(boundary, dict):
                continue
            if any(t["status"] in ("pending", "running") or
                   (t["status"] == "completed" and t["verdict"] in ("pass", "bug")) for t in records):
                continue
            if sum(t["attempts"] for t in records) >= 2:
                continue
            detection = source.get("scenario_detection") or {}
            if not (str(detection.get("suggestion") or "").strip() or str(source.get("end_reason") or "").strip()):
                continue
            candidates.append(source)

        def order(source):
            detection = source.get("scenario_detection") or {}
            actionable = bool(detection.get("suggestion", "").strip())
            page = source["page"]
            return (not actionable, source["status"] == "blocked", page != observation.page_id,
                    distances.get(page, float("inf")), source["created_order"])
        return sorted(candidates, key=order)

    def summary(self, item):
        records = self.records(item)
        live = [t for t in records if t["status"] in ("pending", "running")]
        started = [t for t in records if t["attempts"] > 0]
        target = (live or started or records)[-1]
        summary = {key: copy.deepcopy(target[key]) for key in
                   ("id", "test_id", "goal", "task_identity", "preconditions", "verification_points", "status", "verdict")}
        summary.update(started=target["attempts"] > 0,
                       attempt_count=sum(t["attempts"] for t in records))
        if "canonical_definitions" in target:
            # The executed target keeps its original checks; memory presents registered definitions.
            summary.update(copy.deepcopy(target["canonical_definitions"]))
        for key in ("end_reason", "retry_of", "retry_reason", "recovery_of"):
            if target.get(key):
                summary[key] = target[key]
        for key in ("test_intent", "testing_reflection", "semantic_review", "test_design"):
            if key in target:
                summary[key] = copy.deepcopy(target[key])
        return summary

    def context(self, observation, max_chars, facts_max_chars=8000,
                detail_max_chars=10000, detail_max_records=3):
        activity = observation.activity
        businesses = {self.summary(item)["task_identity"]["business_key"] for item in self.items.values()
                      if observation.page_id in item["pages"]}
        def order(item):
            pages = item["pages"]
            group = (0 if observation.page_id in pages else
                     1 if any(self.pages[p]["activity"] == activity for p in pages) else
                     2 if self.summary(item)["task_identity"]["business_key"] in businesses else 3)
            return group, -item["updated_order"], item["id"]
        items = sorted(self.items.values(), key=order)
        payload = {"facts": [], "records": [], "total_count": len(items),
                   "facts_omitted": 0, "detail_count": 0,
                   "included_count": 0, "omitted_count": len(items)}

        def size():
            return len(json.dumps(payload, ensure_ascii=False))

        # Identity facts stay visible even when verbose task details do not fit.
        facts_budget = min(facts_max_chars, max_chars)
        for item in items:
            summary = self.summary(item)
            identity = summary["task_identity"]
            payload["facts"].append({
                "id": summary["id"], "test_id": summary["test_id"],
                "business_key": identity["business_key"],
                "condition_keys": identity["condition_keys"],
                "verification_keys": identity["verification_keys"],
                "status": summary["status"], "verdict": summary["verdict"],
                "attempts": summary["attempt_count"], "goal": summary["goal"][:160]})
            if size() > facts_budget:
                payload["facts"].pop()
                payload["facts_omitted"] += 1

        detail_budget = min(detail_max_chars, max(0, max_chars - size()))
        for item in items[:detail_max_records]:
            summary = self.summary(item)
            payload["records"].append(summary)
            payload["detail_count"] += 1
            payload["included_count"] += 1
            payload["omitted_count"] -= 1
            if size() > max_chars or len(json.dumps(payload["records"], ensure_ascii=False)) > detail_budget:
                payload["records"].pop()
                payload["detail_count"] -= 1
                payload["included_count"] -= 1
                payload["omitted_count"] += 1
        return payload

    def public(self):
        return {"items": self.items, "definitions": self.definitions, "revision": self.revision}
