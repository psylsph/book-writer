"""
Small, deterministic statistics helpers for the evaluation harnesses.

An eval tool reports a point estimate from a handful of chapters or runs; a
difference of one case then looks like a finding. A percentile bootstrap puts
a range around it: resample the observed outcomes, take the 2.5th and 97.5th
percentiles of the means. This is the method EQ-bench's longform benchmark
uses for its confidence intervals (see CREDITS.md).

Pure and seeded: the same values always print the same interval, so a test can
assert one. That matters more than the extra randomness a fresh seed would buy
at these sample sizes.
"""

import random


def bootstrap_ci(values, n_resamples=500, confidence=0.95, seed=12345):
    """(low, high) percentile bootstrap interval for the mean of `values`.

    Returns None for an empty input. The interval is rounded to three decimals
    and clamped to the observed range (a rate cannot go below 0 or above 1).
    """
    values = [float(v) for v in values]
    if not values:
        return None
    rng = random.Random(seed)
    means = []
    for _ in range(n_resamples):
        total = sum(values[rng.randrange(len(values))] for _ in values)
        means.append(total / len(values))
    means.sort()
    alpha = (1.0 - confidence) / 2.0
    low = means[int(alpha * len(means))]
    high = means[min(len(means) - 1, int((1.0 - alpha) * len(means)))]
    return round(low, 3), round(high, 3)


def rate_ci(flags, **kwargs):
    """A bootstrap interval for a 0/1 rate, as a printable 'low-high' string
    (or '-' when there is nothing to resample)."""
    interval = bootstrap_ci([1.0 if flag else 0.0 for flag in flags], **kwargs)
    if interval is None:
        return "-"
    return f"{interval[0]:.2f}-{interval[1]:.2f}"
