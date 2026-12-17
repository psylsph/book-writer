"""Bootstrap intervals used by the evaluation harnesses."""

from tools.eval_stats import bootstrap_ci, rate_ci


def test_a_rate_interval_stays_inside_zero_and_one():
    low, high = bootstrap_ci([1, 1, 0, 1])
    assert 0.0 <= low <= high <= 1.0
    assert low < 1.0 and high > 0.0


def test_the_interval_is_deterministic():
    values = [0, 1, 1, 0, 1, 0, 1]
    assert bootstrap_ci(values) == bootstrap_ci(values)


def test_a_unanimous_sample_stays_at_its_value():
    assert bootstrap_ci([1, 1, 1, 1], n_resamples=200) == (1.0, 1.0)


def test_empty_input_has_no_interval():
    assert bootstrap_ci([]) is None
    assert rate_ci([]) == "-"


def test_rate_ci_is_a_printable_range():
    low, high = rate_ci([True, False, True, True]).split("-")
    assert 0 <= float(low) <= float(high) <= 1
