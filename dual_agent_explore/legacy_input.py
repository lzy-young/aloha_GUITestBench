"""Offline reader for old numeric requests. Never used to build model inputs."""
import copy


def decode_observation(context, reference):
    if reference is None:
        return None
    table = dict(context["observations"])
    if context.get("observation"):
        table[context["observation"]["ref"]] = context["observation"]
    observation = table[reference["ref"]]
    ui = observation["ui"]
    if "rows" in ui:
        rows = copy.deepcopy(ui["rows"])
    else:
        base = table[ui["base"]]["ui"]
        if "rows" not in base:
            raise ValueError("Legacy delta must reference a complete base")
        values = {row[0]: copy.deepcopy(row) for row in base["rows"]}
        for key in ui["remove"]:
            del values[key]
        for row in ui["add"]:
            values[row[0]] = copy.deepcopy(row)
        for key, changes in ui["set"]:
            for column, value in changes:
                values[key][column] = copy.deepcopy(value)
        rows = [values[key] for key in ui["order"]]
    elements = []
    for row in rows:
        element = {}
        for key, value in zip(context["ui_schema"]["columns"], row):
            if value == {"$missing": True}:
                continue
            if value == {"$resource_id": True}:
                value = element["resource_id"]
            elif key in context["ui_schema"]["dictionaries"] and type(value) is int:
                value = context["ui_schema"]["dictionaries"][key][value]
            element[key] = value
        elements.append(element)
    return {**{k: copy.deepcopy(v) for k, v in observation.items() if k not in ("ref", "ui")},
            "elements": elements}
