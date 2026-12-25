#!/usr/bin/env python3
"""Render 300 DPI evaluation charts from results/*.csv (needs matplotlib, numpy)."""
import argparse
import csv
import math
import os
from collections import defaultdict

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
MAIN = ["baseline", "symmetric_delay", "high_jitter", "bursty_loss"]
LABEL = {"baseline": "Baseline", "symmetric_delay": "Symmetric\n50 ms",
         "high_jitter": "High jitter\n40±20 ms", "bursty_loss": "Bursty loss\n5% / 10%",
         "late_drop_stress": "Late-drop stress\n500±40 ms (suppl.)"}
LIMIT = {"baseline": 5, "symmetric_delay": 15, "high_jitter": 25}


def read(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def backend_note(rows):
    names = sorted({r["backend"] for r in rows})
    return "Impairment backend: " + ", ".join(names)


def save(fig, out, name):
    fig.savefig(os.path.join(out, name), dpi=300, bbox_inches="tight")
    plt.close(fig)
    print("wrote", name)


def divergence_plot(raw, out):
    data = [[float(r["execution_divergence_ms"]) for r in raw
             if r["scenario"] == s and r["execution_divergence_ms"]] for s in MAIN]
    fig, ax = plt.subplots(figsize=(8, 4.8))
    ax.boxplot(data, showfliers=False, widths=0.5)
    rng = np.random.default_rng(54)
    for i, values in enumerate(data, 1):
        ax.scatter(i + rng.uniform(-0.16, 0.16, len(values)), values, s=14, alpha=0.6, zorder=3)
    for limit, colour in ((5, "tab:green"), (15, "tab:orange"), (25, "tab:red")):
        ax.axhline(limit, ls="--", lw=1, color=colour, label=f"{limit} ms limit")
    ax.set_yscale("log")
    ax.set_xticks(range(1, len(MAIN) + 1), [LABEL[s] for s in MAIN])
    ax.set_ylabel("TRUE execution divergence (ms, log scale)")
    win = raw[0].get("window", "?")
    ax.set_title(f"Cross-client divergence per coordinated action (W = {win})\n" + backend_note(raw),
             fontsize=10)
    ax.legend(loc="upper left", fontsize=8)
    ax.grid(axis="y", alpha=0.3)
    save(fig, out, "divergence_by_scenario.png")


def convergence_plot(rows, out):
    if not rows:
        return
    t0 = min(int(r["true_us"]) for r in rows)
    series = defaultdict(list)
    for r in rows:
        series[int(r["client_id"])].append(r)
    fig, axes = plt.subplots(3, 1, figsize=(8, 8), sharex=True)
    for cid, items in sorted(series.items()):
        t = [(int(r["true_us"]) - t0) / 1e6 for r in items]
        err = [int(r["offset_error_us"]) / 1000 for r in items]
        skew = float(items[0]["skew_ms"])
        line, = axes[0].plot([0] + t, [skew] + err, lw=1,
                             label=f"Client {cid} (skew {skew:+.0f} ms)")
        axes[1].plot(t, [max(float(r["sigma_rtt_us"]) / 1000, 0.01) for r in items],
                     lw=1, color=line.get_color())
        axes[2].step(t, [int(r["interval_ms"]) + (cid - 2.5) * 6 for r in items], where="post",
                     lw=1, color=line.get_color())
    axes[0].set_yscale("symlog", linthresh=1)
    axes[0].set_ylabel("Clock offset error (ms)")
    axes[0].legend(fontsize=7, ncol=2)
    axes[1].axhline(5, ls="--", color="k", lw=1)
    axes[1].set_yscale("log")
    axes[1].set_ylabel("Rolling σ_RTT (ms)")
    axes[2].set_ylabel("Poll interval (ms)\nURGENT=100, steady=500")
    axes[2].set_xlabel("Time (s)")
    for ax in axes:
        ax.axvspan(3.5, 7.5, color="tab:red", alpha=0.08)
        ax.grid(alpha=0.3)
    axes[0].set_title("Convergence and adaptive cadence (shaded: ≈ 40±20 ms jitter injected)",
                      fontsize=10)
    save(fig, out, "sync_convergence.png")


def miss_plot(raw, out):
    names = [s for s in LABEL if any(r["scenario"] == s for r in raw)]
    total = lambda s, k: sum(int(r[k]) for r in raw if r["scenario"] == s)
    fig, ax = plt.subplots(figsize=(8, 4.5))
    bottom = np.zeros(len(names))
    for key, label, colour in (("executed", "Executed (on time by client clock)", "tab:green"),
                               ("deadline_miss_count", "Deterministic late drop", "tab:red"),
                               ("command_lost", "Command never arrived", "tab:gray")):
        values = np.array([total(s, key) for s in names])
        bars = ax.bar([LABEL[s] for s in names], values, bottom=bottom, label=label, color=colour)
        ax.bar_label(bars, labels=[str(v) if v else "" for v in values], label_type="center",
                     fontsize=8)
        bottom += values
    ax.set_ylabel("Client-actions")
    ax.set_title("Outcome of every dispatched command\n" + backend_note(raw), fontsize=10)
    ax.set_ylim(0, bottom.max() * 1.25)
    ax.legend(fontsize=8, ncol=3, loc="upper center")
    ax.tick_params(axis="x", labelsize=8)
    save(fig, out, "deadline_misses.png")


def estimator_analysis(sync, out, results):
    """Replay recorded high-jitter samples through alternative estimators."""
    streams = defaultdict(list)
    for r in sync:
        if r["scenario"] == "high_jitter":
            streams[(r["run"], r["client_id"])].append(
                (int(r["rtt_us"]), float(r["theta_sample_us"]) + float(r["skew_ms"]) * 1000))
    if not streams:
        return
    estimators = {
        "latest sample": lambda w: w[-1][1],
        "minimum RTT": lambda w: min(w)[1],
        "lowest-RTT half (spec)": lambda w: np.mean([e for _, e in sorted(w)[:math.ceil(len(w) / 2)]]),
        "mean of all": lambda w: np.mean([e for _, e in w]),
    }
    table = []
    for window in (5, 9, 17):
        for name, fn in estimators.items():
            errors = [fn(s[i - window:i]) / 1000 for s in streams.values()
                      for i in range(window, len(s) + 1)]
            if errors:
                table.append({"window": window, "estimator": name, "n": len(errors),
                              "rmse_ms": round(float(np.sqrt(np.mean(np.square(errors)))), 3)})
    with open(os.path.join(results, "estimator_comparison.csv"), "w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(table[0]))
        writer.writeheader()
        writer.writerows(table)
    pairs = [p for s in streams.values() for p in s]
    corr = float(np.corrcoef([p[0] for p in pairs], [abs(p[1]) for p in pairs])[0, 1])
    print(f"corr(RTT, |offset error|) over {len(pairs)} high-jitter samples = {corr:.3f}")
    fig, ax = plt.subplots(figsize=(8, 4))
    windows = sorted({r["window"] for r in table})
    x = np.arange(len(windows))
    for i, name in enumerate(estimators):
        ax.bar(x + (i - 1.5) * 0.2, [next(r["rmse_ms"] for r in table if r["window"] == w
               and r["estimator"] == name) for w in windows], 0.2, label=name)
    ax.set_xticks(x, [f"W = {w}" for w in windows])
    ax.set_ylabel("Offset error RMSE (ms)")
    ax.set_title("Offline replay of high-jitter probes: estimator choice vs window", fontsize=10)
    ax.legend(fontsize=8)
    save(fig, out, "estimator_comparison.png")


def ablation_plot(results, raw, out):
    win = int(raw[0].get("window", 5))
    sets = {win: raw}
    for w in (5, 9, 17):
        if w not in sets:
            sets[w] = read(os.path.join(results, "ablation", f"w{w}", "raw_metrics.csv"))
    sets = dict(sorted(sets.items()))
    data = {w: [float(r["execution_divergence_ms"]) for r in rows
                if r["scenario"] == "high_jitter" and r["execution_divergence_ms"]]
            for w, rows in sets.items() if rows}
    if len(data) < 2:
        return
    fig, ax = plt.subplots(figsize=(6.5, 4))
    ax.boxplot(list(data.values()), whis=(0, 100), widths=0.5)
    ax.set_xticks(range(1, len(data) + 1), [f"W = {w}" for w in data])
    ax.axhline(25, ls="--", color="tab:red", label="25 ms limit")
    ax.set_ylabel("TRUE divergence (ms)")
    ax.set_title("High jitter: window-size ablation (50 actions each)", fontsize=10)
    ax.legend(fontsize=8)
    save(fig, out, "window_ablation.png")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--results", default=os.path.join(HERE, "results"))
    a = p.parse_args()
    out = os.path.join(a.results, "plots")
    os.makedirs(out, exist_ok=True)
    raw = read(os.path.join(a.results, "raw_metrics.csv"))
    if not raw or not read(os.path.join(a.results, "summary_stats.csv")):
        raise SystemExit("run evaluate_netem.py first")
    divergence_plot(raw, out)
    convergence_plot(read(os.path.join(a.results, "convergence_sync.csv")), out)
    miss_plot(raw, out)
    estimator_analysis(read(os.path.join(a.results, "sync_timeseries.csv")), out, a.results)
    ablation_plot(a.results, raw, out)


if __name__ == "__main__":
    main()
