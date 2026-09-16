# -*- coding: utf-8 -*-
"""主循环流程图（论文级）：BFS 主循环 + 测 state + 测 task + 经验闭环 一图贯通。"""
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch

plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False


def box(ax, x, y, w, h, text, fc, ec="#2b3a55", tc="white", fs=10, bold=False, r=0.06):
    p = FancyBboxPatch((x, y), w, h,
                       boxstyle=f"round,pad=0.02,rounding_size={r}",
                       linewidth=1.4, edgecolor=ec, facecolor=fc, zorder=3)
    ax.add_patch(p)
    ax.text(x + w / 2, y + h / 2, text, ha="center", va="center",
            color=tc, fontsize=fs, fontweight="bold" if bold else "normal", zorder=4)
    return (x + w / 2, y + h / 2, x, y, x + w, y + h)


def arrow(ax, p1, p2, color="#2b3a55", style="-|>", lw=1.5, ls="-", label=None,
          label_pos=0.5, label_offset=(0.05, 0.0), label_color="#2b3a55"):
    a = FancyArrowPatch(p1, p2, arrowstyle=style, color=color,
                        linewidth=lw, linestyle=ls, mutation_scale=13, zorder=2)
    ax.add_patch(a)
    if label:
        mx = p1[0] + (p2[0] - p1[0]) * label_pos + label_offset[0]
        my = p1[1] + (p2[1] - p1[1]) * label_pos + label_offset[1]
        ax.text(mx, my, label, ha="center", va="center",
                fontsize=8.5, color=label_color, fontweight="bold",
                bbox=dict(facecolor="white", edgecolor="none", alpha=0.85, pad=1.5),
                zorder=5)


def container(ax, x, y, w, h, title, fc="#f4f6fb", ec="#9aa7bd"):
    p = FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.02,rounding_size=0.05",
                       linewidth=1.2, edgecolor=ec, facecolor=fc, zorder=1)
    ax.add_patch(p)
    ax.text(x + 0.18, y + h - 0.32, title, fontsize=12, fontweight="bold",
            color="#1a1a2e", ha="left", va="center", zorder=4)


fig, ax = plt.subplots(figsize=(15, 11))
ax.set_xlim(0, 15)
ax.set_ylim(0, 11)
ax.axis("off")

# ===== 顶部标题 =====
ax.text(7.5, 10.6, "Framework: Experience-Guided BFS Exploration of Android GUI",
        ha="center", va="center", fontsize=15, fontweight="bold", color="#1a1a2e")
ax.text(7.5, 10.18, "BFS 推进唯一来源：测 task 跳到新 hash → 入队（chain 增长）",
        ha="center", va="center", fontsize=10, color="#444", style="italic")

# ===== 左侧：BFS 主循环 =====
container(ax, 0.3, 0.4, 4.4, 9.4, "① BFS Main Loop  (AutoExplorerV1.explore)")

# 初始入队
b = box(ax, 0.6, 8.4, 3.8, 0.7, "Initial state → _enqueue_if_new\nh = state_fingerprint(state)", "#2b6cb0", fs=10)

# 出队决策
b_pop = box(ax, 0.6, 7.4, 3.8, 0.65, "queue.popleft() → (h, chain)", "#2b6cb0", fs=10)

# 卡死 / 预算
b_stuck = box(ax, 0.6, 6.45, 3.8, 0.6, "Stuck / LLM Cap / Time Budget", "#718096", fs=10)

# 调用测 state
b_test = box(ax, 0.6, 5.45, 3.8, 0.7, "_test_state_completely(h)", "#2b6cb0", bold=True, fs=11)

# 测完 → 总结
b_summ = box(ax, 0.6, 4.4, 3.8, 0.7, "ingest_state(h)  →  Experience DB", "#2e7d5b", fs=10)

# 循环 / 结束
b_done = box(ax, 0.6, 3.3, 3.8, 0.7, "mark_state_tested(h)\nqueue empty?  →  _summary()", "#2b6cb0", fs=10)

