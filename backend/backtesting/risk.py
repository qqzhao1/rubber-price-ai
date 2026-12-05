"""Delayed-feedback interval calibration on stored, out-of-sample forecasts."""

import heapq
import math

import numpy as np
import pandas as pd


def adaptive_intervals(history, future, vol):
    past = history.sort_values("origin")
    future = future.assign(actual_index=np.nan)
    all_rows = pd.concat([past, future], ignore_index=True)
    output = []
    for _, group in all_rows.groupby(["horizon_days", "model"], sort=False):
        errors, pending, rows = [], [], []
        alpha = .20
        for row in group.sort_values("origin").to_dict("records"):
            origin = row["origin"]
            sigma = max(float(vol.at[origin]), .005)
            while pending and pending[0][0] <= origin:
                _, _, score, missed = heapq.heappop(pending)
                errors.append(score)
                if missed is not None:
                    alpha = float(np.clip(alpha + .04 * (.2 - missed), .03, .35))
            known = errors[-52:]
            lower = upper = np.nan
            if len(known) >= 26:
                rank = min(len(known), math.ceil((len(known) + 1) * (1 - alpha)))
                radius = np.partition(known, rank - 1)[rank - 1] * sigma
                lower = row["prediction"] * np.exp(-radius)
                upper = row["prediction"] * np.exp(radius)
            actual = row["actual_index"]
            if pd.notna(actual):
                score = abs(np.log(actual / row["prediction"])) / sigma
                missed = int(not lower <= actual <= upper) if pd.notna(lower) else None
                heapq.heappush(pending, (row["due"], len(rows), score, missed))
            rows.append(dict(row, risk_lo=lower, risk_hi=upper, adaptive_alpha=alpha,
                             adaptive_n=len(known)))
        output.extend(rows)
    return pd.DataFrame(output)


def risk_scores(data):
    rows = []
    for (h, model), group in data.groupby(["horizon_days", "model"]):
        sample = group.dropna(subset=["p10", "p90", "risk_lo", "risk_hi"])
        target = sample["actual_index"]
        for method, (left, right) in {"empirical": ("p10", "p90"),
                                      "adaptive": ("risk_lo", "risk_hi")}.items():
            lower, upper = sample[left], sample[right]
            width = upper - lower
            penalty = 10 * ((lower - target).clip(lower=0) + (target - upper).clip(lower=0))
            rows.append({"horizon_days": h, "model": model, "method": method,
                         "n": len(sample), "coverage_pct": 100 * target.between(lower, upper).mean(),
                         "width_pct": 100 * (width / sample["origin_index"]).mean(),
                         "interval_score": (width + penalty).mean()})
    return pd.DataFrame(rows)
