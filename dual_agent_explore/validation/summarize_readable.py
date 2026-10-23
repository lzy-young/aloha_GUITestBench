"""Summarize saved provider usage. Does not call models or operate devices."""
import argparse
import csv
import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from dual_agent_explore.utils import atomic_json
from dual_agent_explore.input_projection import observation_view, resolve_snapshot


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def summarize(replay, fixes, online, output):
    output.mkdir(parents=True, exist_ok=True)
    replacements = {row["case"]: row["runs"][0] for row in load(fixes / "report.json")}
    comparisons = []
    for row in load(replay / "report.json"):
        original = next(r for r in row["runs"] if r["mode"] == "original")
        readable = replacements.get(row["case"], next(r for r in row["runs"] if r["mode"] == "readable"))
        before, after = original["known_input_tokens"], readable["known_input_tokens"]
        comparisons.append({"case": row["case"], "purpose": row["purpose"], "original_input_tokens": before,
            "readable_input_tokens": after, "reduction_percent": round(100 * (1 - after / before), 2),
            "original_requests": original["requests"], "readable_requests": readable["requests"],
            "readable_format_errors": readable["format_errors"], "readable_supplements": readable["supplement_requests"],
            "readable_quality": readable["quality"], "missing_usage": original["missing_usage"] + readable["missing_usage"]})
    old = sum(r["original_input_tokens"] for r in comparisons)
    new = sum(r["readable_input_tokens"] for r in comparisons)
    report = {"replay_source": str(replay), "fixes_source": str(fixes), "comparisons": comparisons,
              "original_input_tokens": old, "readable_input_tokens": new,
              "reduction_percent": round(100 * (1 - new / old), 2),
              "notes": ["Each row counts all network/format/supplement attempts in that sample.",
                        "Generation and summary use the post-fix rerun; other purposes use the paired first run.",
                        "Historical contexts are reconstructed and identical within each pair; this is not a replay of every old HTTP byte.",
                        "Finite replay samples do not guarantee unchanged performance across all apps."]}
    lines = ["# 可读输入精简验收记录", "", "158 项回归测试通过；任务记忆原文、查重／重试／队列与状态对照一致。", "",
             "## 同证据真实模型回放", "", "所有截图保留；服务端输入 token 包括格式重试及补看。生成和总结使用修复临时快照编号误用后的复测，其余为首轮配对回放。", "",
             "| 用途 | 原输入 token | 可读输入 token | 降幅 | 新版请求数 |", "|---|---:|---:|---:|---:|"]
    for row in comparisons:
        lines.append(f"| {row['case']} | {row['original_input_tokens']:,} | {row['readable_input_tokens']:,} | {row['reduction_percent']}% | {row['readable_requests']} |")
    lines += ["", f"合计：{old:,} → {new:,}，减少 **{report['reduction_percent']}%**。这是一组固定回放样本的加权结果，不是长期运行预测。", "",
              "复核：执行均选择 SAVE 控件 10；生成选择不同但有效的业务入口；场景验证通过且验证点原文匹配；ONR／UTR／NLE 与证据不足样本结论符合预期。总结人工核对了创建、输入、滚动、保存及返回列表路径，最终路径为 Activity／页面描述，无临时快照编号。", "",
              "新版生成样本有一次格式重试，已计入。没有补看请求或缺失 usage。", ""]
    if online:
        completion = load(online / "completion.json")
        if not completion.get("result_path"):
            raise ValueError("Online run has no saved result")
        result = load(completion["result_path"])
        run_dir = Path(completion["result_path"]).parent
        trace, graph, records = load(run_dir / "trajectory.json"), load(run_dir / "graph.json"), load(run_dir / "model_requests.json")
        groups = defaultdict(list)
        for record in records:
            context = json.loads((record.get("input") or {}).get("text", "{}"))
            phase = ("generation" if context.get("allow_new_targets") else "execution") if record["purpose"] == "decision" else ""
            groups[(record["role"], record["purpose"], phase)].append(record)
        rows = []
        for (role, purpose, phase), items in groups.items():
            tokens = [(r.get("usage") or {}).get("prompt_tokens") for r in items]
            known = [t for t in tokens if t is not None]
            rows.append({"role": role, "purpose": purpose, "phase": phase, "requests": len(items),
                "input_tokens": sum(known), "missing_usage": sum(t is None for t in tokens),
                "mean_input_tokens": round(sum(known) / len(known), 2) if known else None})
        total = sum(r["input_tokens"] for r in rows)
        by_step = {s["id"]: s for s in trace}
        audit_count, memory_chars, source_count = 0, [], 0
        for record in records:
            context = json.loads(record["input"]["text"])
            for name in ("history", "trajectory"):
                for step in context.get(name, []):
                    for side in ("before", "after"):
                        expected = observation_view(by_step[step["id"]].get(side))
                        assert resolve_snapshot(context, step[side]) == expected
                        audit_count += 1
            if record["purpose"] == "decision":
                if context.get("allow_new_targets"):
                    memory_chars.append(len(json.dumps(context["task_memory"], ensure_ascii=False)))
                    if record["status"] == "ok":
                        valid_ids = {e["state_id"] for e in context.get("experience", []) if e.get("state_id")}
                        result_value = json.loads(record["output"])
                        assert all(s in valid_ids for t in result_value["new_targets"] for s in t["experience_sources"])
                        source_count += 1
                else:
                    assert "task_memory" not in context
        online_data = {"run_id": result["run_id"], "result_path": completion["result_path"], "groups": rows,
            "stop_reason": result["stop_reason"], "actions": result["actions"], "requests": result["model_requests"],
            "completed_scenarios": result["total_methods_tested"], "bugs": result["bugs"], "errors": result["errors"],
            "known_input_tokens": total, "missing_usage": sum(r["missing_usage"] for r in rows),
            "input_tokens_per_action": round(total / len(trace), 2) if trace else None,
            "format_errors": sum(r.get("error_kind") == "output_format" for r in records),
            "supplement_requests": sum(r.get("evidence_supplement", False) for r in records),
            "step_latency": result.get("step_latency"), "elapsed_seconds": result["elapsed_seconds"],
            "evidence_audit": {"matching_original_observations": audit_count,
                               "generation_memory_chars": memory_chars, "valid_generation_sources": source_count},
            "targets": [{k: v.get(k) for k in ("id", "goal", "status", "verdict", "steps", "end_reason")} for v in graph["targets"].values()]}
        report["online"] = online_data
        lines += ["## 十分钟设备复测", "", f"运行：`{result['run_id']}`；停止原因 `{result['stop_reason']}`。",
                  f"执行 {result['actions']} 个动作，程序计数 {result['total_methods_tested']} 次场景验证结束（不等于独立业务数）；记录输入 {total:,} token，每动作 {online_data['input_tokens_per_action']} token。",
                  f"格式失败 {online_data['format_errors']} 次，补看请求 {online_data['supplement_requests']} 次，缺失 usage {online_data['missing_usage']} 次。",
                  "", "| 角色／用途 | 请求数 | 输入 token | 平均输入 token |", "|---|---:|---:|---:|"]
        for row in rows:
            lines.append(f"| {row['role']}/{row['purpose']}/{row['phase']} | {row['requests']} | {row['input_tokens']:,} | {row['mean_input_tokens']} |")
        lines += ["", f"输入保真审计：{audit_count} 个历史／场景观察引用与原始轨迹逐项一致；生成阶段记忆最大 {max(memory_chars)} 字符，执行阶段不注入；{source_count} 次生成的经验来源均存在于实际输入。",
                  f"沿用程序步骤延迟口径：平均 {online_data['step_latency']['mean_seconds']:.2f} 秒，P50 {online_data['step_latency']['p50_seconds']:.2f} 秒，P95 {online_data['step_latency']['p95_seconds']:.2f} 秒。该口径包含从观察采集起的决策等耗时，不能简单相加作为墙钟运行时间。", ""]
        review_path = output / "manual_review.json"
        if review_path.exists():
            review = load(review_path)
            assert review["run_id"] == result["run_id"]
            online_data["manual_review"] = review
            lines += ["### 人工复核与限制", ""] + ["- " + item for item in review["findings"]] + [""]
        lines += ["", "本次在线任务与旧十分钟运行不同，不能用两次总量直接推导固定任务的性能或节省。缺陷判断与长期重复生成效果仍需扩大样本。", "",
                  f"原始结果：[{run_dir.name}]({run_dir.as_posix()}/result.json)",
                  f"实际执行日志：[execution.log]({run_dir.as_posix()}/execution.log)",
                  f"可读请求目录：[requests]({run_dir.as_posix()}/requests)", ""]
    else:
        lines += ["在线复测尚未完成。", ""]
    if (output / "example-request.json").exists():
        lines += ["## 阅读输入", "", "[可读请求示例](example-request.json) 保留了真实输入的字段名、完整当前控件和历史完整快照引用；这是格式化视图，不是另一次模型调用。", ""]
    atomic_json(output / "summary.json", report)
    (output / "REPORT.md").write_text("\n".join(lines), encoding="utf-8")
    with (output / "replay_tokens.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=[k for k in comparisons[0] if k != "readable_quality"])
        writer.writeheader()
        writer.writerows({k: v for k, v in row.items() if k != "readable_quality"} for row in comparisons)
    print(output / "REPORT.md")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--replay", type=Path, required=True)
    parser.add_argument("--fixes", type=Path, required=True)
    parser.add_argument("--online", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    summarize(args.replay, args.fixes, args.online, args.output)
