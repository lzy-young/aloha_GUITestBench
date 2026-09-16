"""auto_explore_v1 - 向后兼容入口

实现已拆分到 auto_explore_v1/ 包 (3 类分层):
- core.py    : AutoExplorerV1 主类
- env.py     : emulator 环境连接
- kb/chain/filter/enqueue/actions/dump.py : 工具函数
- run.py     : main() CLI

直接调用:
    python auto_explore_v1.py --app broccoli --max_steps 30
"""
from auto_explore_v1.run import main
from auto_explore_v1.core import AutoExplorerV1

__all__ = ["AutoExplorerV1", "main"]

if __name__ == "__main__":
    import sys
    sys.exit(main())
