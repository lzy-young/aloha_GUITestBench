"""auto_explore_v1 - 向后兼容入口

默认运行 dual_agent_explore/ 中的新双 Agent 框架。
--engine legacy 显式运行原 auto_explore_v1/ 实现；模块导入仍兼容旧类。

直接调用:
    python auto_explore_v1.py --app broccoli --max_actions 30
"""
def main():
    import sys
    if '--engine' in sys.argv:
        index = sys.argv.index('--engine')
        if index + 1 == len(sys.argv):
            raise SystemExit('--engine requires dual or legacy')
        engine = sys.argv[index + 1]
        del sys.argv[index:index + 2]
    elif any(arg.startswith('--engine=') for arg in sys.argv):
        argument = next(arg for arg in sys.argv if arg.startswith('--engine='))
        engine = argument.split('=', 1)[1]
        sys.argv.remove(argument)
    else:
        engine = 'dual'
    if engine == 'legacy':
        from auto_explore_v1.run import main as run
    elif engine == 'dual':
        from dual_agent_explore.cli import main as run
    else:
        raise ValueError('engine must be dual or legacy')
    return run()


def __getattr__(name):
    if name == 'AutoExplorerV1':
        from auto_explore_v1.core import AutoExplorerV1
        return AutoExplorerV1
    raise AttributeError(name)

__all__ = ["AutoExplorerV1", "main"]

if __name__ == "__main__":
    import sys
    sys.exit(main())
