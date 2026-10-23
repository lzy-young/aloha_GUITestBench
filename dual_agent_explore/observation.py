"""The sole Android execution adapter; accepts an already connected manager."""
import hashlib
import json
import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace


ALLOWED_ACTIONS = {"click", "long_press", "input_text", "keyboard_enter", "navigate_back", "scroll", "wait"}


@dataclass
class Snapshot:
    id: str
    page_id: str
    context_id: str
    image: str
    elements: list[dict]
    logical_size: tuple
    image_size: tuple
    frame: tuple
    orientation: int
    app: str
    activity: str
    captured: float
    raw_elements: list = field(default_factory=list, repr=False)
    capture_seconds: float = 0
    structural_fingerprint: str | None = None

    @classmethod
    def from_image(cls, app, activity, image_path, elements, params, source_id, captured, capture_seconds=None):
        """Both entrances use one fingerprint, element numbering and state identity."""
        from PIL import Image
        from GUIAgent.state_fingerprint import state_fingerprint
        public = [element_dict(e, i) for i, e in enumerate(elements)]
        fingerprint = state_fingerprint(elements)
        page_id = hashlib.sha256(f"{app}:{activity}:{fingerprint}".encode()).hexdigest()[:20]
        with Image.open(image_path) as image:
            size = image.size
            context = json.dumps([public, activity, list(params.logical_screen_size),
                list(params.physical_frame_boundary), params.orientation, size], sort_keys=True)
            if not public:
                context += hashlib.sha256(image.tobytes()).hexdigest()
        packages = sorted({e["package_name"] for e in public if e["package_name"]})
        return cls(str(source_id), page_id, hashlib.sha256(context.encode()).hexdigest(), str(image_path), public,
            tuple(params.logical_screen_size), size, tuple(params.physical_frame_boundary), params.orientation,
            app, activity or ",".join(packages), captured, elements,
            time.monotonic() - captured if capture_seconds is None else capture_seconds, fingerprint)

    def public(self):
        return {k: v for k, v in vars(self).items() if k != "raw_elements"}


def element_dict(element, index):
    box = getattr(element, "bbox_pixels", None)
    bounds = [box.x_min, box.y_min, box.x_max, box.y_max] if box else None
    attrs = ("text", "hint_text", "content_description", "class_name", "resource_id", "resource_name", "package_name",
             "is_clickable", "is_editable", "is_enabled", "is_checked", "is_selected", "is_scrollable")
    value = {k: getattr(element, k, None) for k in attrs}
    value.update(id=index, bounds=bounds)
    locator = [value.get(k) for k in ("resource_id", "resource_name", "class_name", "content_description")]
    if not value["is_editable"]:
        locator.append(value["text"])
    value["locator_key"] = hashlib.sha256(json.dumps(locator, ensure_ascii=False).encode()).hexdigest()[:16]
    return value


class AndroidAdapter:
    def __init__(self, manager, app, run_dir):
        self.manager, self.app = manager, app
        self.screens = Path(run_dir).resolve() / "screenshots"
        self.screens.mkdir(parents=True, exist_ok=True)
        self.counter = 0

    def capture(self):
        started = time.monotonic()
        from PIL import Image
        state = self.manager.get_state(wait_to_stabilize=True)
        if getattr(state, "ui_error", None):
            raise RuntimeError(f"UI state read failed: {state.ui_error}")
        pixels = state.pixels
        image = pixels.convert("RGB") if isinstance(pixels, Image.Image) else Image.fromarray(pixels).convert("RGB")
        params = self.manager.get_params()
        elements = [e for e in state.ui_elements if getattr(e, "is_visible", None) is not False]
        activity = getattr(state, "activity", "") or ""
        if not activity:
            # Reuse the environment's controller; never create another ADB connection.
            controller = self.manager._get_controller() if hasattr(self.manager, "_get_controller") else None
            if controller and hasattr(controller, "_adb"):
                import re
                focus = controller._adb(["shell", "dumpsys", "activity", "activities"], timeout=10)
                match = re.search(r"(?:mResumedActivity|topResumedActivity|mFocusedActivity).*? ([\w.]+/[\w.$]+)", focus)
                activity = match.group(1) if match else ""
        self.counter += 1
        shot = self.screens / f"{self.counter:06d}.png"
        image.save(shot)
        return Snapshot.from_image(self.app, activity, shot, elements, params, self.counter, started)

    def in_app(self, snapshot):
        from GUITestBench.constant import APP2PACKAGE
        package = APP2PACKAGE.get(self.app)
        if not package or not snapshot.activity:
            return True  # Unknown is recorded in the observation, never described as verified.
        if "/" in snapshot.activity:
            return snapshot.activity.split("/", 1)[0] == package
        packages = snapshot.activity.split(",")
        return package in packages or all(p in ("com.android.systemui", "com.google.android.inputmethod.latin") for p in packages)

    def prepare(self, force_reinstall=False):
        db_path = Path(__file__).resolve().parents[1] / "GUITestBench/database/data.json"
        data = json.loads(db_path.read_text(encoding="utf-8")).get(self.app) if db_path.exists() else None
        if not self.manager.prepare_environment(self.app, db_data=data, force_reinstall=force_reinstall):
            raise RuntimeError("Application preparation failed")
        self.manager.open_app(self.app)

    def reopen(self):
        """Close all application windows and restart the tested APK, retaining data.

        Plain am start can deliver an intent to the existing activity underneath
        a chooser and leave the chooser in front. Stop that task before launching.
        """
        from android_world.env import adb_utils
        from GUITestBench.constant import APP2PACKAGE
        from .application_tasks import close_application_windows
        package = APP2PACKAGE.get(self.app)
        if not package:
            raise RuntimeError("Unknown target APK package: " + self.app)
        controller = self.manager._get_controller()
        cleanup = close_application_windows(controller)
        adb_utils.check_ok(adb_utils.issue_generic_request(
            ["shell", "am", "force-stop", package], controller),
            "Failed to stop target APK before reopening")
        if self.manager.open_app(self.app, clear_task=True) is False:
            raise RuntimeError("Target application could not be reopened")
        return cleanup

    def execute(self, action, snapshot):
        from android_world.env.json_action import JSONAction
        observation = SimpleNamespace(text_desc=[SimpleNamespace(ui_element=e) for e in snapshot.raw_elements])
        self.manager.execute_adb_action(JSONAction(**action), observation)

    def close(self):
        self.manager.close()


