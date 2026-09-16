"""
极简 demo: 用 environment.py 的方式获取 ui_elements + 算 hash + 保存截图.

跟 environment.py:159-215 一样的逻辑, 但不执行 LLM 决策.
适合真人操作 + 实时观察 hash 变化 + 复盘误判.

新增功能:
- visited 集合: 记录已访问的 hash, 标注是否首次/重访
- mobile_env 风格过滤: 每到新界面调用 _filter_ui_elements, 对比过滤前后元素数

用法:
    1. 启动 emulator
    2. python tests/demo_hash_with_environment.py
    3. 在 emulator 里手动操作
    4. 按 Enter 截图 + 算 hash
    5. 输入 'q' 退出, 看误判分析
"""
import os
import sys
import time
from pathlib import Path

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _PROJECT_ROOT)
os.chdir(_PROJECT_ROOT)  # 保证 yaml 路径正确

import yaml
import numpy as np
from PIL import Image

from GUITestBench.app_environment import AppEnvironmentManager
from GUIAgent.state_fingerprint import state_fingerprint


def load_config():
    """从 configs/android_env.yaml 读 emulator 配置."""
    config_path = os.path.join(_PROJECT_ROOT, "configs", "android_env.yaml")
    with open(config_path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def save_screenshot(state, output_dir: Path, index: int) -> Path:
    """保存截图 (跟 environment.py:163-173 一样)."""
    output_dir.mkdir(parents=True, exist_ok=True)

    screenshot = state.pixels
    if isinstance(screenshot, Image.Image):
        img = screenshot.convert("RGB")
    else:
        if len(screenshot.shape) == 3:
            img = Image.fromarray(screenshot).convert("RGB")
        else:
            img = Image.fromarray(screenshot)

    path = output_dir / f"screenshot_{index:03d}.png"
    img.save(path)
    return path


def filter_ui_elements(ui_elements):
    """
    mobile_env 风格的过滤函数 (跟 GUITestBench/mobile_env.py:288 一致).
    保留: 有 class_name AND (有 text/desc/hint/resource_name).
    目的: 过滤纯装饰节点, 避免 LLM 操作无意义组件.
    """
    filtered = []
    for e in ui_elements:
        cls = getattr(e, "class_name", "") or ""
        text = getattr(e, "text", "") or ""
        desc = getattr(e, "content_description", "") or getattr(e, "content_desc", "") or ""
        hint = getattr(e, "hint_text", "") or ""
        rid = getattr(e, "resource_name", "") or getattr(e, "resource_id", "") or ""
        if cls and (text or desc or hint or rid):
            filtered.append(e)
    return filtered


def main():
    print("=" * 60)
    print("Demo: 用 environment.py 模式算 state hash + 保存截图")
    print("=" * 60)

    config = load_config()
    env_config = config.get("environment", {})
    print(f"console_port: {env_config.get('console_port')}")
    print(f"grpc_port: {env_config.get('grpc_port')}")
    print(f"adb_path: {env_config.get('adb_path')}")
    print()

    # 截图保存目录
    output_dir = Path(_PROJECT_ROOT) / "experiments-hash-demo" / f"run_{time.strftime('%Y%m%d_%H%M%S')}"
    print(f"截图保存到: {output_dir}")
    print()

    print("连接 emulator...")
    try:
        manager = AppEnvironmentManager(
            console_port=env_config.get("console_port", 5556),
            grpc_port=env_config.get("grpc_port", 8557),
            adb_path=env_config.get("adb_path", "adb"),
        )
    except Exception as e:
        print(f"连接失败: {e}")
        return 1

    print("连接成功!")
    print()
    print("=" * 60)
    print("操作: emulator 里手动操作, 按 Enter 截图, 'q' 退出")
    print("=" * 60)
    print()

    sample_count = 0
    last_hash = None
    # visited 集合: hash -> {first_seen_index, visit_count, semantic_name?}
    visited = {}
    # 记录每次 hash 变更时刻的截图路径, 便于回溯
    history = []  # [(index, hash, screenshot_path, change_type, visit_type)]

    while True:
        try:
            cmd = input(f"\n[样本 #{sample_count+1}] Enter 截图, 'q' 退出: ").strip()
        except EOFError:
            break

        if cmd.lower() == "q":
            break

        # 跟 environment.py:161 一样拿 state
        try:
            state = manager.get_state(wait_to_stabilize=True)
        except Exception as e:
            print(f"  ⚠️ get_state 失败: {e}")
            time.sleep(1)
            continue

        time.sleep(0.3)
        ui_elements = state.ui_elements

        # 调用 mobile_env 风格的过滤函数, 观察过滤前后变化
        filtered_elements = filter_ui_elements(ui_elements)
        filtered_count = len(filtered_elements)

        # 算 hash (用未过滤的元素, 跟原来一致)
        h = state_fingerprint(ui_elements)

        # 保存截图
        try:
            img_path = save_screenshot(state, output_dir, sample_count)
        except Exception as e:
            img_path = None
            print(f"  ⚠️ 截图保存失败: {e}")

        # 判定变化类型
        if last_hash is None:
            change_type = "INIT"
        elif h == last_hash:
            change_type = "SAME"
        else:
            change_type = "DIFF"

        # visited 集合判定: 首次/重访
        if h in visited:
            visit_type = "REVISIT"
            visited[h]["visit_count"] += 1
            visited[h]["last_seen"] = sample_count
        else:
            visit_type = "NEW"
            visited[h] = {
                "first_seen": sample_count,
                "visit_count": 1,
                "last_seen": sample_count,
            }

        # 统计
        interactive_count = sum(
            1 for el in ui_elements
            if getattr(el, "is_clickable", False) or getattr(el, "is_checkable", False)
        )

        # 调试: 打印所有 class_name 集合, 便于判断
        classes = sorted(set(getattr(el, "class_name", "") for el in ui_elements))
        interactive_classes = sorted(set(
            getattr(el, "class_name", "")
            for el in ui_elements
            if getattr(el, "is_clickable", False) or getattr(el, "is_checkable", False)
        ))

        print(f"  Hash:     {h}  [{change_type}]  [{visit_type}]")
        print(f"  节点:     {len(ui_elements)} (interactive: {interactive_count}, mobile_env 过滤后: {filtered_count})")
        print(f"  时间:     {time.strftime('%H:%M:%S')}")
        if img_path:
            print(f"  截图:     {img_path.name}")
        print(f"  Classes:  {classes}")
        print(f"  Interact: {interactive_classes}")

        if change_type == "SAME":
            print(f"  → 跟上次一样 (hash 未变)")
        elif change_type == "DIFF":
            print(f"  → 跟上次不同 (上次: {last_hash})")

        if visit_type == "REVISIT":
            meta = visited[h]
            print(f"  → 重访 (第 {meta['visit_count']} 次, 首次: 样本 #{meta['first_seen']}, 上次: #{meta['last_seen']-1 if meta['last_seen']==sample_count else meta['last_seen']})")

        # mobile_env 过滤差异: 哪些节点被过滤掉了?
        if filtered_count != len(ui_elements):
            removed = len(ui_elements) - filtered_count
            print(f"  过滤掉:   {removed} 个装饰节点")

        # 显示前 5 个 mobile_env 过滤后的元素
        print("  Mobile_env 过滤后节点 (前 5):")
        count = 0
        for el in filtered_elements:
            text = (getattr(el, "text", "") or "")[:20]
            rid = (getattr(el, "resource_id", "") or getattr(el, "resource_name", "") or "")[:30]
            cls = (getattr(el, "class_name", "") or "")[:25]
            print(f"    [{cls}] rid={rid} text={text!r}")
            count += 1
            if count >= 5:
                break

        history.append((sample_count, h, img_path, change_type, visit_type))
        last_hash = h
        sample_count += 1

    # 总结 + 误判分析
    print()
    print("=" * 60)
    print("访问总结")
    print("=" * 60)
    print(f"总样本: {sample_count}")
    print(f"唯一 state (hash): {len(visited)}")
    print(f"visited 重访次数: {sum(1 for h, meta in visited.items() if meta['visit_count'] > 1)}")
    print(f"截图保存: {output_dir}")
    print()

    # 统计 hash 变化点
    changes = [h for h in history if h[3] == "DIFF"]
    sames = [h for h in history if h[3] == "SAME"]
    inits = [h for h in history if h[3] == "INIT"]
    revisits = [h for h in history if h[4] == "REVISIT"]
    news = [h for h in history if h[4] == "NEW"]
    print(f"状态变化点 (DIFF): {len(changes)}")
    print(f"状态相同点 (SAME): {len(sames)}")
    print(f"初始点 (INIT):    {len(inits)}")
    print(f"新访问 (NEW):     {len(news)}")
    print(f"重访问 (REVISIT): {len(revisits)}")
    print()

    # visited 集合详细列表
    print("=" * 60)
    print("Visited 集合 (按首次访问顺序)")
    print("=" * 60)
    for h, meta in sorted(visited.items(), key=lambda x: x[1]["first_seen"]):
        print(f"  [{meta['first_seen']:03d}] {h}  访问 {meta['visit_count']} 次")
    print()

    # 误判分析: 提示用户回看截图
    print("=" * 60)
    print("误判回看指引")
    print("=" * 60)
    print()
    print("要检查两类情况:")
    print()
    print("1) SAME 但界面实际变了 (漏判)")
    print("   → 翻 SAME 的截图, 看是不是不同界面")
    print()
    print("2) DIFF 但界面实际一样 (误判)")
    print("   → 翻 DIFF 的截图, 看是不是同一界面")
    print()
    print(f"所有截图: {output_dir}")
    print()
    print("所有 hash 变化点:")
    for idx, h, path, ct, vt in history:
        marker = "  " if ct == "SAME" else "→ " if ct == "DIFF" else "★ "
        visit_marker = "(NEW)" if vt == "NEW" else "(REVISIT)"
        fname = path.name if path else "?"
        print(f"  {marker}[{idx:03d}] {h} ({ct}) {visit_marker}  {fname}")

    try:
        manager.close()
    except Exception:
        pass

    return 0


if __name__ == "__main__":
    sys.exit(main())
