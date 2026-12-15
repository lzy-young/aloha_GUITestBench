import os
import json
import uuid
import base64
import logging
from datetime import datetime, timedelta, timezone
from typing import Dict

from GUIAgent.Aloha_Act.ui_aloha.act.gui_agent.actor.ui_aloha_actor import AlohaActor
from GUIAgent.Aloha_Act.ui_aloha.act.gui_agent.planner.ui_aloha_planner import AlohaPlanner
from GUIAgent.Aloha_Act.ui_aloha.act.gui_agent.planner.rule_observer import RuleObserver
from GUIAgent.Aloha_Act.ui_aloha.act.gui_agent.planner.bug_detector import BugDetector

def validate_request(data: Dict) -> bool:
    """Minimal validation for incoming request data.

    Only `screenshot` and `query` are required; `task_id` is optional and will
    be generated server-side when missing.
    """
    required_fields = ["screenshot", "query"]
    return all(field in data for field in required_fields)

def setup_logging_directory(task_id: str) -> str:
    """Set up logging directory for the current request."""
    timestamp = datetime.now().strftime("%m%d-%H-%M-%S")
    log_dir = os.path.join(os.environ.get("GUITESTBENCH_ARTIFACT_DIR", "./logs"), f"{task_id}_{timestamp}")
    # log_dir = os.path.join("./logs", f"{task_id}")
    os.makedirs(log_dir, exist_ok=True)
    return log_dir


def prepare_response(loop_result: Dict) -> Dict:
    """Prepare the API response from the loop result.

    The shape is stable for client integration and visualization.
    """
    return {
        "status": "success",
        "generated_plan": loop_result.get("plan_details", {}),
        "generated_action": loop_result.get("action", {}),
        "current_traj_step": loop_result.get("curr_traj_step", 1),
        "complete_flag": loop_result.get("complete_flag", False),
    }
    

def initialize_agent_components(config, trace_dir, api_keys):
    """Initialize and return all agent components from config/env."""
    planner_model = config.get("planner_model", "gpt-4o")
    enable_observer = bool(config.get("enable_observer", True))
    bug_detector_model = config.get("bug_detector_model", planner_model)
    bug_detector_max_tokens = int(config.get("bug_detector_max_tokens", 1200))
    default_planner_max_tokens = 1200 if str(planner_model).lower() in {"ui-tars", "local-cua", "local-ui-tars"} else 8000
    planner_max_tokens = int(config.get("planner_max_tokens", default_planner_max_tokens))
    actor_model = config.get("actor_model", "oai-operator")
    os_name = config.get("os_name", "windows")
    llm_timeout = int(config.get("llm_timeout", 60) or 0) or None
    
    # experience_table 已废弃 (auto_explore_v1 用自己的 ExperienceManager)
    # task_decomposer 已废弃 (BFS 用 TaskGenerator 代替)

    observer = None
    if enable_observer:
        observer = RuleObserver(
            model=bug_detector_model,
            max_tokens=bug_detector_max_tokens,
            os_name=os_name,
            api_keys=api_keys,
            roidiff_threshold=int(config.get("roidiff_threshold", 10)),
            roidiff_window_size=int(config.get("roidiff_window_size", 80)),
            progress_threshold=float(config.get("progress_threshold", 0.01)),
        )

    return {
        "experience_table": None,
        "observer": observer,
        "planner": AlohaPlanner(
            model=planner_model,
            os_name=os_name,
            max_tokens=planner_max_tokens,
            api_keys=api_keys,
            timeout=llm_timeout,
        ),
        "actor": AlohaActor(model=actor_model, os_name=os_name, api_keys=api_keys),
        "bug_detector": BugDetector(
            model=bug_detector_model,
            max_tokens=bug_detector_max_tokens,
            api_keys=api_keys,
            timeout=llm_timeout,
        ),
    }


def save_screenshot(screenshot: str, save_screenshot_dir: str = "./cache") -> str:
    """Persist a base64-encoded screenshot to disk and return its path."""
    save_screenshot_dir = os.environ.get("GUITESTBENCH_ARTIFACT_DIR", save_screenshot_dir)
    os.makedirs(save_screenshot_dir, exist_ok=True)
    utc_plus_8 = timezone(timedelta(hours=8))
    current_time = datetime.now(utc_plus_8).strftime("%Y%m%d_%H%M%S")

    screenshot_path = os.path.join(
        save_screenshot_dir, f"screenshot_{current_time}_{uuid.uuid4()}.png"
    )
    with open(screenshot_path, "wb") as f:
        f.write(base64.b64decode(screenshot))
    return screenshot_path


def load_api_keys(json_path: str = "./config/api_keys.json") -> Dict[str, str]:
    """Load API keys from environment and optional JSON file (git-ignored)."""
    keys: Dict[str, str] = {}
    
    try:
        if os.path.exists(json_path):
            with open(json_path, "r", encoding="utf-8") as f:
                file_keys = json.load(f) or {}
            if isinstance(file_keys, dict):
                for k, v in file_keys.items():
                    keys.setdefault(k, v)
    except Exception as e:
        logging.getLogger("aloha.app").warning(f"Could not read API keys file: {e}")

    for export_key in [
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "GOOGLE_API_KEY",
        "CLAUDE_API_KEY",
        "CLAUDE_BASE_URL",
        "OPERATOR_OPENAI_API_KEY",
        "LOCAL_CUA_MODEL_URL",
        "LOCAL_CUA_MODEL_NAME",
    ]:
        if export_key in keys and not os.getenv(export_key):
            os.environ[export_key] = keys[export_key]

    return keys



def normalize_skill_guidance(retrieved_skills) -> str:
    if not retrieved_skills:
        return ""
    formatted_skills = []
    for idx, skill in enumerate(retrieved_skills, start=1):
        goal = skill.get("goal", "")
        formatted_skills.append(f"Skill {idx}: {goal}")
    return  "\n".join(formatted_skills)

def normalize_action_examples(action_examples) -> str:
    if not action_examples:
        return ""
    formatted_examples = []
    for idx, example in enumerate(action_examples, start=1):
        example_payload = {
            "subtask": str(example.get("subtask", "")).strip(),
            "action": str(example.get("action", "")).strip(),
        }
        formatted_examples.append(
            "Example " + str(idx) + ": " + json.dumps(example_payload, ensure_ascii=False)
        )
    return "\n".join(formatted_examples)