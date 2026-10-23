"""Configuration has no dependency on the legacy agent stack."""
import json
import os
import importlib
from dataclasses import dataclass, field, replace
from pathlib import Path


def builtin_profiles():
    """Aloha-style built-ins keep protocol details out of the everyday config."""
    common = {"vision": True, "max_output_tokens": 8192}
    profiles = {
        "ds_v41_flash": dict(common, adapter="openai_chat", model="deepseek-flash",
            base_url="https://api.deepseek.com/v1", base_url_env="OPENAI_BASE_URL", model_env="OPENAI_MODEL",
            api_key_env="OPENAI_API_KEY", json_mode=True, thinking=True, reasoning_effort="low"),
        "qwen_38_max": dict(common, adapter="openai_chat", model="qwen3.8-max",
            base_url="https://dashscope.aliyuncs.com/compatible-mode/v1", base_url_env="OPENAI_BASE_URL", model_env="OPENAI_MODEL",
            api_key_env="OPENAI_API_KEY", json_mode=True, thinking=False, options={"thinking_field": "enable_thinking"}),
    }
    for name, adapter, prefix, model in (
        ("relay_chat", "openai_chat", "OPENAI", "your-vision-model"),
        ("relay_responses", "openai_responses", "OPENAI", "your-vision-model"),
        ("relay_anthropic", "anthropic", "CLAUDE", "your-claude-model"),
    ):
        profiles[name] = dict(common, adapter=adapter, model=model, model_env=f"{prefix}_MODEL",
            base_url="https://relay.example/v1", base_url_env=f"{prefix}_BASE_URL",
            api_key_env=f"{prefix}_API_KEY", normalize_base_url=True)
    return profiles


@dataclass
class Profile:
    adapter: str
    model: str
    base_url: str
    api_key_env: str
    vision: bool = True
    json_mode: bool = False
    timeout: float = 60
    retries: int = 2
    max_output_tokens: int = 2048
    thinking: bool | None = None
    reasoning_effort: str | None = None
    headers: dict = field(default_factory=dict)
    options: dict = field(default_factory=dict)
    base_url_env: str | None = None
    model_env: str | None = None
    normalize_base_url: bool = False
    endpoint_url: str | None = None
    endpoint_url_env: str | None = None
    auth_type: str = "auto"

    def __post_init__(self):
        if not 0 < self.timeout <= 60 or not 0 <= self.retries <= 2:
            raise ValueError("timeout must be in (0, 60]; retries in [0, 2]")
        if self.max_output_tokens < 128:
            raise ValueError("max_output_tokens must be >= 128")
        if type(self.vision) is not bool or type(self.json_mode) is not bool:
            raise ValueError("vision and json_mode must be boolean")
        if type(self.normalize_base_url) is not bool:
            raise ValueError("normalize_base_url must be boolean")
        if self.auth_type not in ("auto", "bearer", "x-api-key", "x-goog-api-key"):
            raise ValueError("Unsupported auth_type")
        if self.endpoint_url is not None and not self.endpoint_url.startswith(("https://", "http://")):
            raise ValueError("endpoint_url must be an HTTP(S) endpoint")
        if self.thinking is not None and type(self.thinking) is not bool:
            raise ValueError("thinking must be boolean or null")
        protected = {"model", "messages", "input", "instructions", "system", "contents", "systemInstruction"}
        if protected.intersection(self.options):
            raise ValueError("options cannot override normalized messages, images or model")
        if not self.base_url.startswith(("https://", "http://")):
            raise ValueError("base_url must be an HTTP(S) endpoint")
        if any(k.lower() in ("authorization", "x-api-key", "x-goog-api-key") for k in self.headers):
            raise ValueError("Put credentials in api_keys.json or environment variables, not headers")


@dataclass
class Limits:
    max_actions: int = 200
    max_requests: int = 600
    runtime_seconds: float = 1800
    scenario_actions: int = 20
    navigation_actions: int = 10
    finish_seconds: float = 120

    def __post_init__(self):
        if any(v <= 0 for v in vars(self).values()):
            raise ValueError("All limits must be positive")
        for name in ("max_actions", "max_requests", "scenario_actions", "navigation_actions"):
            if type(getattr(self, name)) is not int:
                raise ValueError(f"{name} must be an integer")
        if self.finish_seconds > 120:
            raise ValueError("Finalization must not exceed 120 seconds")


