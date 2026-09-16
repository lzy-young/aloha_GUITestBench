"""
集成测试: 用 android_world 真实环境 + 真人操作, 测试 state_fingerprint.

用法:
    1. 启动 Android emulator (Pixel 6 API 33)
       ~/Android/Sdk/emulator/emulator -avd Pixel_6_API_33 -no-snapshot -grpc 8554
    2. 跑这个脚本
    3. 在 emulator 里手动操作 (打开 app, 点按钮, 输文字...)
    4. 按 Enter 截图当前 state
    5. 看 hash 是否按预期变化

这个脚本不执行任何 action, 只在用户按 Enter 时记录当前 state 的 hash.
"""
import os
import sys
import time

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _PROJECT_ROOT)
# android_world 子目录
sys.path.insert(0, _PROJECT_ROOT)

from android_world.env import env_launcher
from GUIAgent.state_fingerprint import state_fingerprint


def main():
    print("=" * 60)
    print("State Fingerprint 集成测试 (android_world + 真人操作)")
    print("=" * 60)
    print()
    print("启动 android_world 环境...")
    print("(确保 emulator 已经在运行: emulator -avd Pixel_6_API_33 -grpc 8554)")
    print()
    
    try:
        env = env_launcher.load_and_setup_env(
            console_port=5554,
            emulator_setup=False,  # 假设 app 已经装好
            freeze_datetime=True,
        )
    except Exception as e:
        print(f"启动失败: {e}")
        print()
        print("请先启动 emulator:")
        print("  ~/Android/Sdk/emulator/emulator -avd Pixel_6_API_33 -no-snapshot -grpc 8554")
        return 1
    
    print("环境启动成功!")
    print()
    print("=" * 60)
    print("操作说明:")
    print("  - 在 emulator 里手动操作 app")
    print("  - 按 Enter 记录当前 state 的 hash")
    print("  - 输入 'q' 退出")
    print("=" * 60)
    print()
    
    sample_count = 0
    last_hash = None
    
    while True:
        try:
            cmd = input(f"\n[样本 #{sample_count+1}] 按 Enter 截图, 输入 'q' 退出: ").strip()
        except EOFError:
            break
        
        if cmd.lower() == 'q':
            break
        
        # 截图当前 state
        state = env.get_state(wait_to_stabilize=True)
        ui_elements = state.ui_elements
        
        # 计算 hash
        h = state_fingerprint(ui_elements)
        
        # 统计
        interactive_count = sum(
            1 for el in ui_elements
            if getattr(el, "is_clickable", False) or getattr(el, "is_checkable", False)
        )
        
        # 显示
        print(f"  Hash:     {h}")
        print(f"  节点数:   {len(ui_elements)} (interactive: {interactive_count})")
        print(f"  时间:     {time.strftime('%H:%M:%S')}")
        
        if last_hash == h:
            print(f"  ⚠️  与上一个相同 (state 没变)")
        elif last_hash is not None:
            print(f"  ✓  变了 (上次: {last_hash})")
        last_hash = h
        
        # 显示前 5 个 interactive 节点 (供调试)
        print("  Interactive 节点 (前 5):")
        count = 0
        for el in ui_elements:
            if not (getattr(el, "is_clickable", False) or getattr(el, "is_checkable", False)):
                continue
            text = (getattr(el, "text", "") or "")[:20]
            rid = (getattr(el, "resource_name", "") or "")[:30]
            cls = (getattr(el, "class_name", "") or "")[:20]
            print(f"    [{cls}] rid={rid} text={text!r}")
            count += 1
            if count >= 5:
                break
        
        sample_count += 1
    
    print(f"\n总共记录 {sample_count} 个样本, 退出")


if __name__ == "__main__":
    sys.exit(main() or 0)