# 内部箭头
arrow(ax, (2.5, 8.4), (2.5, 8.05))
arrow(ax, (2.5, 7.4), (2.5, 7.05))
arrow(ax, (2.5, 6.45), (2.5, 6.15))
arrow(ax, (2.5, 5.45), (2.5, 5.1))
arrow(ax, (2.5, 4.4), (2.5, 4.0))
# 循环回到出队
arrow(ax, (3.0, 3.65), (4.0, 3.65))
arrow(ax, (4.0, 3.65), (4.0, 7.7), ls="--")
arrow(ax, (4.0, 7.7), (4.0, 7.7))
# 曲线到出队
from matplotlib.patches import FancyArrowPatch
a = FancyArrowPatch((4.0, 3.65), (4.4, 7.7), arrowstyle="-|>", color="#2b6cb0",
                    linewidth=1.3, linestyle="--", connectionstyle="arc3,rad=0.25",
                    mutation_scale=13, zorder=2)
ax.add_patch(a)

# ===== 中部：测 state =====
container(ax, 5.0, 0.4, 5.0, 9.4, "② Test a State  (_test_state_completely)")

# observe
b_obs = box(ax, 5.3, 9.2, 4.4, 0.6, "observe  →  state_summary\n{page_pattern, description}", "#b3541e", fs=9.5)
# retrieve
b_ret = box(ax, 5.3, 8.4, 4.4, 0.6, "retrieve  (ChromaDB cosine)\nfilter  similarity ≥ 0.75", "#b3541e", fs=9.5)
# generate
b_gen = box(ax, 5.3, 7.6, 4.4, 0.6, "generate  →  test_tasks\n{method, target, procedure}", "#b3541e", fs=9.5)
# replay
b_replay = box(ax, 5.3, 6.8, 4.4, 0.6, "replay_to_target(h, chain)\n重启 app + 走 chain", "#805ad5", fs=9.5)
# loop test task
b_loop = box(ax, 5.3, 5.9, 4.4, 0.6, "while _test_methods[h] 测 task", "#b3541e", bold=True, fs=10.5)
# compute post_h
b_post = box(ax, 5.3, 4.9, 4.4, 0.6, "post_h = fingerprint(post_state)\npost_h ≠ h 且未见过 → 入队", "#2b6cb0", fs=9.5)
# trace
b_trace = box(ax, 5.3, 3.9, 4.4, 0.6, "_save_trace_storage()\n→  experience_db/", "#805ad5", fs=9.5)

# 内部箭头
arrow(ax, (7.5, 9.2), (7.5, 9.0))
arrow(ax, (7.5, 8.4), (7.5, 8.2))
arrow(ax, (7.5, 7.6), (7.5, 7.4))
arrow(ax, (7.5, 6.8), (7.5, 6.5))
arrow(ax, (7.5, 5.9), (7.5, 5.5))
arrow(ax, (7.5, 4.9), (7.5, 4.5))
# replay -> loop 测试循环小箭头
a = FancyArrowPatch((9.3, 5.9), (9.7, 5.9), arrowstyle="-|>", color="#b3541e",
                    linewidth=1.3, mutation_scale=13, zorder=2)
ax.add_patch(a)
a = FancyArrowPatch((9.7, 5.9), (9.7, 6.95), arrowstyle="-|>", color="#b3541e",
                    linewidth=1.3, mutation_scale=13, zorder=2)
ax.add_patch(a)
a = FancyArrowPatch((9.7, 6.95), (9.3, 6.95), arrowstyle="-|>", color="#b3541e",
                    linewidth=1.3, mutation_scale=13, zorder=2)
ax.add_patch(a)
a = FancyArrowPatch((9.3, 6.95), (9.3, 5.9), arrowstyle="-|>", color="#b3541e",
                    linewidth=1.3, mutation_scale=13, zorder=2)
ax.add_patch(a)
ax.text(9.85, 6.4, "测完\n回放还原", fontsize=7.5, color="#b3541e", fontweight="bold")

