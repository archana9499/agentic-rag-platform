import argparse
import csv
import json
import math
import random
from collections import Counter
from pathlib import Path
from statistics import mean, median

from evaluation.protocol import PRIVATE_RUNS, publication

METRICS = (
    "gold_overlap_fraction_at_k", "gold_span_coverage_at_k", "gold_hit_rate_at_k", "first_gold_hit_reciprocal_rank_at_k", "faithfulness", "answer_relevancy",
    "contextual_precision", "contextual_recall", "contextual_relevancy", "retrieval_ms",
    "generation_ms", "total_ms", "input_tokens", "output_tokens", "observed_generation_estimate_usd",
    "tool_call_count", "retrieval_call_count", "tool_ms", "offline_scoring_ms", "agent_execution_ms",
    *(f"{stage}.{metric}" for stage in ("first_search", "cumulative_search", "offered", "cited")
      for metric in ("gold_document_coverage", "gold_physical_page_coverage", "gold_span_coverage", "all_required_evidence")),
)


def value(row, name):
    if "." in name:
        stage, metric = name.split(".", 1)
        return row.get("retrieval_stages", {}).get(stage, {}).get(metric)
    result = row.get("result", {})
    number = row.get("retrieval", {}).get(name, row.get("judged", {}).get(name, {}).get(
        "score", result.get(name, (result.get("token_usage") or {}).get(name, row.get(name))),
    ))
    return number if isinstance(number, (int, float)) and math.isfinite(number) else None


def percentile(values, fraction):
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    start = int(position)
    return ordered[start] + (ordered[math.ceil(position)] - ordered[start]) * (position - start)


def summaries(rows, scheduled=None):
    report = {}
    for mode in ("standard", "agent"):
        for cohort in ("all", "answerable", "unanswerable"):
            group = [row for row in rows if row["mode"] == mode and (
                cohort == "all" or row.get("annotation", {}).get("answerable") is (cohort == "answerable")
            )]
            counts = Counter(row["status"] for row in group)
            completed = counts["answered"] + counts["insufficient_evidence"]
            attempted = len(group) - counts["budget_blocked"] - counts["not_started"]
            ratings = [row.get("human_rating") or {} for row in group
                       if row["status"] in {"answered", "insufficient_evidence"}]
            scored = sum(rating.get("correctness") is not None for rating in ratings)
            outcomes = Counter(rating.get("outcome") for rating in ratings if rating.get("correctness") is not None)
            denominator = len(scheduled) if scheduled is not None and cohort == "all" else len(group)
            stats = {}
            for name in METRICS:
                numbers = [number for row in group if (number := value(row, name)) is not None]
                stats[name] = {
                    "n": len(numbers), "missing": denominator - len(numbers),
                    "mean": mean(numbers) if numbers else None, "median": median(numbers) if numbers else None,
                    "p90": percentile(numbers, .90) if numbers and name.endswith("_ms") else None,
                    "p95": percentile(numbers, .95) if numbers and name.endswith("_ms") else None,
                    "p99": percentile(numbers, .99) if numbers and name.endswith("_ms") else None,
                }
            report[f"{mode}:{cohort}"] = {
                "total": len(group), "status_counts": dict(counts), "metrics": stats,
                "scheduled": denominator if scheduled is not None and cohort == "all" else None,
                "attempted": attempted, "completed": completed, "failed_executions": attempted - completed,
                "scored_responses": scored, "unscored_responses": completed - scored,
                "human_outcomes": {key: outcomes[key] if scored else None for key in (
                    "correct_abstention", "unsupported_answer", "unnecessary_abstention")},
                "judge_status_counts": dict(Counter(
                    item["status"] for row in group for item in row.get("judged", {}).values()
                )),
                "error_rate": (sum(counts[key] for key in ("failed", "budget_blocked", "cancelled", "interrupted"))
                               / denominator if denominator else None),
                "abstention_rate": counts["insufficient_evidence"] / len(group) if group else None,
            }
    return report


