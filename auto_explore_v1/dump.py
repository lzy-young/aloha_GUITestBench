"""dump.py - 撞死路时 dump 截图 + UI 树全量 JSON, 排查 is_clickable/bbox 解析问题

输出到 <output_dir>/dead_end_dumps/dead_end_<ts>.{png,json}
"""
import json
import datetime
from pathlib import Path
from typing import Any

from .kb import short_class_name


def dump_dead_end(
    env: Any,
    output_dir: Path,
    state: Any,
    app_name: str,
    all_clickable: int,
    clickable_no_bbox: int,
    compute_hash_fn,
) -> None:
    """撞死路时调用, 写截图 + JSON 到 output_dir/dead_end_dumps/

    compute_hash_fn: callable(state) -> str, 用来在 dump 里记当前 hash
    """
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    # 现场重算一次 hash, 仅用于 dump 标识
    try:
        h_now = compute_hash_fn(state)
    except Exception:
        h_now = "<hash-failed>"

    import os
    dump_dir = Path(os.environ.get("GUITESTBENCH_ARTIFACT_DIR", str(output_dir))) / "dead_end_dumps"
    dump_dir.mkdir(parents=True, exist_ok=True)

    _save_screenshot(env, dump_dir, ts)
    _save_elements_json(state, app_name, h_now, all_clickable, clickable_no_bbox, dump_dir, ts)


def _save_screenshot(env: Any, dump_dir: Path, ts: str) -> None:
    """截图保存: 优先 state.pixels, 兜底 controller.get_screenshot"""
    try:
        img_path = dump_dir / f"dead_end_{ts}.png"
        png_data = None

        # 优先路径: env.get_state() 返回的 state.pixels (PIL/numpy)
        try:
            fresh_state = env.get_state(wait_to_stabilize=True)
            pixels = getattr(fresh_state, "pixels", None)
        except Exception:
            pixels = None

        if pixels is not None:
            try:
                from PIL import Image
                if not isinstance(pixels, Image.Image):
                    import numpy as np
                    pixels = Image.fromarray(np.array(pixels))
                pixels.convert("RGB").save(img_path)
                png_data = img_path.read_bytes()
            except Exception as e:
                print(f"  📸 state.pixels 保存失败: {e}")

        # 兜底: controller.get_screenshot()
        if not png_data and hasattr(env, "controller"):
            try:
                controller = (
                    env.controller
                    if not callable(getattr(env, "controller", None))
                    else env.controller()
                )
                if hasattr(controller, "get_screenshot"):
                    result = controller.get_screenshot()
                    if isinstance(result, (bytes, bytearray)):
                        img_path.write_bytes(bytes(result))
                        png_data = bytes(result)
                    elif result is not None:
                        from PIL import Image
                        import numpy as np
                        Image.fromarray(np.array(result)).convert("RGB").save(img_path)
                        png_data = img_path.read_bytes()
            except Exception as e:
                print(f"  📸 controller.get_screenshot 异常: {e}")

        if png_data:
            print(f"  📸 截图已保存: {img_path}")
        else:
            print(f"  📸 截图失败: 拿不到 pixels / controller.get_screenshot")
    except Exception as e:
        print(f"  📸 截图异常: {e}")


def _save_elements_json(
    state: Any,
    app_name: str,
    h_now: str,
    all_clickable: int,
    clickable_no_bbox: int,
    dump_dir: Path,
    ts: str,
) -> None:
    """把全量 UI 树写到 JSON"""
    elements_dump = []
    for i, el in enumerate(state.ui_elements):
        bbox = getattr(el, "bbox_pixels", None) or getattr(el, "bbox", None)
        bbox_dict = None
        if bbox is not None:
            bbox_dict = {
                "x_min": getattr(bbox, "x_min", None),
                "y_min": getattr(bbox, "y_min", None),
                "x_max": getattr(bbox, "x_max", None),
                "y_max": getattr(bbox, "y_max", None),
            }
        elements_dump.append({
            "i": i,
            "class": short_class_name(getattr(el, "class_name", "") or ""),
            "text": (getattr(el, "text", "") or "")[:50],
            "rid": (getattr(el, "resource_id", "") or "")[:50],
            "desc": (getattr(el, "content_description", "") or "")[:30],
            "hint": (getattr(el, "hint_text", "") or "")[:30],
            "is_clickable": getattr(el, "is_clickable", False),
            "is_checkable": getattr(el, "is_checkable", False),
            "is_enabled": getattr(el, "is_enabled", True),
            "is_focusable": getattr(el, "is_focusable", False),
            "bbox": bbox_dict,
        })

    dump = {
        "ts": ts,
        "hash": h_now,
        "app": app_name,
        "total_elements": len(state.ui_elements),
        "clickable_count": all_clickable,
        "clickable_no_bbox": clickable_no_bbox,
        "elements": elements_dump,
    }
    json_path = dump_dir / f"dead_end_{ts}.json"
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(dump, f, ensure_ascii=False, indent=2)
    print(f"  📋 UI 树 dump 已保存: {json_path} (共 {len(elements_dump)} 个元素)")
