from datetime import date, timedelta

from askdata.checks import first_instinct_flag, freshness_label

TODAY = date(2026, 11, 28)
HISTORY = [100, 110, 90, 105, 95, 100, 102, 98, 101, 99, 103, 97]


def test_freshness_boundaries():
    assert freshness_label(TODAY - timedelta(days=59), TODAY, "maturing") == "directional"
    assert freshness_label(TODAY - timedelta(days=60), TODAY, "maturing") == "firming"
    assert freshness_label(TODAY - timedelta(days=90), TODAY, "maturing") == "firming"
    assert freshness_label(TODAY - timedelta(days=91), TODAY, "maturing") is None


def test_events_never_get_a_freshness_label():
    # revenue and counts are final once they happen; only rates keep maturing
    assert freshness_label(TODAY, TODAY, "event") is None


def test_a_period_ending_in_the_future_is_directional():
    assert freshness_label(TODAY + timedelta(days=3), TODAY, "maturing") == "directional"


def test_first_instinct_flags_a_record():
    assert first_instinct_flag(111, HISTORY) is not None  # above the 12-month maximum


def test_first_instinct_flags_a_spike_over_one_and_a_half_times_the_mean():
    # One big past month makes the record 400, but the mean is 125: 200 is not a
    # record, yet it is 1.6 times a normal month, so it is still flagged.
    history = [100] * 11 + [400]
    assert first_instinct_flag(200, history) is not None
    assert first_instinct_flag(180, history) is None  # 1.44 times the mean


def test_a_normal_value_is_not_flagged():
    assert first_instinct_flag(105, HISTORY) is None


def test_too_little_history_is_never_flagged():
    assert first_instinct_flag(500, [100, 100]) is None


def test_only_the_last_twelve_months_count():
    old_record = [1000] + HISTORY  # 13 points: the 1000 is older than 12 months
    assert first_instinct_flag(111, old_record) is not None


def test_the_flag_tells_people_to_check_the_data():
    assert "check the data first" in first_instinct_flag(200, HISTORY)
