#!/usr/bin/env python3
"""SYNTHETIC Monte Carlo (not a network measurement): when does RTT filtering help?"""
import math
import random
import statistics


def rmse(model, window, keep_half, trials=40000, seed=54):
    rng, total = random.Random(seed), 0.0
    for _ in range(trials):
        samples = []
        for _ in range(window):
            up, down = model(rng), model(rng)
            samples.append((up + down, (up - down) / 2))
        used = sorted(samples)[:math.ceil(window / 2)] if keep_half else samples
        total += statistics.fmean(e for _, e in used) ** 2
    return math.sqrt(total / trials)


MODELS = {
    "gaussian 40 +/- 20 ms": lambda r: max(0.0, r.gauss(40, 20)),
    "20 ms + 15% spikes of 50-200 ms": lambda r: 20 + r.gauss(0, 1) + (
        r.uniform(50, 200) if r.random() < 0.15 else 0),
}

if __name__ == "__main__":
    print(f"{'delay model':34} {'W':>3} {'lowest-half':>12} {'mean-all':>10}")
    for name, model in MODELS.items():
        for w in (5, 17):
            print(f"{name:34} {w:>3} {rmse(model, w, True):>9.2f} ms {rmse(model, w, False):>7.2f} ms")
