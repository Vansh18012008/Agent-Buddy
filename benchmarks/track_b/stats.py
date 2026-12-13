"""Statistical helpers for Track B repeated-run evaluation (mean, 95% CI, paired t-test)."""

from __future__ import annotations

import math
from typing import Sequence


def mean_ci95(values: Sequence[float]) -> dict[str, float]:
    """Return sample mean, std, and 95% normal/t-approx half-width."""
    n = len(values)
    if n == 0:
        return {"n": 0, "mean": 0.0, "std": 0.0, "ci95": 0.0}
    m = sum(values) / n
    if n == 1:
        return {"n": 1, "mean": round(m, 3), "std": 0.0, "ci95": 0.0}
    var = sum((x - m) ** 2 for x in values) / (n - 1)
    sd = math.sqrt(var)
    # t_0.975 for small n (fallback 1.96 for large n)
    t_crit = {2: 12.706, 3: 4.303, 4: 3.182, 5: 2.776, 6: 2.571, 7: 2.447, 8: 2.365, 9: 2.306, 10: 2.262}.get(n, 1.96)
    ci = t_crit * sd / math.sqrt(n)
    return {"n": n, "mean": round(m, 3), "std": round(sd, 3), "ci95": round(ci, 3)}


def paired_t_stat(a: Sequence[float], b: Sequence[float]) -> dict[str, float]:
    """Compute paired difference mean and t-statistic (a - b)."""
    if len(a) != len(b) or len(a) < 2:
        return {"n": min(len(a), len(b)), "diff_mean": 0.0, "t_stat": 0.0}
    diffs = [x - y for x, y in zip(a, b)]
    n = len(diffs)
    m = sum(diffs) / n
    var = sum((d - m) ** 2 for d in diffs) / (n - 1)
    se = math.sqrt(var / n) if var > 0 else 0.0
    t_stat = m / se if se > 0 else 0.0
    return {"n": n, "diff_mean": round(m, 3), "t_stat": round(t_stat, 3)}