def paired(left, right, seed=0, *, scheduled=None):
    left = {row["question_id"]: row for row in left}
    right = {row["question_id"]: row for row in right}
    common = sorted(left.keys() & right.keys())
    total = len(scheduled) if scheduled is not None else len(left.keys() | right.keys())
    comparison = {}
    for name in METRICS:
        differences = [
            b - a for key in common
            if (a := value(left[key], name)) is not None and (b := value(right[key], name)) is not None
        ]
        rng = random.Random(seed)
        interval = None
        if len(differences) >= 10 and len(differences) == total:
            samples = [mean(rng.choices(differences, k=len(differences))) for _ in range(2000)]
            interval = [percentile(samples, .025), percentile(samples, .975)]
        comparison[name] = {
            "paired_n": len(differences), "missing_pairs": total - len(differences),
            "mean_difference": mean(differences) if differences else None, "interval_95": interval,
        }
    return comparison


def compatible(left, right):
    a, b = left["configuration"], right["configuration"]
    common = ("dataset_hash", "model", "judge_model", "prompts", "embedding", "model_limits",
              "score_threshold", "seed", "concurrency", "judge_output_tokens", "judge_input_bytes",
              "retrieval_scope", "metric_version", "rubric_version")
    first, second = a.get("experiment_index") or {}, b.get("experiment_index") or {}
    return (all(a.get(key) == b.get(key) for key in common)
            and bool(first.get("corpus_hash")) and first["corpus_hash"] == second.get("corpus_hash")
            and (a.get("top_k") == b.get("top_k")
                 or (first.get("chunk_size"), first.get("chunk_overlap"))
                 == (second.get("chunk_size"), second.get("chunk_overlap"))))


def chart(output, data, name, metrics, *, scatter=False, top_k=False):
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot as plt

    figure, axes = plt.subplots(figsize=(9, 5), layout="constrained")
    drawn = False
    for metric in metrics:
        groups = {}
        for label, config, report in data:
            stats = report["metrics"]
            y = stats[metric]["mean"]
            x = stats["total_ms"]["mean"] if scatter else config.get("top_k") if top_k else label
            if x is not None and y is not None:
                mode = label.split(maxsplit=1)[-1]
                experiment = config.get("experiment_index") or {}
                group = (f" · {mode} · {experiment.get('chunk_size', '?')}/{experiment.get('chunk_overlap', '?')}"
                         if top_k else f" · {mode}" if scatter else "")
                groups.setdefault(group, []).append((x, y))
        for group, points in groups.items():
            axes.scatter(*zip(*points), label=metric + group)
            drawn = True
    if drawn:
        axes.set_title(name.replace("_", " ").title())
        axes.set_xlabel("Mean total latency (ms)" if scatter else "Top-k" if top_k else "Run and mode")
        axes.legend()
        if not scatter and not top_k:
            axes.tick_params(axis="x", labelrotation=35)
        figure.savefig(output / f"{name}.png", dpi=150)
    plt.close(figure)


def generate(paths, output, *, charts=False, root=PRIVATE_RUNS):
    with publication(output, root=root) as staged:
        _generate(paths, staged, charts=charts)


