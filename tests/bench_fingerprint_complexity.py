"""复杂度基准测试"""
import sys
import os
import time

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _PROJECT_ROOT)

from GUIAgent.state_fingerprint import state_fingerprint, build_parent_map


class FakeBBox:
    def __init__(self, x_min, x_max, y_min, y_max):
        self.x_min = x_min
        self.x_max = x_max
        self.y_min = y_min
        self.y_max = y_max


def gen_elements(n):
    """生成 n 个模拟元素 (含 CardView + 嵌套 TextView)"""
    elements = []
    for i in range(n):
        # 容器
        elements.append(type('El', (), {
            'class_name': 'RecyclerView',
            'resource_id': 'rv',
            'resource_name': 'rv',
            'text': '',
            'content_description': '',
            'is_clickable': False,
            'is_checkable': False,
            'is_visible': True,
            'bbox_pixels': FakeBBox(0, 10000, 0, 10000),
        })())
        # 列表项
        elements.append(type('El', (), {
            'class_name': 'CardView',
            'resource_id': f'item_{i}',
            'resource_name': f'item_{i}',
            'text': '',
            'content_description': '',
            'is_clickable': True,
            'is_checkable': False,
            'is_visible': True,
            'bbox_pixels': FakeBBox(10, 200, i * 300, i * 300 + 280),
        })())
        # 项内 TextView
        elements.append(type('El', (), {
            'class_name': 'TextView',
            'resource_id': f'tv_{i}',
            'resource_name': f'tv_{i}',
            'text': f'Item {i}',
            'content_description': '',
            'is_clickable': False,
            'is_checkable': False,
            'is_visible': True,
            'bbox_pixels': FakeBBox(20, 180, i * 300 + 20, i * 300 + 100),
        })())
    return elements


for n_total in [30, 60, 150, 300, 600]:
    n_cards = n_total // 3
    elements = gen_elements(n_cards)

    # 测 build_parent_map
    start = time.time()
    for _ in range(10):
        parent_map = build_parent_map(elements)
    t_build = (time.time() - start) / 10

    # 测完整 state_fingerprint
    start = time.time()
    for _ in range(10):
        h = state_fingerprint(elements)
    t_total = (time.time() - start) / 10

    print(f"n={len(elements):4d} (cards={n_cards:3d})  build_parent_map: {t_build*1000:6.2f}ms  total: {t_total*1000:6.2f}ms")
