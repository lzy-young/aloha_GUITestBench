"""auto_explore_v1 - BFS 探索器 (LLM 模式)

特点:
- 接入 v2.4 状态指纹
- 用 hash 直接做 visited key
- BFS 推进唯一来源: 测 task 跳出 → 入队
- chain 自然增长 (测 task 产生的 actions 拼到 chain)
- LLM 模式: observe→retrieve→generate 生成 test_tasks → 遍历测 (不依赖 KB)
- 经验闭环: state 测完 → ingest_state 写经验库; 下个 state 读经验库指导

分层:
- 【主类】core.py    : AutoExplorerV1
- 【环境】env.py     : emulator 连接 + app 启动
- 【工具】kb/chain/filter/enqueue/actions/dump/replay/planner.py
- 【经验】experience_manager.py / experience_extractor.py
- 【入口】run.py     : main() CLI
"""
__version__ = "0.4.0"
__all__ = ["AutoExplorerV1", "main", "short_class_name", "_short_class_name"]

from .core import AutoExplorerV1
from .run import main
from .kb import short_class_name

# test 兼容
_short_class_name = short_class_name
