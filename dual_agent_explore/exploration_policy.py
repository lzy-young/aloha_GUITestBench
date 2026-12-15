"""Breadth-first discovery guidance derived from execution facts, not model claims."""
from collections import Counter
from .task_review import OPERATION_GROUPS


def task_priority(graph, target, page, distances):
    """Program-owned core/breadth ordering; model labels are never trusted as gates."""
    business = target["task_identity"]["business_key"]
    attempts = Counter()
    for item in graph.targets.values():
        attempts[item["task_identity"]["business_key"]] += item["attempts"]
    recent_targets = sorted(
        (item for item in graph.targets.values() if item["attempts"]),
        key=lambda item: item.get("started_order", item["created_order"]), reverse=True)[:2]
    recent = [item["task_identity"]["business_key"] for item in recent_targets]
    repeated = (len(recent) == 2 and recent[0] == recent[1] == business
                and all(item["status"] == "completed" for item in recent_targets))
    intent = target.get("test_intent") or {}
    kind = intent.get("kind", "business")
    method = (target.get("test_design") or {}).get("method", "exploratory")
    kind_rank = 1 if kind == "entry" else 0
    method_rank = {"use_case": 0, "state_transition": 0, "decision_table": 0, "boundary_value": 0,
                   "equivalence_partitioning": 1, "error_guessing": 1}.get(method, 2)
    return (kind_rank, int(repeated), method_rank, attempts[business], recent.count(business),
            distances.get(target["page"], float("inf")), target["created_order"])


def business_coverage(graph):
    groups = {}
    for target in graph.targets.values():
        key = target["task_identity"]["business_key"]
        group = groups.setdefault(key, {"tests": set(), "attempted": set(), "verified": set(), "attempts": 0})
        group["tests"].add(target["test_id"])
        if target["attempts"]:
            group["attempted"].add(target["test_id"])
            group["attempts"] += target["attempts"]
        if target["status"] == "completed" and target["verdict"] in ("pass", "bug"):
            group["verified"].add(target["test_id"])
    return [{"business_key": key, "registered_tests": len(value["tests"]),
             "attempted_tests": len(value["attempted"]), "verified_tests": len(value["verified"]),
             "attempts": value["attempts"]} for key, value in sorted(groups.items())]


def workflow_coverage(graph):
    entities = {}
    rank = {"unobserved": 0, "attempted": 1, "registered": 2, "verified": 3}
    for target in sorted(graph.targets.values(), key=lambda item: item["created_order"]):
        intent = target.get("test_intent") or {}
        entity, operation = intent.get("entity"), intent.get("operation")
        if not entity or operation not in OPERATION_GROUPS:
            continue
        item = entities.setdefault(entity, {"operations": {}, "created_order": target["created_order"]})
        if target["status"] == "completed" and target["verdict"] in ("pass", "bug"):
            state = "verified"
        elif target["status"] in ("pending", "running"):
            state = "registered"
        elif target["attempts"]:
            state = "attempted"
        else:
            state = "unobserved"
        current = item["operations"].get(operation, {"status": "unobserved", "target_ids": []})
        if rank[state] >= rank[current["status"]]:
            current["status"] = state
        if target["id"] not in current["target_ids"]:
            current["target_ids"].append(target["id"])
        item["operations"][operation] = current

    latest = {}
    for target in graph.targets.values():
        if target["attempts"] and (target.get("test_intent") or {}).get("operation"):
            previous = latest.get(target["test_id"])
            if previous is None or target["created_order"] > previous["created_order"]:
                latest[target["test_id"]] = target
    recent_targets = sorted(latest.values(),
                            key=lambda item: item.get("started_order", item["created_order"]),
                            reverse=True)
    recent = [target["test_intent"]["operation"] for target in recent_targets[:6]]

    # Retain report fields without prescribing the next operation.
    return {"entities": entities, "recent_operations": recent,
            "required_next": None, "recommended_operation": None}


def coverage_statistics(graph):
    businesses = business_coverage(graph)
    started = [t for t in graph.targets.values() if t["attempts"]]
    return {"observed_page_states": len(graph.pages),
            "observed_activities": len({p["activity"] for p in graph.pages.values()}),
            "registered_businesses": len(businesses),
            "attempted_businesses": sum(b["attempted_tests"] > 0 for b in businesses),
            "verified_businesses": sum(b["verified_tests"] > 0 for b in businesses),
            "recovery_tasks": sum(bool(t.get("recovery_of")) for t in started),
            "test_methods": dict(Counter(t["test_design"]["method"] for t in started if t.get("test_design"))),
            "business_coverage": businesses,
            "workflow_coverage": workflow_coverage(graph),
            "coverage_note": "Observed states and registered businesses only; total app coverage is unknown."}


def generation_guidance(graph):
    businesses = business_coverage(graph)
    # Show the most concentrated areas first, even when their full task records
    # are absent from the independent task-memory slice.
    ordered = sorted(businesses, key=lambda b: (-b["attempts"], b["business_key"]))
    recent = sorted((t for t in graph.targets.values() if t["attempts"]),
                    key=lambda t: t.get("started_order", t["created_order"]), reverse=True)[:6]
    return {"policy": "breadth_first",
            "observed_page_states": len(graph.pages),
            "observed_activities": len({p["activity"] for p in graph.pages.values()}),
            "registered_businesses": len(businesses), "business_coverage": ordered[:16],
            "businesses_omitted": max(0, len(businesses) - 16),
            "recent_businesses": [t["task_identity"]["business_key"] for t in recent],
            "priority_order": ["core business", "switch after two completed tasks of one business",
                               "test method", "least attempted business",
                               "avoid repeated business", "nearest entry"],
            "primary_methods": ["use_case", "exploratory"],
            "additional_methods": ["equivalence_partitioning", "boundary_value", "state_transition", "decision_table"],
            "coverage_note": "Page states are not distinct logical screens. Entry discovery, task registration, "
                             "and successful navigation do not prove business verification. "
                             "Omitted or undiscovered areas are unknown, not covered."}
