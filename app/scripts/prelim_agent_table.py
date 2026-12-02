"""Per-run agent cost/latency and MTTR decomposition for preliminary chapter-3 tables.

Reads raw run records (never modifies them) and writes <out>.csv and <out>.md into results/aggregated.
Usage: python app/scripts/prelim_agent_table.py <out-name> <experiment-dir>... [--exclude-llm claude]
"""

import csv
import json
import statistics
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "results"


def ts(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


def secs(a: datetime | None, b: datetime | None) -> float | None:
    return (b - a).total_seconds() if a and b else None


def row(rec: dict) -> dict | None:
    conf = rec["configuration"]
    llm = (rec.get("llm") or {}).get("model") if isinstance(rec.get("llm"), dict) else None
    out = rec.get("outcome") or {}
    if out.get("status") != "completed":
        return None
    gt, det, tim = rec["ground_truth"], rec.get("detection") or {}, rec.get("timings") or {}
    agent = rec.get("agent") or {}
    acts = [a for a in rec.get("actions") or [] if not a.get("dry_run")]
    t_inj, t_det = ts(gt.get("t_inject")), ts(det.get("t_detect"))
    t_rank = ts(tim.get("t_ranked"))
    t_rem = ts(tim.get("t_remediation_start"))
    t_first = ts(acts[0]["t_requested"]) if acts else None
    t_last_done = ts(acts[-1].get("t_done")) if acts else None
    t_rec = ts(out.get("t_recovered"))
    return {
        "run_id": rec["run_id"],
        "configuration": conf,
        "llm": llm or "-",
        "fault_type": gt["fault_type"],
        "recovered": out.get("recovered"),
        "tool_calls": len(agent.get("tool_calls") or []) if agent else None,
        "llm_latency_s": (agent.get("latency_ms") or 0) / 1000 if agent else None,
        "tokens_in_total": sum(
            agent.get(k) or 0 for k in ("tokens_in", "tokens_cache_write", "tokens_cache_read")
        )
        if agent
        else None,
        "tokens_out": agent.get("tokens_out") if agent else None,
        "cost_usd": agent.get("cost_usd") if agent else None,
        "d_detect_s": secs(t_inj, t_det),
        "d_localize_s": secs(t_det, t_rank),
        "d_decide_s": secs(t_rem, t_first),
        "d_act_s": secs(t_first, ts(acts[0].get("t_done"))) if acts else None,
        "d_check_s": secs(t_last_done, t_rec) if t_rec else None,
        "mttr_s": secs(t_inj, t_rec) if t_rec else None,
        "actions": len(acts),
    }


def med(xs: list, nd: int = 1) -> str:
    xs = [x for x in xs if x is not None]
    if not xs:
        return "-"
    q = statistics.quantiles(xs, n=4) if len(xs) > 1 else [xs[0], xs[0], xs[0]]
    return f"{statistics.median(xs):.{nd}f} [{q[0]:.{nd}f}; {q[2]:.{nd}f}] (n={len(xs)})"


def main() -> None:
    args = sys.argv[1:]
    excl = set()
    if "--exclude-llm" in args:
        i = args.index("--exclude-llm")
        excl.add(args[i + 1])
        del args[i : i + 2]
    name, exps = args[0], args[1:]
    rows = []
    for e in exps:
        for p in sorted((ROOT / "raw" / e).glob("*.json")):
            rec = json.loads(p.read_text())
            if rec["run_id"].endswith(tuple(f"-{x}-01" for x in excl)):
                continue
            r = row(rec)
            if r:
                rows.append(r)
    agg = ROOT / "aggregated"
    csv_path, md_path = agg / f"{name}.csv", agg / f"{name}.md"
    assert not csv_path.exists() and not md_path.exists(), "never overwrite aggregated results"
    with csv_path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    lines = [
        f"# `{name}` — agent cost/latency and MTTR decomposition (completed runs)",
        "",
        f"Source: raw records of {', '.join(f'`{e}`' for e in exps)}; excluded LLM configs: {sorted(excl) or 'none'}. "
        "Values: median [Q1; Q3] (n). tokens_in_total = input + cache write + cache read. "
        "d_detect = t_detect − t_inject; d_localize = t_ranked − t_detect; d_decide = t_remediation_start → first "
        "live action request; d_act = first action request → done; d_check = last action done → t_recovered; "
        "MTTR = t_recovered − t_inject (recovered runs only).",
        "",
        "| Configuration | LLM | n | tool calls | LLM latency, s | input tokens | output tokens | cost, USD | "
        "d_detect, s | d_localize, s | d_decide, s | d_act, s | d_check, s | MTTR, s |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    keys = sorted(
        {(r["configuration"], r["llm"]) for r in rows},
        key=lambda k: ("a b v g full".split().index(k[0]), k[1]),
    )
    for c, m in keys:
        s = [r for r in rows if (r["configuration"], r["llm"]) == (c, m)]
        rec = [r for r in s if r["recovered"]]
        lines.append(
            f"| {c} | {m} | {len(s)} | "
            + " | ".join(
                med([r[k] for r in s], 4 if k == "cost_usd" else 1)
                for k in (
                    "tool_calls",
                    "llm_latency_s",
                    "tokens_in_total",
                    "tokens_out",
                    "cost_usd",
                    "d_detect_s",
                    "d_localize_s",
                    "d_decide_s",
                    "d_act_s",
                )
            )
            + f" | {med([r['d_check_s'] for r in rec])} | {med([r['mttr_s'] for r in rec])} |"
        )
    md_path.write_text("\n".join(lines) + "\n")
    print(md_path)


if __name__ == "__main__":
    main()
