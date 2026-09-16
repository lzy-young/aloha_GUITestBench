"""BugDetector — checks tap target validity, then analyzes real bugs via LLM.

Receives the same context as Reflector (UI tree text, ROIDiff signal)
to make accurate bug classification decisions.
"""

import json
from typing import Dict

from GUIAgent.Aloha_Act.ui_aloha.act.gui_agent.llm.run_llm import run_llm
from GUIAgent.Aloha_Act.ui_aloha.act.gui_agent.llm.llm_utils import extract_data
from GUIAgent.Aloha_Act.ui_aloha.act.utils.logger_utils import LoggerUtils


class BugDetector:
    """Checks if a tap landed on a valid UI element, and if so, analyzes the bug."""

    def __init__(
        self,
        model: str,
        max_tokens: int = 1024,
        api_keys: dict | None = None,
        timeout: int | None = None,
    ):
        self.model = model
        self.max_tokens = max_tokens
        self.api_keys = api_keys or {}
        self.timeout = timeout
        self.logger = LoggerUtils(component_name="bug_detector")

    @staticmethod
    def check_hit(position: list, ui_elements: list) -> tuple:
        """Return (hit: bool, element_name: str).

        hit=True if tap landed on a valid, interactive UI element.
        hit=False if tap missed (empty space) OR hit a non-clickable element
        (e.g., decorative TextView that shouldn't respond — not a bug).
        element_name is the text/description of the element hit.
        """
        if not position or len(position) < 2:
            return True, ""
        if not ui_elements:
            return True, ""
        x, y = position[0], position[1]
        for el in ui_elements:
            inner = getattr(el, 'ui_element', el)
            ex1 = getattr(inner, 'x1', 0) or (hasattr(inner, 'bbox_pixels') and inner.bbox_pixels.x_min) or 0
            ey1 = getattr(inner, 'y1', 0) or (hasattr(inner, 'bbox_pixels') and inner.bbox_pixels.y_min) or 0
            ex2 = getattr(inner, 'x2', 0) or (hasattr(inner, 'bbox_pixels') and inner.bbox_pixels.x_max) or 0
            ey2 = getattr(inner, 'y2', 0) or (hasattr(inner, 'bbox_pixels') and inner.bbox_pixels.y_max) or 0
            if ex1 <= x <= ex2 and ey1 <= y <= ey2:
                name = (inner.text or inner.content_description or getattr(inner, 'class_name', '') or "")
                # 点到不可交互元素 (clickable=false) → 不是 bug, 元素本就不该响应
                is_clickable = getattr(inner, 'is_clickable', None)
                if is_clickable is None:
                    is_clickable = getattr(inner, 'clickable', True)
                if not is_clickable:
                    return False, f"non-clickable: {name}"
                return True, name
        return False, "empty space"

    def analyze(
        self,
        before_screenshot: str,
        after_screenshot: str,
        prev_action: str,
        expectation: str,
        task: str = "",
        ui_elements: list | None = None,
        tap_position: list | None = None,
        after_ui_text: str = "",
        before_ui_text: str = "",
        roidiff_progress: str = "uncertain",
        roidiff_score: float = 0.0,
    ) -> Dict[str, str]:
        """Analyze if the AFTER screen shows a GUI defect.

        First checks if the tap hit a valid UI element.
        If miss → returns operation_error.
        If hit → calls LLM to determine is_bug (true/false) + bug_type.

        Args:
            after_ui_text: UI element text from accessibility tree (AFTER screenshot).
            before_ui_text: UI element text from accessibility tree (BEFORE screenshot).
            roidiff_progress: ROIDiff change detection result ("progress"/"no_change"/"uncertain").
            roidiff_score: ROIDiff pixel diff score (0.0-1.0).

        Returns:
            {"is_bug": bool, "bug_type": str, "bug_description": str, "confidence": float}
            bug_type: "" | "ONR" | "UTR" | "NLE"
        """
        # Step 1: check_hit — deterministic (empty space / non-clickable = fast path)
        if tap_position and ui_elements is not None:
            hit_ok, hit_name = self.check_hit(tap_position, ui_elements)
            if not hit_ok:
                return {"is_bug": False,
                        "bug_type": "",
                        "bug_description": f"Tap did not hit an interactive element: {hit_name}",
                        "bug_summary": f"Not a bug: {hit_name}",
                        "confidence": 1.0}
            if hit_name:
                prev_action = f"{prev_action} | Reached element: '{hit_name}'"

        # Step 2: LLM analysis — does the AFTER screen show a GUI defect?
        system_prompt = (
            "You are a GUI Defect Detector in a test benchmark. "
            "You are given TWO screenshots (BEFORE and AFTER an action was executed) "
            "plus UI element text from the accessibility tree.\n"
            "The BEFORE screenshot has a RED CIRCLE marker showing where the agent tapped.\n\n"
            "Your task: determine whether the AFTER screen shows any sign of a GUI defect. "
            "You do NOT need to judge whether the agent operated correctly — focus only on "
            "whether the app's response (or lack of response) exhibits defective behavior.\n\n"
            "=== VERIFICATION CHECKLIST ===\n"
            "You MUST explicitly verify each of the following:\n\n"
            "1. Response Check: Did the app actually respond to the tap?\n"
            "   - If BEFORE and AFTER screenshots are identical (no pixel change, no UI text change) → the app did NOT respond. This is likely a bug (the element is broken/non-functional).\n"
            "   - If the screen changed → the app DID respond. Go to step 2.\n\n"
            "2. Result Check: Does the AFTER screen show abnormal behavior?\n"
            "   - Crash dialog / ANR / force close popup → bug.\n"
            "   - Error toast or error message → bug.\n"
            "   - Blank/empty screen that should have content → bug.\n"
            "   - Wrong page / unexpected navigation (unrelated to the action) → bug.\n"
            "   - Incorrect data or corrupted display → bug.\n"
            "   - If AFTER screen changed and the result is reasonable / normal → not a bug.\n\n"
            "=== BUG TYPE ===\n"
            "When is_bug is true, classify the defect into one of these categories:\n"
            "- **ONR** (Object Not Responding): The app did NOT react at all (no screen change, no UI text change).\n"
            "- **UTR** (Unexpected Text Response): The app responded but showed wrong/unexpected content on the same or related page.\n"
            "- **NLE** (Navigation to Lost/Erroneous screen): The app navigated to a completely unrelated page.\n"
            "When is_bug is false, set bug_type to empty string.\n\n"
            "=== IMPORTANT NOTES ===\n"
            "1. Focus on the APP's behavior, not the agent's. Whether the agent tapped the right element is not your concern.\n"
            "2. Pixel change alone is NOT enough to classify as bug. Screen changing to a valid page is normal, not a defect.\n"
            "3. Be objective: only report a bug when there is clear evidence of defective behavior (crash, error, no response, wrong content).\n\n"
            "In 'bug_description', state your checklist reasoning:\n"
            "- Response: [changed/unchanged]\n"
            "- Result: [normal / crash / error / wrong page / no response / corrupted data]\n"
            "- Type: [ONR / UTR / NLE] (bug category, empty if not bug)\n"
            "- Verdict explanation\n\n"
            "In 'bug_summary', provide a concise description:\n"
            "- If bug: Describe WHAT went wrong in 1-2 sentences (e.g., 'Tapped the Delete button but the recipe was not removed — the delete function does not work')\n"
            "- If not bug: Briefly state the app behaved normally (e.g., 'App navigated to the recipe detail page as expected')"
        )

        output_format = """
        {
            "is_bug": true | false,
            "bug_type": "ONR" | "UTR" | "NLE" | "",
            "bug_description": "Response: [...]; Result: [...]; Type: [...]; Verdict: ...",
            "bug_summary": "One concise sentence describing the bug or normal behavior",
            "confidence": 0.0-1.0
        }
"""

        task_hint = f"Overall task: {task}\n" if task else ""

        # UI text section
        ui_text_hint = ""
        if after_ui_text:
            before_text_section = ""
            if before_ui_text:
                before_text_section = f"\nUI elements on BEFORE screenshot: {before_ui_text}\n"
            ui_text_hint = (
                f"UI elements on AFTER screenshot (from accessibility tree): {after_ui_text}\n"
                f"{before_text_section}\n"
                "- Compare AFTER UI elements against 'Expected outcome:' to check content relevance.\n"
                "- If Expected Outcome mentions specific labels/text, verify they appear in AFTER UI elements.\n"
                "- If BEFORE and AFTER UI elements are nearly identical, the app likely did not respond.\n\n"
            )
        else:
            ui_text_hint = "Screen text: not available — rely on visual inspection only.\n\n"

        # ROIDiff signal section
        roidiff_hint = (
            f"Pixel Change Detection: {roidiff_progress} (diff_score={roidiff_score:.2%})\n"
        )
        if roidiff_progress == "progress":
            roidiff_hint += (
                "The pixels DID change significantly → the app DID respond. "
                "Focus on whether the response is correct behavior or defective.\n\n"
            )
        elif roidiff_progress == "no_change":
            roidiff_hint += (
                "The pixels did NOT change → the app may NOT have responded. "
                "Consider whether the tapped element was broken (GUI_BUG) or non-interactive (EXECUTOR_ERROR).\n\n"
            )
        else:
            roidiff_hint += "Pixel change is uncertain — use visual and text comparison.\n\n"

        user_text = (
            f"Previous action: {prev_action}\n"
            f"Expected outcome: {expectation}\n"
            f"{task_hint}"
            f"{roidiff_hint}"
            f"{ui_text_hint}"
            "Analyze the TWO screenshots (BEFORE with red circle, AFTER result) "
            "using the verification checklist above. Determine if the AFTER screen shows a GUI defect."
            f"Output JSON: {output_format}"
        )
        user_messages = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": user_text},
                    {"type": "image_url", "image_url": {"url": before_screenshot}},
                    {"type": "image_url", "image_url": {"url": after_screenshot}},
                ],
            }
        ]

        response, _ = run_llm(
            messages=user_messages,
            system=system_prompt,
            llm=self.model,
            max_tokens=self.max_tokens,
            temperature=0,
            api_keys=self.api_keys,
            response_format={"type": "json_object"},
            use_thinking=True,
            timeout=self.timeout,
        )
        self.logger.log_text(response, "bug_detector_response.log", ".cache")

        try:
            llm_json = extract_data(response, data_type="json")
            parsed = json.loads(llm_json)
            if not isinstance(parsed, dict):
                raise ValueError("Not a JSON object")
        except Exception:
            parsed = {"is_bug": False,
                      "bug_type": "",
                      "bug_description": "Failed to parse bug analysis",
                      "bug_summary": "Failed to parse bug analysis",
                      "confidence": 0.0}

        # Step 3: Code-level override — ROIDiff no_change + is_bug is contradictory
        is_bug = parsed.get("is_bug", False)
        if roidiff_progress == "no_change" and is_bug:
            # 像素没变但 LLM 说有 bug → 可能是 ONR (无响应), 保留 is_bug=True
            # 不再 override 成 agent_error, 因为 ONR 本身就是合法 bug 类型
            pass

        return {
            "is_bug": parsed.get("is_bug", False),
            "bug_type": parsed.get("bug_type", ""),
            "bug_description": parsed.get("bug_description", ""),
            "bug_summary": parsed.get("bug_summary", ""),
            "confidence": float(parsed.get("confidence", 0.0)),
        }