@dataclass
class InputSettings:
    mode: str = "readable"
    decision_max_chars: int = 40000
    generation_max_chars: int = 40000
    step_detection_max_chars: int = 40000
    scenario_detection_max_chars: int = 60000
    summary_max_chars: int = 40000
    task_recovery_max_chars: int = 12000

    def __post_init__(self):
        if self.mode == "compact":
            self.mode = "readable"  # Legacy spelling; numeric encoding is no longer sent.
        if self.mode not in ("readable", "original"):
            raise ValueError("input.mode must be readable or original (compact is a legacy alias)")
        for name, value in vars(self).items():
            if name != "mode" and (type(value) is not int or value < 256):
                raise ValueError(f"input.{name} must be an integer >= 256")


@dataclass
class TaskMemorySettings:
    prompt_max_chars: int = 18000
    facts_max_chars: int = 8000
    detail_max_chars: int = 10000
    detail_max_records: int = 3
    mode: str = "exact"
    review_max_chars: int = 24000
    local_reflection: bool = True
    recovery_enabled: bool = True

    def __post_init__(self):
        if type(self.prompt_max_chars) is not int or self.prompt_max_chars < 256:
            raise ValueError("task_memory.prompt_max_chars must be an integer >= 256")
        for name in ("facts_max_chars", "detail_max_chars"):
            if type(getattr(self, name)) is not int or getattr(self, name) < 256:
                raise ValueError(f"task_memory.{name} must be an integer >= 256")
        if type(self.detail_max_records) is not int or self.detail_max_records < 1:
            raise ValueError("task_memory.detail_max_records must be an integer >= 1")
        if self.mode not in ("exact", "semantic"):
            raise ValueError("task_memory.mode must be exact or semantic")
        if type(self.review_max_chars) is not int or self.review_max_chars < 256:
            raise ValueError("task_memory.review_max_chars must be an integer >= 256")
        if type(self.local_reflection) is not bool:
            raise ValueError("task_memory.local_reflection must be boolean")
        if type(self.recovery_enabled) is not bool:
            raise ValueError("task_memory.recovery_enabled must be boolean")