# 跨层：BFS -> 测 state
arrow(ax, (4.4, 5.8), (5.3, 5.8), color="#2b6cb0", lw=1.8)
arrow(ax, (4.4, 4.75), (5.3, 4.75), color="#2b3a55", lw=1.5, ls="--",
      label="ingest_state")
# 测 state -> 经验库
arrow(ax, (9.7, 3.9), (13.5, 3.4), color="#2e7d5b", lw=1.6,
      label="trace_*.json")

# ===== 右侧：测 task 子循环 =====
container(ax, 10.3, 5.4, 4.4, 4.4, "③ Test one Task  (_test_method_llm)")

# 子循环
b_sub = box(ax, 10.6, 9.0, 3.8, 0.6, "for sub_step in 0..sub_step_cap:", "#9c4221", bold=True, fs=10)
b_planner = box(ax, 10.6, 8.1, 3.8, 0.6, "planner.step(state, screenshot)\ntest_task + procedure + prev", "#9c4221", fs=9)
b_exec = box(ax, 10.6, 7.2, 3.8, 0.6, "execute_action(env, JSONAction)", "#6b7c93", fs=9.5)
b_check = box(ax, 10.6, 6.3, 3.8, 0.6, "stop?  /  out_of_app?  /  Bug?", "#9c4221", fs=9.5)
b_save = box(ax, 10.6, 5.5, 3.8, 0.6, "pass / fail  +  trace_storage", "#2b6cb0", fs=9.5)

# 内部箭头
arrow(ax, (12.5, 9.0), (12.5, 8.7))
arrow(ax, (12.5, 8.1), (12.5, 7.8))
arrow(ax, (12.5, 7.2), (12.5, 6.9))
arrow(ax, (12.5, 6.3), (12.5, 6.1))
# 测 task -> 测 state 关系
arrow(ax, (10.6, 5.8), (9.7, 5.8), color="#b3541e", lw=1.4, label="actions")
# 测 state 的 _test_methods[h] -> 测 task
arrow(ax, (9.7, 6.0), (10.6, 9.0), color="#b3541e", lw=1.5, label="测 method")

# ===== 右侧底部：经验闭环 =====
container(ax, 10.3, 0.4, 4.4, 4.5, "④ Experience Loop  (ExperienceManager)")

b_extract = box(ax, 10.6, 4.0, 3.8, 0.6, "extract: trace → delta exp", "#2e7d5b", fs=9.5)
b_merge = box(ax, 10.6, 3.1, 3.8, 0.6, "merge: 同 state 归并", "#2e7d5b", fs=9.5)
b_retrieve = box(ax, 10.6, 2.2, 3.8, 0.6, "retrieve: Top-K (cosine)", "#2e7d5b", fs=9.5)
b_decide = box(ax, 10.6, 1.3, 3.8, 0.6, "LLM 决策: MERGE / CREATE", "#2e7d5b", fs=9.5)
b_db = box(ax, 10.6, 0.5, 3.8, 0.6, "Update: ChromaDB + state_*.json", "#1f5c46", bold=True, fs=9.5)

arrow(ax, (12.5, 4.0), (12.5, 3.7))
arrow(ax, (12.5, 3.1), (12.5, 2.8))
arrow(ax, (12.5, 2.2), (12.5, 1.9))
arrow(ax, (12.5, 1.3), (12.5, 1.1))
# DB -> retrieve（被调用） -> observe 之后
arrow(ax, (10.6, 2.5), (9.3, 8.5), color="#2e7d5b", lw=1.4, ls="--",
      label="reference\nexperiences")

# ===== 关键原则图例 =====
ax.text(0.3, 0.15, "Legend:  ■ BFS  ■ LLM  ■ Env/Replay  ■ Experience",
        fontsize=8, color="#444")
ax.text(8.5, 0.15, "Dashed = 跨层调用 / 信息回传",
        fontsize=8, color="#444", style="italic")

plt.tight_layout()
out = r"d:\aloha\aloha_GUITestBench\docs\auto_explore_mainloop.png"
plt.savefig(out, dpi=180, bbox_inches="tight", facecolor="white")
print("saved:", out)
