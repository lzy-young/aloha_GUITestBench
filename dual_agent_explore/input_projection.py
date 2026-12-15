"""Readable request-local snapshot deduplication. Original evidence is immutable."""
import copy
import json
from collections import Counter


def packed(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


OBS_FIELDS = ("page_id", "activity", "app", "logical_size", "image_size", "frame", "orientation")
TARGET_FIELDS = ("id", "goal", "page", "entry", "strategy", "preconditions", "verification_points", "status", "verdict",
                 "end_reason", "task_identity", "retry_of", "retry_reason", "scenario_detection",
                 "test_intent", "testing_reflection", "semantic_review", "recovery_of", "test_design")
STEP_FIELDS = ("id", "action", "expected", "execution_error", "phase", "detection_status", "detection_error")
LOCATOR_FIELDS = ("id", "element_id", "text", "hint_text", "content_description", "class_name",
                  "resource_id", "bounds", "x", "y")
GENERATION_LOCATOR_FIELDS = ("text", "hint_text", "content_description", "class_name", "resource_id")
GENERATION_ELEMENT_FIELDS = ("id", "text", "hint_text", "content_description", "class_name", "resource_id",
                             "bounds", "is_clickable", "is_editable", "is_scrollable", "is_enabled")
FORMAT_RULES = """Readable snapshots: observation is the complete CURRENT UI with snapshot_id.
Each history/trajectory before/after.snapshot_ref identifies that observation or a complete
entry in snapshots, all within THIS request. null means missing observation, not an empty UI.
Snapshot refs describe UI content, not screenshot equality. No decoding or patches are needed.
Snapshot IDs are request-local UI labels, never experience_sources, task identity keys or
persistent reference_path values. Summaries must describe paths using page/activity/widget names.
Use only CURRENT element IDs for actions; historical IDs are not current locators.
Step IDs are actual executions. Prior Detector feedback is not observation evidence.
Omitted optional context and missing observations do not prove success.
"""


def select(value, keys):
    return {k: copy.deepcopy(value[k]) for k in keys if k in value}


def element_view(element):
    value = {k: copy.deepcopy(v) for k, v in element.items() if k != "locator_key"}
    resource = value.get("resource_id")
    if isinstance(resource, str) and resource and value.get("resource_name") == resource:
        del value["resource_name"]
    return value


def observation_view(observation):
    if observation is None:
        return None
    return {**select(observation, OBS_FIELDS),
            "elements": [element_view(e) for e in observation.get("elements", [])]}


def feedback(value):
    return select(value, ("classification", "verification", "progress", "checks", "bugs",
                          "evidence_steps", "suggestion")) if isinstance(value, dict) else value


def experiences(values):
    result = []
    for document in values:
        item = select(document, ("state_id", "state_summary"))
        item["experiences"] = [select(e, ("strategy_type", "target_widget", "strategy_description",
            "purpose", "preconditions", "verification_points", "reference_path", "oracle", "widget_experience",
            "failure_experience", "evidence_steps")) for e in document.get("experiences", [])]
        result.append(item)
    return result


class SnapshotIndex:
    def __init__(self):
        self.snapshots, self.seen, self.current = {}, {}, None

    def observe(self, observation, current=False):
        if observation is None:
            return None
        value = observation_view(observation)
        identity = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        if identity in self.seen:
            return {"snapshot_ref": self.seen[identity]}
        sid = "snapshot_" + str(len(self.seen) + 1)
        self.seen[identity] = sid
        if current:
            self.current = {"snapshot_id": sid, **value}
        else:
            self.snapshots[sid] = value
        return {"snapshot_ref": sid}

    def step(self, step):
        result = select(step, STEP_FIELDS)
        for name in ("before", "after"):
            result[name] = self.observe(step.get(name))
        if isinstance(step.get("locator"), dict):
            result["locator"] = select(step["locator"], LOCATOR_FIELDS)
        if "detection" in step:
            result["feedback"] = feedback(step["detection"])
        return result


def resolve_snapshot(context, reference):
    """Look up a full readable snapshot for logs/tests, without reconstruction."""
    if reference is None:
        return None
    sid = reference["snapshot_ref"]
    current = context.get("observation")
    if current and current["snapshot_id"] == sid:
        return {k: copy.deepcopy(v) for k, v in current.items() if k != "snapshot_id"}
    return copy.deepcopy(context["snapshots"][sid])


def fit_generation(result, budget, mode, omitted=()):
    """Trim optional planning context; measure the final payload including omission notes."""
    serialize = (lambda v: json.dumps(v, ensure_ascii=False)) if mode == "original" else packed
    counts = Counter(omitted)
    if counts:
        result["omitted_optional"] = dict(counts)

    def size():
        return len(serialize(result))

    def note(name, count=1):
        counts[name] += count
        result["omitted_optional"] = dict(counts)

    for name in ("experience", "navigation_reference"):
        while size() > budget and result.get(name):
            result[name].pop()
            note(name)
    history = result.get("generation_history", result.get("history", []))
    for step in history:
        if size() <= budget:
            break
        value = step.get("feedback", step.get("detection")) or {}
        if value.pop("suggestion", None):
            note("historical_suggestion")
    entries = result.get("uncovered_entries", [])
    current = (result.get("observation") or {}).get("page_id")
    while size() > budget:
        remote = next((i for i in range(len(entries) - 1, -1, -1) if entries[i].get("page") != current), None)
        if remote is None:
            break
        entries.pop(remote)
        note("remote_entry")
    while size() > budget and history:
        history.pop(0)
        note("generation_history")
    while size() > budget and entries:
        entries.pop()
        note("current_entry_hint")
    observation = result.get("observation")
    if size() > budget and observation:
        elements = observation.get("elements", [])
        observation["elements"] = [select(e, GENERATION_ELEMENT_FIELDS) for e in elements
            if any(e.get(k) for k in ("text", "hint_text", "content_description"))
            or e.get("is_clickable") or e.get("is_editable") or e.get("is_scrollable")]
        note("observation_compacted")
    chars = size()
    if chars > budget:
        raise ValueError("generation_context_over_budget")
    return result, {"mode": mode, "text_chars": chars, "budget_chars": budget, "overflow": False,
                    "omitted": dict(counts), "component_chars": {k: len(serialize(v)) for k, v in result.items()}}


def project(context, purpose, settings):
    if purpose == "task_recovery":
        # Recovery is planning-only. Keep the selected task's full definitions and
        # feedback; never silently trim the evidence needed to decide feasibility.
        result = copy.deepcopy(context)
        chars = len(json.dumps(result, ensure_ascii=False)) if settings.mode == "original" else len(packed(result))
        if chars > settings.task_recovery_max_chars:
            raise ValueError("task_recovery context_over_budget")
        return result, {"mode": settings.mode, "text_chars": chars,
                        "budget_chars": settings.task_recovery_max_chars, "omitted": []}
    if purpose == "task_review":
        # Review has its own hard budget; preserve complete conditions and checks.
        result = copy.deepcopy(context)
        return result, {"mode": settings.mode, "text_chars": len(json.dumps(result, ensure_ascii=False)), "omitted": []}
    generation = purpose == "decision" and bool(context.get("allow_new_targets"))
    if settings.mode == "original":
        result = copy.deepcopy(context)
        if generation:
            result["history"] = [{**select(s, ("id", "action", "expected", "execution_error", "phase")),
                                  "detection": feedback(s.get("detection"))} for s in context.get("history", [])[-2:]]
            result["experience"] = experiences(context.get("experience", [])[:3])
            result["uncovered_entries"] = [{**select(e, ("page", "activity", "description")),
                "locator": select(e["locator"], GENERATION_LOCATOR_FIELDS)} for e in context.get("uncovered_entries", [])]
            return fit_generation(result, settings.generation_max_chars, "original")
        return result, {"mode": "original", "text_chars": len(json.dumps(result, ensure_ascii=False)), "omitted": []}
    index = SnapshotIndex()
    result = select(context, ("decision_id", "stage", "navigating", "allow_new_targets", "task_constraint",
                              "task_memory", "task_feedback", "coverage_guidance", "execution_error", "evidence_request", "supplemental_evidence", "evidence_image_map"))
    for name in ("target", "current_target"):
        if name in context:
            result[name] = select(context[name], TARGET_FIELDS) if context[name] else None
    if context.get("observation"):
        index.observe(context["observation"], current=True)
        result["observation"] = index.current
    if generation:
        result["generation_history"] = [
            {**select(step, ("id", "action", "expected", "execution_error", "phase")),
             "feedback": feedback(step.get("detection"))}
            for step in context.get("history", [])[-2:]]
    else:
        for name in ("history", "trajectory"):
            if name in context:
                result[name] = [index.step(step) for step in context[name]]
    if "experience" in context:
        result["experience"] = experiences(context["experience"][:3] if generation else context["experience"])
    if context.get("allow_new_targets") and "uncovered_entries" in context:
        result["uncovered_entries"] = [
            {**select(item, ("page", "activity", "description")),
             "element": select(item["locator"], GENERATION_LOCATOR_FIELDS)}
            for item in context["uncovered_entries"]]
    if (context.get("navigating")) and "navigation_reference" in context:
        result["navigation_reference"] = [
            {**select(item, ("source", "target", "action", "evidence_step")),
             "locator": select(item.get("locator") or {}, GENERATION_LOCATOR_FIELDS)}
            for item in context["navigation_reference"]]
    result["snapshots"] = index.snapshots
    budget = settings.generation_max_chars if generation else getattr(settings, purpose + "_max_chars")
    omitted = []
    for name in ("experience", "navigation_reference"):
        while len(packed(result)) > budget and result.get(name):
            result[name].pop()
            omitted.append(name)
    if len(packed(result)) > budget:
        for name in ("history", "trajectory"):
            for step in result.get(name, []):
                value = step.get("feedback") or {}
                if value.pop("suggestion", None):
                    omitted.append("historical_suggestion")
                if len(packed(result)) <= budget:
                    break
    if generation:
        result, metrics = fit_generation(result, budget, "readable", omitted)
        metrics["snapshot_count"] = len(index.seen)
        return result, metrics
    counts = dict(Counter(omitted))
    if counts:
        result["omitted_optional"] = counts
    chars = len(packed(result))
    return result, {"mode": "readable", "text_chars": chars, "budget_chars": budget,
        "overflow": chars > budget, "omitted": counts, "snapshot_count": len(index.seen),
        "component_chars": {k: len(packed(v)) for k, v in result.items()}}


def prepare(context, purpose, settings):
    result, metrics = project(context, purpose, settings)
    text = json.dumps(result, ensure_ascii=False) if settings.mode == "original" else packed(result)
    return text, metrics
