"""Statistics for conflict counts, which are Poisson-like counts with an exposure
(the number of road users that passed). No SciPy needed.

Before/after comparisons of a single junction suffer from regression to the
mean (a junction is often treated right after an unusually bad spell) and from
seasonal change. Prefer the comparison with control junctions (ratio of rate
ratios), and use equal-length periods with the same weekday mix.
"""
from __future__ import annotations

import math

Z95 = 1.959963984540054


def poisson_ci(k: int, level_z: float = Z95) -> tuple[float, float]:
    """Approximate 95% CI for a Poisson mean given count k (Byar's method)."""
    if k == 0:
        return 0.0, 3.689            # exact upper bound for k=0
    lo = k * (1 - 1 / (9 * k) - level_z / (3 * math.sqrt(k))) ** 3
    k1 = k + 1
    hi = k1 * (1 - 1 / (9 * k1) + level_z / (3 * math.sqrt(k1))) ** 3
    return max(lo, 0.0), hi


def rate_per_1000(k: int, exposure: float) -> dict:
    if exposure <= 0:
        return {"count": k, "exposure": exposure, "rate": None, "lo": None, "hi": None}
    lo, hi = poisson_ci(k)
    f = 1000.0 / exposure
    return {"count": k, "exposure": exposure, "rate": k * f, "lo": lo * f, "hi": hi * f}


def _binom_logpmf(k, n, p):
    if p <= 0:
        return 0.0 if k == 0 else -math.inf
    if p >= 1:
        return 0.0 if k == n else -math.inf
    return (math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1)
            + k * math.log(p) + (n - k) * math.log1p(-p))


def binom_two_sided_p(k: int, n: int, p: float) -> float:
    """Exact two-sided binomial test (sum of outcomes no more likely than k)."""
    if n == 0:
        return 1.0
    obs = _binom_logpmf(k, n, p)
    tol = 1e-7
    total = 0.0
    for i in range(n + 1):
        lp = _binom_logpmf(i, n, p)
        if lp <= obs + tol:
            total += math.exp(lp)
    return min(1.0, total)


def rate_ratio(k_before: int, e_before: float, k_after: int, e_after: float) -> dict:
    """After/before rate ratio with a 95% CI and an exact conditional p-value.

    RR < 1 means fewer conflicts per road user after the change.
    """
    out = {"before": rate_per_1000(k_before, e_before), "after": rate_per_1000(k_after, e_after)}
    if e_before <= 0 or e_after <= 0 or k_before + k_after == 0:
        out.update(rr=None, lo=None, hi=None, p=None, change_pct=None)
        return out
    # 0.5 continuity correction keeps the ratio finite when a count is zero
    kb, ka = (k_before, k_after) if k_before and k_after else (k_before + 0.5, k_after + 0.5)
    rr = (ka / e_after) / (kb / e_before)
    se = math.sqrt(1 / ka + 1 / kb)
    n = k_before + k_after
    p = binom_two_sided_p(k_after, n, e_after / (e_before + e_after))
    out.update(rr=rr, lo=rr * math.exp(-Z95 * se), hi=rr * math.exp(Z95 * se), p=p,
               change_pct=(rr - 1) * 100)
    return out


def ratio_of_ratios(treated: dict, control: dict) -> dict:
    """Difference-in-differences on the log scale: RR_treated / RR_control.

    Inputs are rate_ratio() results. Removes city-wide trends (season, rain,
    festivals) that affect treated and control junctions alike.
    """
    if treated.get("rr") is None or control.get("rr") is None:
        return {"rr": None, "lo": None, "hi": None, "change_pct": None}
    counts = [treated["before"]["count"], treated["after"]["count"],
              control["before"]["count"], control["after"]["count"]]
    se = math.sqrt(sum(1 / max(c, 0.5) for c in counts))
    rr = treated["rr"] / control["rr"]
    z = math.log(rr) / se
    p = math.erfc(abs(z) / math.sqrt(2))
    return {"rr": rr, "lo": rr * math.exp(-Z95 * se), "hi": rr * math.exp(Z95 * se), "p": p,
            "change_pct": (rr - 1) * 100}
