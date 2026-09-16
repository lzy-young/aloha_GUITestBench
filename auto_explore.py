"""
App UI Exploration Tool
---
Traverse all screens of an app automatically, build a state transition graph,
and detect unresponsive buttons (ONR bugs).

Usage:
    python auto_explore.py --app_name broccoli --max_depth 2 --output output/broccoli

Requires: Android emulator running on console_port 5556.
"""

import os
import json
import time
import hashlib
import argparse
from pathlib import Path
from datetime import datetime

from PIL import Image
import imagehash  # pip install imagehash

from GUIAgent.simple_env import SimpleAdbEnv
from android_world.env.json_action import JSONAction
from android_world.env.actuation import execute_adb_action
from GUITestBench.constant import APK2PATH, APP2PACKAGE, ACTIVITY_MAP


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def install_and_open(app_name: str, env: SimpleAdbEnv):
    apk_path = APK2PATH.get(app_name.lower())
    activity = ACTIVITY_MAP.get(app_name.lower())
    if not apk_path or not activity:
        raise ValueError(f"App '{app_name}' not found")

    from android_world.env import adb_utils
    try:
        adb_utils.install_apk(apk_path, env.controller)
    except Exception:
        pass

    import subprocess
    adb_path = os.environ.get("ANDROID_HOME", "") + "/platform-tools/adb" if os.environ.get("ANDROID_HOME") else "adb"
    emulator_id = f"emulator-{env.console_port}" if hasattr(env, 'console_port') else "emulator-5556"
    subprocess.run([adb_path, "-s", emulator_id, "shell", "am", "start", "-n", activity],
                   capture_output=True, check=False)
    time.sleep(3)


def _to_pil(pixels) -> Image.Image:
    import numpy as np
    if isinstance(pixels, Image.Image):
        return pixels.convert("RGB")
    elif isinstance(pixels, np.ndarray):
        return Image.fromarray(pixels).convert("RGB")
    else:
        return Image.fromarray(np.array(pixels)).convert("RGB")


def screenshot_hash(env: SimpleAdbEnv, stabilize: bool = True) -> str:
    state = env.get_state(wait_to_stabilize=stabilize)
    return str(imagehash.phash(_to_pil(state.pixels)))


def save_screenshot(env: SimpleAdbEnv, path: str):
    state = env.get_state(wait_to_stabilize=True)
    _to_pil(state.pixels).save(path)


def get_clickable_elements(env: SimpleAdbEnv) -> list:
    """Get all interactive UI elements (clickable or with visible text)."""
    state = env.get_state(wait_to_stabilize=True)
    elements = []
    for el in state.ui_elements:
        inner = getattr(el, 'ui_element', el)
        if not getattr(inner, 'is_enabled', True):
            continue
        clickable = getattr(inner, 'is_clickable', False)
        has_text = bool(inner.text or inner.content_description)
        if not clickable and not has_text:
            continue

        x1 = getattr(inner, 'x1', 0) or (hasattr(inner, 'bbox_pixels') and inner.bbox_pixels.x_min) or 0
        y1 = getattr(inner, 'y1', 0) or (hasattr(inner, 'bbox_pixels') and inner.bbox_pixels.y_min) or 0
        x2 = getattr(inner, 'x2', 0) or (hasattr(inner, 'bbox_pixels') and inner.bbox_pixels.x_max) or 0
        y2 = getattr(inner, 'y2', 0) or (hasattr(inner, 'bbox_pixels') and inner.bbox_pixels.y_max) or 0
        if x2 <= x1 or y2 <= y1:
            continue

        text = inner.text or inner.content_description or inner.resource_name or ""
        elements.append({
            "x1": x1, "y1": y1, "x2": x2, "y2": y2,
            "cx": (x1 + x2) // 2, "cy": (y1 + y2) // 2,
            "label": (text[:30] if text else "unknown"),
        })
    return elements


def el_hash(el: dict) -> str:
    raw = f"{el['x1']},{el['y1']},{el['x2']},{el['y2']},{el['label']}"
    return hashlib.md5(raw.encode()).hexdigest()[:8]


# ---------------------------------------------------------------------------
# Core Explorer
# ---------------------------------------------------------------------------