def validate_action_shape(value):
    """Validate action fields without touching the device or a snapshot.

    Decision parsing calls this before action preparation so a malformed action
    can receive the normal bounded format retry instead of terminating a run.
    Geometry and snapshot grounding remain in convert_action.
    """
    if not isinstance(value, dict) or value.get("action_type") not in ALLOWED_ACTIONS:
        raise ValueError("Unsupported or malformed action")
    kind = value["action_type"]
    location_fields = {"element_id", "x", "y", "coordinate_space"}
    fields = {"action_type"} | (location_fields if kind in ("click", "long_press", "input_text", "scroll") else set())
    if kind == "input_text":
        fields |= {"text", "clear_text"}
    if kind == "scroll":
        fields.add("direction")
    unexpected = set(value) - fields
    if unexpected:
        raise ValueError("Unexpected fields for this action type: " + ", ".join(sorted(unexpected)))
    if "coordinate_space" in value and not ("x" in value and "y" in value):
        raise ValueError("coordinate_space requires coordinates")
    if ("x" in value) != ("y" in value):
        raise ValueError("Coordinates require both x and y")
    if "element_id" in value and ("x" in value or "y" in value):
        raise ValueError("Specify element_id OR coordinates")
    if kind in ("click", "long_press") and not ("element_id" in value or
                                                ("x" in value and "y" in value)):
        raise ValueError("Click requires a current element or coordinates")
    if kind == "input_text" and (not isinstance(value.get("text"), str) or not value["text"]):
        raise ValueError("Empty input is not executable; use nonempty input with clear_text")
    if "clear_text" in value and type(value["clear_text"]) is not bool:
        raise ValueError("clear_text must be boolean")
    if kind == "scroll" and value.get("direction") not in ("up", "down", "left", "right"):
        raise ValueError("Invalid scroll direction")
    return value


def convert_action(value, snapshot):
    validate_action_shape(value)
    action = {k: v for k, v in value.items() if k not in ("element_id", "coordinate_space")}
    kind = action["action_type"]
    width, height = snapshot.logical_size
    if "element_id" in value:
        index = value["element_id"]
        if type(index) is not int or index < 0 or index >= len(snapshot.elements):
            raise ValueError("Element ID is not from this observation")
        element = snapshot.elements[index]
        if element["is_enabled"] is False or not element["bounds"]:
            raise ValueError("Element is disabled or has no bounds")
        x1, y1, x2, y2 = element["bounds"]
        action.update(x=(x1 + x2) / 2, y=(y1 + y2) / 2)
    elif "x" in value or "y" in value:
        x, y = value.get("x"), value.get("y")
        if not all(type(v) in (int, float) and math.isfinite(v) for v in (x, y)):
            raise ValueError("Coordinates must be finite numbers")
        space = value.get("coordinate_space", "screenshot")
        if space == "screenshot":
            iw, ih = snapshot.image_size
            if not (0 <= x < iw and 0 <= y < ih):
                raise ValueError("Screenshot coordinates out of bounds")
            # Current SimpleAdbEnv uses orientation 0 and a full-screen frame.
            # Rotated/cropped screenshot grounding must be calibrated before use.
            if snapshot.orientation != 0 or snapshot.frame != (0, 0, width, height):
                raise ValueError("Rotated/cropped screenshot coordinates require element_id")
            x, y = x * width / iw, y * height / ih
        elif space != "logical":
            raise ValueError("Unknown coordinate space")
        action.update(x=x, y=y)
    if "x" in action:
        if not (0 <= action["x"] < width and 0 <= action["y"] < height):
            raise ValueError("Logical coordinates out of bounds")
        action.update(x=int(action["x"]), y=int(action["y"]))
    return action
