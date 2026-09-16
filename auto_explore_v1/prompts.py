"""prompts.py - auto_explore_v1 共享工具入口

复用 aloha_act 的基础设施, 避免 auto_explore_v1 各模块重复造轮子:
- prompt 模板加载 (load_prompt / render_prompt)
- config 单例 (config, 直接 from .prompts import config)
- api_keys 加载 (load_api_keys, 复用 aloha 的 app_utils.load_api_keys)

prompt 模板外置到
  GUIAgent/Aloha_Act/ui_aloha/act/gui_agent/prompt_templates/<模块>/<名>.txt
跟 aloha 项目 (planner/actor/task_decomposer) 风格一致: Jinja2 渲染含变量的模板.
"""
from pathlib import Path
from typing import Any

# ── 复用 aloha_act 的 config 单例 (import 即加载 config.yaml) ──
from GUIAgent.Aloha_Act.config import config  # noqa: F401  (re-export)

# ── api_keys 路径: 与 config.yaml 同目录 (GUIAgent/Aloha_Act/config/) ──
import GUIAgent.Aloha_Act.config as _aloha_config_mod
from GUIAgent.Aloha_Act.ui_aloha.act.utils.app_utils import load_api_keys as _aloha_load_api_keys

_API_KEYS_PATH = str(Path(_aloha_config_mod.__file__).parent / "api_keys.json")


def load_api_keys() -> dict:
    """加载 api_keys.json (复用 aloha app_utils.load_api_keys).

    aloha 版读 JSON + 把标准 key 导出到 os.environ (OPENAI_API_KEY 等).
    依赖 aloha_act 的 planner/observer/roidiff/cv2 等 (android 虚拟环境已装).
    """
    return _aloha_load_api_keys(_API_KEYS_PATH)


# ── prompt 模板目录定位 (复用 aloha 的 path_utils) ──
try:
    from GUIAgent.Aloha_Act.ui_aloha.act.utils.path_utils import prompt_templates_path
    _TEMPLATES_DIR: Path = prompt_templates_path()
except ImportError:
    # 兜底: 直接算绝对路径
    _TEMPLATES_DIR = (
        Path(__file__).resolve().parent.parent
        / "GUIAgent" / "Aloha_Act" / "ui_aloha" / "act" / "gui_agent" / "prompt_templates"
    )


_jinja_env = None


def _get_env():
    """惰性构建 Jinja2 Environment (跟 aloha planner/actor 一致)"""
    global _jinja_env
    if _jinja_env is None:
        from jinja2 import Environment, FileSystemLoader
        _jinja_env = Environment(
            loader=FileSystemLoader(str(_TEMPLATES_DIR)),
            keep_trailing_newline=True,
            autoescape=False,
        )
    return _jinja_env


def load_prompt(rel_path: str) -> str:
    """读取静态 prompt 文本 (不含变量).

    rel_path 相对 prompt_templates, 如 "experience_extractor/system.txt"
    """
    return (_TEMPLATES_DIR / rel_path).read_text(encoding="utf-8")


def render_prompt(rel_path: str, **kwargs: Any) -> str:
    """Jinja2 渲染 prompt 模板.

    rel_path 相对 prompt_templates, 如 "task_generator/user.txt"
    模板内用 {{ var }} 占位.
    """
    return _get_env().get_template(rel_path).render(**kwargs)