class AppExplorer:
    def __init__(self, app_name: str, output_dir: str, max_depth: int = 3, max_nodes: int = 200):
        self.app_name = app_name
        self.output_dir = Path(output_dir)
        self.max_depth = max_depth
        self.max_nodes = max_nodes
        self.output_dir.mkdir(parents=True, exist_ok=True)

        self.visited = {}
        self.nodes = []
        self.edges = []
        self.bugs = []
        self._node_counter = 0

    def _new_node(self, phash: str, depth: int) -> int:
        nid = self._node_counter
        self._node_counter += 1
        ss_path = str(self.output_dir / f"screen_{nid:04d}.png")
        self.nodes.append({"id": nid, "phash": phash, "screenshot": ss_path, "depth": depth})
        self.visited[phash] = nid
        return nid

    def run(self):
        env = SimpleAdbEnv(console_port=5556, adb_path="adb")
        try:
            install_and_open(self.app_name, env)
            time.sleep(3)

            start_phash = screenshot_hash(env)
            start_id = self._new_node(start_phash, 0)
            save_screenshot(env, self.nodes[start_id]["screenshot"])
            print(f"Start: node {start_id}")

            self._dfs_explore(env, start_id, start_phash, 0)
            self._save_results()
        finally:
            env.close()

    def _dfs_explore(self, env, node_id: int, node_phash: str, depth: int):
        if depth >= self.max_depth or self._node_counter >= self.max_nodes:
            return

        # Navigate to this node once (re-launch for first call, back for recursion returns)
        self._replay_to(env, node_id)

        elements = get_clickable_elements(env)
        print(f"\n[{self._node_counter}] Node {node_id} (depth={depth}), {len(elements)} elements")

        tested = set()
        for el in elements:
            if self._node_counter >= self.max_nodes:
                return
            eh = el_hash(el)
            if eh in tested:
                continue
            tested.add(eh)

            action = JSONAction(action_type="click", x=el["cx"], y=el["cy"])
            try:
                execute_adb_action(action=action, screen_elements=[], screen_size=env.logical_screen_size, env=env.controller)
            except Exception:
                continue
            time.sleep(0.8)

            new_phash = screenshot_hash(env, stabilize=False)
            if new_phash == node_phash:
                print(f"  ⚠️ ONR: '{el['label'][:30]}'")
                self.bugs.append({"element_label": el["label"], "element_hash": eh, "screen_id": node_id, "x": el["cx"], "y": el["cy"]})
                continue

            if new_phash in self.visited:
                target_id = self.visited[new_phash]
            else:
                target_id = self._new_node(new_phash, depth + 1)
                save_screenshot(env, self.nodes[target_id]["screenshot"])

            self.edges.append({"from": node_id, "to": target_id, "element_label": el["label"], "element_hash": eh})
            print(f"  ✓ '{el['label'][:25]}' → node {target_id}")

            if target_id >= node_id:
                self._dfs_explore(env, target_id, new_phash, depth + 1)
                # After child DFS returns, back to parent
                from android_world.env import adb_utils
                adb_utils.issue_generic_request(["shell", "input", "keyevent", "4"], env.controller)
                time.sleep(1)
                if screenshot_hash(env, stabilize=False) != node_phash:
                    self._replay_to(env, node_id)
            else:
                # Already-visited node: back to parent
                from android_world.env import adb_utils
                adb_utils.issue_generic_request(["shell", "input", "keyevent", "4"], env.controller)
                time.sleep(1)
                if screenshot_hash(env, stabilize=False) != node_phash:
                    self._replay_to(env, node_id)

    def _replay_to(self, env, node_id: int):
        """Navigate from main page to target node by replaying recorded clicks."""
        if node_id == 0:
            install_and_open(self.app_name, env)
            time.sleep(3)
            return
        # Build reverse path
        clicks = []
        cur = node_id
        while cur > 0:
            parent, eh = None, None
            for e in self.edges:
                if e["to"] == cur and e["from"] < cur:
                    parent, eh = e["from"], e["element_hash"]
                    break
            if parent is None:
                break
            clicks.append(eh)
            cur = parent
        install_and_open(self.app_name, env)
        time.sleep(2)
        for eh in reversed(clicks):
            elements = get_clickable_elements(env)
            target = next((e for e in elements if el_hash(e) == eh), None)
            if not target:
                return
            action = JSONAction(action_type="click", x=target["cx"], y=target["cy"])
            try:
                execute_adb_action(action=action, screen_elements=[], screen_size=env.logical_screen_size, env=env.controller)
            except Exception:
                continue
            time.sleep(0.8)

    def _save_results(self):
        result = {
            "app_name": self.app_name,
            "timestamp": datetime.now().isoformat(),
            "total_nodes": len(self.nodes),
            "total_edges": len(self.edges),
            "onr_bugs": self.bugs,
            "nodes": self.nodes,
            "edges": self.edges,
        }
        out = self.output_dir / "exploration_result.json"
        with open(out, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        print(f"\nNodes: {len(self.nodes)}, Edges: {len(self.edges)}, ONR: {len(self.bugs)}")
        print(f"Output: {out}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--app_name", required=True)
    parser.add_argument("--output", default="./output/explore")
    parser.add_argument("--max_depth", type=int, default=2)
    parser.add_argument("--max_nodes", type=int, default=100)
    args = parser.parse_args()

    AppExplorer(args.app_name, args.output, args.max_depth, args.max_nodes).run()
