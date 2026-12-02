"""Offline replay of the SLO gate on recorded incidents and on a detector-calibration window (ADR-019).

Reads the latest `results/raw/stand/detector-calibration-*.json` and every completed record of
`results/raw/prelim-localizer-v2/`, re-queries the frontend p99 / error series from Prometheus for the
same windows and reports, per baseline rule, the false triggers on the clean window and the detection
latency on the incidents. Run from app/ with ../.env loaded: `uv run python infra/scripts/gate_replay.py`.
"""

from __future__ import annotations

import base64
import datetime as dt
import glob
import json
import os
import statistics as st
import urllib.parse
import urllib.request

PROM = os.environ["PROMETHEUS_URL"]
AUTH = base64.b64encode(f"{os.environ['INGRESS_USER']}:{os.environ['INGRESS_PASSWORD']}".encode()).decode()
Q99 = (
    "histogram_quantile(0.99, sum by (le) (rate(traces_span_metrics_duration_milliseconds_bucket"
    '{span_kind="SPAN_KIND_SERVER",service_name="frontend"}[2m])))'
)
QERR = (
    'sum(rate(traces_span_metrics_calls_total{span_kind="SPAN_KIND_SERVER",service_name="frontend",'
    'status_code="STATUS_CODE_ERROR"}[2m])) / sum(rate(traces_span_metrics_calls_total'
    '{span_kind="SPAN_KIND_SERVER",service_name="frontend"}[2m]))'
)
RULES: dict[str, tuple[str, float]] = {
    "median x1.2": ("median", 1.2),
    "p90 x1.2": ("p90", 1.2),
    "p95 x1.2": ("p95", 1.2),
    "p90 x1.5": ("p90", 1.5),
}


def series(query: str, start: dt.datetime, end: dt.datetime) -> list[tuple[int, float]]:
    params = {"query": query, "start": int(start.timestamp()), "end": int(end.timestamp()), "step": 15}
    url = PROM + "/api/v1/query_range?" + urllib.parse.urlencode(params)
    # S310: the URL is the operator's own Prometheus from .env, not user input.
    req = urllib.request.Request(url, headers={"Authorization": "Basic " + AUTH})  # noqa: S310
    with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310
        result = json.load(resp)["data"]["result"]
    values = result[0]["values"] if result else []
    return [(int(t), float(v)) for t, v in values if v not in ("NaN", "+Inf")]


def pct(values: list[float], p: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(p / 100 * (len(ordered) - 1)))] if ordered else float("nan")


def base(values: list[float], kind: str) -> float:
    if kind == "median":
        return st.median(values)
    return pct(values, 90 if kind == "p90" else 95)


def first_confirm(
    p99s: list[tuple[int, float]],
    errs: list[tuple[int, float]],
    thr: float,
    consec: int = 3,
    err_thr: float = 0.01,
) -> int | None:
    err_at = dict(errs)
    streak = 0
    for t, p in p99s:
        streak = streak + 1 if (p > thr or err_at.get(t, 0.0) >= err_thr) else 0
        if streak >= consec:
            return t
    return None


def iso(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def replay_calibration() -> None:
    cal = json.load(open(sorted(glob.glob("../results/raw/stand/detector-calibration-*.json"))[-1]))
    t0 = iso(cal["t_start"])
    pre = [v for _, v in series(Q99, t0 - dt.timedelta(minutes=5), t0)]
    run = series(Q99, t0, t0 + dt.timedelta(minutes=cal["minutes"]))
    print(
        f"CALIBRATION: measured baseline {cal['baseline_p99_ms']:.1f} ms | pre-window median/p90/p95:",
        f"{st.median(pre):.1f} {pct(pre, 90):.1f} {pct(pre, 95):.1f}",
    )
    for name, (kind, factor) in RULES.items():
        thr = factor * base(pre, kind)
        streak = triggers = 0
        for _, p in run:
            streak = streak + 1 if p > thr else 0
            if streak >= 3:
                triggers += 1
                streak = 0
        share = sum(p > thr for _, p in run) / len(run)
        line = f"  {name:12s} thr={thr:6.1f} ms  false triggers in {cal['minutes']} min: {triggers}"
        print(f"{line}  share>thr: {share:.2f}")


def replay_incidents(experiment: str = "prelim-localizer-v2") -> None:
    print(f"\nINCIDENTS {experiment} (detection latency s under each rule; '-' = not within 300 s):")
    for path in sorted(glob.glob(f"../results/raw/{experiment}/*.json")):
        r = json.load(open(path))
        if r["outcome"]["status"] != "completed" or not r.get("ground_truth"):
            continue
        ti = iso(r["ground_truth"]["t_inject"])
        b = r["baseline"]
        pre = [v for _, v in series(Q99, iso(b["t_from"]), iso(b["t_to"]))]
        post = series(Q99, ti, ti + dt.timedelta(seconds=300))
        perr = series(QERR, ti, ti + dt.timedelta(seconds=300))
        det = r.get("detection")
        out = [r["scenario"]["id"][:34], f"rec={det['latency_s']:.0f}" if det else "rec=-"]
        for name, (kind, factor) in RULES.items():
            t = first_confirm(post, perr, factor * base(pre, kind))
            out.append(f"{name}={t - int(ti.timestamp()):.0f}" if t else f"{name}=-")
        print("  ".join(out))


if __name__ == "__main__":
    replay_calibration()
    replay_incidents()
