"""Score matched endpoint predictions and strictly matured forecast distributions."""

import numpy as np
import pandas as pd


PROBS = ("p_down", "p_flat", "p_up")
QUANTILES = {"p10": .1, "p30": .3, "p50": .5, "p70": .7, "p90": .9}
KEYS = ["scope", "horizon_days", "model"]


def direction(ratio):
    return np.select((ratio < .99, ratio > 1.01), (0, 2), default=1)


def distributions(predictions):
    out = []
    for _, group in predictions.groupby(KEYS, sort=False):
        group = group.sort_values("origin")
        for r in group.to_dict("records"):
            mature = group.loc[group["origin"].lt(r["origin"]) & group["due"].le(r["origin"])].tail(52)
            r["calibration_n"] = len(mature)
            if len(mature) >= 26:
                sample = r["prediction"] * mature["actual"] / mature["prediction"]
                r.update(zip(QUANTILES, np.quantile(sample, list(QUANTILES.values()))))
                r.update(zip(PROBS, np.bincount(direction(sample / r["origin_index"]), minlength=3) / len(sample)))
            out.append(r)
    return pd.DataFrame(out)


def greedy_nonoverlap(rows):
    origins = []
    for r in rows[["origin", "due"]].drop_duplicates().sort_values("origin").itertuples(index=False):
        if not origins or r.origin >= next_origin:
            origins.append(r.origin)
            next_origin = r.due
    return rows.loc[rows["origin"].isin(origins)]


def classification(group):
    actual = direction(group["actual"] / group["origin_index"])
    estimate = direction(group["prediction"] / group["origin_index"])
    matrix = np.zeros((3, 3), dtype=int)
    np.add.at(matrix, (actual, estimate), 1)
    diagonal = np.diag(matrix)
    true_count, predicted_count = matrix.sum(axis=1), matrix.sum(axis=0)
    active = true_count > 0
    present = (true_count + predicted_count) > 0
    up = 100 * diagonal[2] / true_count[2] if true_count[2] else np.nan
    return {"direction_pct": 100 * (actual == estimate).mean(),
            "balanced_accuracy_pct": (100 * diagonal[active] / true_count[active]).mean(),
            "macro_f1": (2 * diagonal[present] / (true_count + predicted_count)[present]).mean(),
            "up_recall_pct": up, "up_miss_pct": 100 - up, "actual_up_count": int(true_count[2])}


def prob_metrics(group):
    if not set(QUANTILES).issubset(group) or (group := group.dropna(subset=["p10", "p90", *PROBS])).empty:
        return {"interval_n": 0}
    actual, lo, hi = group["actual"], group["p10"], group["p90"]
    width = hi - lo
    classes = direction(actual / group["origin_index"])
    return {"interval_n": len(group), "coverage_pct": 100 * actual.between(lo, hi).mean(),
            "width_index": width.mean(),
            "interval_score": (width + 10 * ((lo - actual).clip(lower=0) + (actual - hi).clip(lower=0))).mean(),
            "brier_3class": np.mean(np.sum((group[list(PROBS)].to_numpy() - np.eye(3)[classes]) ** 2, axis=1)),
            **{f"pinball_{key}": np.maximum(q * (actual - group[key]), (q - 1) * (actual - group[key])).mean()
               for key, q in QUANTILES.items()}}


def score(predictions):
    keep = predictions.loc[predictions["origin"].dt.year.isin((2025, 2026))].copy()
    keep["year"] = keep["origin"].dt.year
    records = []
    slices = ["scope", "horizon_days", "year"]
    for labels, group in keep.groupby(slices):
        checks = group.groupby("model")["origin"].agg(lambda x: tuple(sorted(x)))
        if checks.nunique() != 1:
            raise ValueError(f"Nonmatching origins in {labels}")
        baseline = group.loc[group["model"].eq("Naive")]
        base_mae = (baseline["prediction"] - baseline["actual"]).abs().mean()
        own = group.loc[group["model"].eq("E01")]
        own_mae = (own["prediction"] - own["actual"]).abs().mean()
        common = dict(zip(slices, labels))
        for name, samples in group.groupby("model"):
            error = samples["prediction"] - samples["actual"]
            sub = greedy_nonoverlap(samples)
            records.append({**common, "model": name, "n": len(samples), "nonoverlap_n": len(sub),
                            "nonoverlap_mae": (sub["prediction"] - sub["actual"]).abs().mean(),
                            "mae": error.abs().mean(), "rmse": np.sqrt((error ** 2).mean()),
                            "mase": (error.abs() / samples["mase_scale"]).mean(),
                            "mape_pct": 100 * (error.abs() / samples["actual"]).mean(),
                            "bias": error.mean(), "train_n_min": samples["n_train"].min(),
                            "train_n_median": samples["n_train"].median(), "train_n_max": samples["n_train"].max(),
                            "skill_naive_pct": 100 * (1 - error.abs().mean() / base_mae),
                            "skill_nr_only_pct": 100 * (1 - error.abs().mean() / own_mae),
                            **classification(samples), **prob_metrics(samples)})
    return pd.DataFrame(records)