def _generate(paths, output, *, charts):
    payloads = [json.loads(path.read_text(encoding="utf-8")) for path in paths]
    reports, plot_data = {}, []
    for index, payload in enumerate(payloads, 1):
        rows = payload["results"]
        for mode in ("standard", "agent"):
            keys = [row["question_id"] for row in rows if row["mode"] == mode]
            if len(set(keys)) != len(keys):
                raise ValueError("Duplicate per-question results in report input.")
        plan = payload["configuration"].get("paired_order")
        scheduled = {item["question_id"] for item in plan} if plan is not None else None
        if scheduled is not None and (len(plan) != len(scheduled)
                                      or any(row["question_id"] not in scheduled for row in rows)):
            raise ValueError("Result identity is inconsistent with the paired plan.")
        summary = summaries(rows, scheduled)
        completed_pairs = len({row["question_id"] for row in rows if row["mode"] == "standard"
                               and row["status"] in {"answered", "insufficient_evidence"}}
                              & {row["question_id"] for row in rows if row["mode"] == "agent"
                                 and row["status"] in {"answered", "insufficient_evidence"}})
        reports[f"run_{index}"] = {
            "configuration": {key: payload["configuration"].get(key) for key in (
                "experiment_id", "dataset_version", "dataset_hash", "experiment_index", "top_k",
                "model", "judge_model", "retrieval_scope", "metric_version", "rubric_version",
            )},
            "summary": summary,
            "complete_response_pairs": completed_pairs,
            "incomplete_response_pairs": (len(scheduled) if scheduled is not None else
                                          len({row["question_id"] for row in rows})) - completed_pairs,
            "agent_minus_standard": paired(
                [row for row in rows if row["mode"] == "standard"],
                [row for row in rows if row["mode"] == "agent"],
                scheduled=scheduled,
            ),
        }
        plot_data.extend((f"{index} {mode}", payload["configuration"], summary[f"{mode}:all"])
                         for mode in ("standard", "agent"))
    comparisons = {}
    for index, left in enumerate(payloads):
        for j, right in enumerate(payloads[index + 1:], index + 1):
            if compatible(left, right):
                comparisons[f"{j + 1}_minus_{index + 1}"] = {
                    mode: paired([row for row in left["results"] if row["mode"] == mode],
                                 [row for row in right["results"] if row["mode"] == mode])
                    for mode in ("standard", "agent")
                }
    (output / "summary.json").write_text(json.dumps({"runs": reports, "comparisons": comparisons}, indent=2),
                                         encoding="utf-8")
    with (output / "summary.csv").open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["run", "group", "metric", "n", "missing", "mean", "median", "p90", "p95", "p99"])
        for run, report in reports.items():
            for group, summary in report["summary"].items():
                for name, metric in summary["metrics"].items():
                    writer.writerow([run, group, name, *metric.values()])
    lines = [
        "# Experiment summary", "", "Metrics and completeness by run and mode.", "",
        "| Run | Mode | Rows | Failed | Budget blocked | Abstained | Gold span coverage at k (n) | Faithfulness (n) | Total latency p95 (ms) |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for run, report in reports.items():
        for mode in ("standard", "agent"):
            group = report["summary"][f"{mode}:all"]
            counts = group["status_counts"]
            fields = []
            for key in ("gold_span_coverage_at_k", "faithfulness"):
                metric = group["metrics"][key]
                fields.append(f"{metric['mean']:.4f} ({metric['n']})" if metric["n"] else "— (0)")
            latency = group["metrics"]["total_ms"]["p95"]
            fields.append(f"{latency:.2f}" if latency is not None else "—")
            lines.append(f"| {run} | {mode} | {group['total']} | {counts.get('failed', 0)} | "
                         f"{counts.get('budget_blocked', 0)} | {counts.get('insufficient_evidence', 0)} | "
                         + " | ".join(fields) + " |")
    (output / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    if charts:
        chart(output, plot_data, "gold_evidence_by_k", ("gold_overlap_fraction_at_k", "gold_span_coverage_at_k"), top_k=True)
        chart(output, plot_data, "faithfulness_by_configuration", ("faithfulness",))
        chart(output, plot_data, "mode_quality", ("faithfulness", "answer_relevancy", "gold_span_coverage_at_k"))
        chart(output, plot_data, "retrieval_generation_latency", ("retrieval_ms", "generation_ms"))
        chart(output, plot_data, "quality_latency", ("faithfulness", "gold_span_coverage_at_k"), scatter=True)


def cli():
    parser = argparse.ArgumentParser()
    parser.add_argument("results", type=Path, nargs="+")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--charts", action="store_true")
    args = parser.parse_args()
    generate(args.results, args.output, charts=args.charts)


if __name__ == "__main__":
    cli()
