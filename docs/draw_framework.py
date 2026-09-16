# -*- coding: utf-8 -*-
"""绘制自动探索框架的论文级总览流程图（matplotlib 实现，无 graphviz 依赖）。"""
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch

plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False


def box(ax, x, y, w, h, text, fc, ec="#2b3a55", tc="white", fs=10, bold=False):
    p = FancyBboxPatch(
        (x, y), w, h,
        boxstyle="round,pad=0.02,rounding_size=0.06",
        linewidth=1.4, edgecolor=ec, facecolor=fc, zorder=3,
    )
    ax.add_patch(p)
    ax.text(x + w / 2, y + h / 2, text, ha="center", va="center",
            color=tc, fontsize=fs, fontweight="bold" if bold else "normal", zorder=4)
    return (x + w / 2, y + h / 2)


def arrow(ax, p1, p2, color="#2b3a55", style="-|>", lw=1.6, ls="-"):
    a = FancyArrowPatch(p1, p2, arrowstyle=style, color=color,
                        linewidth=lw, linestyle=ls, mutation_scale=14, zorder=2)
    ax.add_patch(a)


def container(ax, x, y, w, h, title, fc="#f4f6fb", ec="#9aa7bd"):
    p = FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.02,rounding_size=0.04",
                       linewidth=1.2, edgecolor=ec, facecolor=fc, zorder=1)
    ax.add_patch(p)
    ax.text(x + 0.12, y + h - 0.28, title, fontsize=11, fontweight="bold",
            color="#2b3a55", ha="left", va="center", zorder=4)


fig, ax = plt.subplots(figsize=(16, 11))
ax.set_xlim(0, 16)
ax.set_ylim(0, 11)
ax.axis("off")

# ---------- 环境层 ----------
container(ax, 0.3, 8.7, 3.2, 1.9, "Environment")
box(ax, 0.55, 9.55, 2.7, 0.62, "Android Emulator\n(AppEnvironmentManager)", "#6b7c93")
box(ax, 0.55, 8.85, 2.7, 0.55, "adb execute_adb_action", "#6b7c93")

# ---------- 探索调度层 ----------
container(ax, 0.3, 3.6, 4.6, 4.8, "Exploration Scheduler")
box(ax, 0.6, 7.6, 4.0, 0.6, "BFS State Queue  (hash, chain)", "#3a6ea5")
box(ax, 0.6, 6.85, 4.0, 0.6, "Two-state Dedup\nin_queue / tested_states", "#3a6ea5")
box(ax, 0.6, 6.1, 4.0, 0.6, "State Fingerprint v2.4\nstate_fingerprint()", "#3a6ea5")
box(ax, 0.6, 5.35, 4.0, 0.6, "chain Replay\nreplay_chain_to_state()", "#3a6ea5")
box(ax, 0.6, 4.6, 4.0, 0.6, "Stuck Guard / Budget", "#3a6ea5")
box(ax, 0.6, 3.85, 4.0, 0.6, "candidates() filter", "#3a6ea5")

# ---------- LLM 决策层 ----------
container(ax, 5.6, 3.6, 4.8, 4.8, "LLM Decision")
box(ax, 5.9, 7.6, 4.2, 0.6, "observe → state_summary", "#b3541e")
box(ax, 5.9, 6.85, 4.2, 0.6, "retrieve similar experiences", "#b3541e")
box(ax, 5.9, 6.1, 4.2, 0.6, "generate test_tasks", "#b3541e")
box(ax, 5.9, 5.35, 4.2, 0.6, "planner step-by-step\n(reflect + decide + act)", "#b3541e")
box(ax, 5.9, 4.6, 4.2, 0.6, "BugDetector", "#b3541e")
box(ax, 5.9, 3.85, 4.2, 0.6, "stop sentinel / out_of_app", "#b3541e")

# ---------- 经验闭环层 ----------
container(ax, 11.0, 3.6, 4.7, 4.8, "Experience Loop")
box(ax, 11.3, 7.6, 4.1, 0.6, "extract trace → delta", "#2e7d5b")
box(ax, 11.3, 6.85, 4.1, 0.6, "merge (same-state)", "#2e7d5b")
box(ax, 11.3, 6.1, 4.1, 0.6, "LLM merge decision\nMERGE / CREATE", "#2e7d5b")
box(ax, 11.3, 5.2, 4.1, 0.85, "Experience DB\nChromaDB + state_*.json", "#1f5c46")
box(ax, 11.3, 3.85, 4.1, 0.6, "retrieve Top-K (cosine)", "#2e7d5b")

# ---------- 箭头：环境 → 调度 ----------
arrow(ax, (3.5, 8.7), (2.6, 8.22))
arrow(ax, (3.5, 9.1), (2.6, 8.28))

# ---------- 调度 → LLM ----------
arrow(ax, (4.6, 7.9), (5.9, 7.9))
arrow(ax, (4.6, 7.15), (5.9, 7.15))

# ---------- LLM → 环境（执行动作） ----------
arrow(ax, (5.9, 5.65), (3.5, 9.1), style="-|>")
arrow(ax, (5.9, 4.9), (3.5, 9.4), style="-|>")

# ---------- LLM → 调度（还原） ----------
arrow(ax, (5.9, 4.15), (4.6, 5.65), style="-|>")

# ---------- 调度 → 经验（state 测完） ----------
arrow(ax, (4.6, 6.4), (11.3, 7.9), style="-|>")

# ---------- 经验 → LLM（检索复用） ----------
arrow(ax, (11.3, 4.15), (10.1, 7.15), style="-|>")

# ---------- 顶部标题 ----------
ax.text(8, 10.7, "Experience-Guided LLM-Driven Android GUI Testing Framework",
        ha="center", va="center", fontsize=16, fontweight="bold", color="#1a1a2e")
ax.text(8, 10.25, "Testing = Exploration (single online closed loop)",
        ha="center", va="center", fontsize=11, color="#555", style="italic")

plt.tight_layout()
out = r"d:\aloha\aloha_GUITestBench\docs\auto_explore_framework_overview.png"
plt.savefig(out, dpi=180, bbox_inches="tight", facecolor="white")
print("saved:", out)