class Config:
    def __init__(self, path=None, overrides=None):
        self.path = Path(path or os.environ.get("DUAL_AGENT_CONFIG") or
                         Path(__file__).with_name("config") / "config.yaml").resolve()
        data = load_document(self.path)
        allowed = {"profiles", "roles", "limits", "memory", "task_memory", "input", "adapter_modules", "run", "api_keys_file",
                   "explorer_model", "detector_model", "explorer_max_tokens", "detector_max_tokens",
                   "llm_timeout", "llm_max_retry", "max_runtime_minutes", "experience_db_dir",
                   "experience_chroma_dir", "experience_retrieve_min_sim", "experience_retrieve_top_k"}
        unknown = set(data) - allowed - set(vars(Limits())) - set(vars(RunSettings()))
        if unknown:
            raise ValueError("Unknown configuration fields: " + ", ".join(sorted(unknown)))
        key_path = data.get("api_keys_file", "api_keys.json" if self.path.suffix.lower() in (".yaml", ".yml") else None)
        self.api_keys_path = (self.path.parent / key_path).resolve() if key_path else None
        self.api_keys = load_api_keys(self.api_keys_path)
        self.profiles = {}
        definitions = builtin_profiles()
        for name, settings in data.get("profiles", {}).items():
            complete = {"adapter", "model", "base_url", "api_key_env"}.issubset(settings)
            definitions[name] = dict(settings) if complete else definitions.get(name, {}) | settings
        for name, settings in definitions.items():
            for field_name in ("base_url", "model", "endpoint_url"):
                variable = settings.get(field_name + "_env")
                if variable:
                    value = os.environ.get(variable) or self.api_keys.get(variable)
                    if value:
                        settings[field_name] = value.strip()
            if "llm_timeout" in data:
                settings["timeout"] = data["llm_timeout"]
            if "llm_max_retry" in data:
                settings["retries"] = data["llm_max_retry"]
            self.profiles[name] = Profile(**settings)
        self.roles = {"explorer": "ds_v41_flash", "detector": "ds_v41_flash"} | data.get("roles", {})
        for role in ("explorer", "detector"):
            if role + "_model" in data:
                self.roles[role] = data[role + "_model"]
        limits = dict(data.get("limits", {}))
        for name in vars(Limits()):
            if name in data:
                limits[name] = data[name]
        if "max_runtime_minutes" in data:
            limits["runtime_seconds"] = data["max_runtime_minutes"] * 60
        self.limits = Limits(**(limits | (overrides or {})))
        self.task_memory = TaskMemorySettings(**data.get("task_memory", {}))
        self.input = InputSettings(**data.get("input", {}))
        self.memory = {"db_dir": "experience_db", "chroma_dir": ".chroma", "threshold": 0.75, "top_k": 3} | data.get("memory", {})
        for source, dest in (("experience_db_dir", "db_dir"), ("experience_chroma_dir", "chroma_dir"),
                             ("experience_retrieve_min_sim", "threshold"), ("experience_retrieve_top_k", "top_k")):
            if source in data:
                self.memory[dest] = data[source]
        self.run = RunSettings(**(dict(data.get("run", {})) | {
            name: data[name] for name in vars(RunSettings()) if name in data}))
        self.adapter_modules = data.get("adapter_modules", [])
        if not isinstance(self.adapter_modules, list) or not all(isinstance(m, str) for m in self.adapter_modules):
            raise ValueError("adapter_modules must be a list of local Python module names")
        for module in self.adapter_modules:
            importlib.import_module(module)
        for role in ("explorer", "detector"):
            if self.roles.get(role) not in self.profiles:
                raise ValueError(f"Unknown profile for {role}")
            if not self.profiles[self.roles[role]].vision:
                raise ValueError(f"{role} requires real image input")
            if role + "_max_tokens" in data:
                name = self.roles[role]
                profile = replace(self.profiles[name], max_output_tokens=data[role + "_max_tokens"])
                if profile != self.profiles[name]:
                    self.roles[role] = name + "__" + role
                    self.profiles[self.roles[role]] = profile

    def credentials_present(self):
        return {name: bool(os.environ.get(self.profiles[self.roles[name]].api_key_env) or
                           self.api_keys.get(self.profiles[self.roles[name]].api_key_env))
                for name in ("explorer", "detector")}

    def snapshot(self):
        return {"profiles": {name: vars(self.profiles[name]) for name in dict.fromkeys(self.roles.values())},
                "roles": self.roles, "limits": vars(self.limits), "memory": self.memory,
                "task_memory": vars(self.task_memory),
                "input": vars(self.input),
                "adapter_modules": self.adapter_modules, "run": vars(self.run)}


@dataclass
class RunSettings:
    app: str = "broccoli"
    output: str = "experiments-dual-agent"
    console_port: int = 5556
    grpc_port: int = 8557
    adb_path: str = "adb"
    task: str | None = None
    force_reinstall: bool = False

    def __post_init__(self):
        for name in ("console_port", "grpc_port"):
            value = getattr(self, name)
            if type(value) is not int or not 0 < value < 65536:
                raise ValueError(f"{name} must be an integer port in [1, 65535]")
        for name in ("app", "output", "adb_path"):
            if not isinstance(getattr(self, name), str) or not getattr(self, name).strip():
                raise ValueError(f"{name} must be a nonempty string")
        if self.task is not None and not isinstance(self.task, str):
            raise ValueError("task must be a string or null")
        if type(self.force_reinstall) is not bool:
            raise ValueError("force_reinstall must be boolean")


def load_document(path):
    content = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() in (".yaml", ".yml"):
        try:
            import yaml
        except ImportError:
            raise RuntimeError("YAML configuration requires PyYAML in the Android Python environment") from None
        value = yaml.safe_load(content)
    else:
        value = json.loads(content)
    if not isinstance(value, dict):
        raise ValueError("Configuration must be a mapping")
    return value


def load_api_keys(path):
    """Local credentials stay outside profiles, snapshots and process environment."""
    if path is None or not path.exists():
        return {}
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                             for k, v in value.items()):
        raise ValueError("api_keys.json must map names to string values")
    return {k: v.strip() for k, v in value.items() if v.strip()}
