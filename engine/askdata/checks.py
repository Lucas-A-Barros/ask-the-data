"""Two checks that keep answers honest about how much a number can be trusted.

freshness_label: rates such as conversion keep moving for about 90 days after
the period ends, because candidates are still in process. Under 60 days the
number is "directional", from 60 to 90 days it is "firming", after that it is
settled and needs no label. Events (revenue, counts) are final once they
happen and never get a label.

first_instinct_flag: a surprisingly good number is more often a data problem
(a duplicate row, a wrong date) than a real record, so it is flagged for a
check instead of being celebrated.
"""

from datetime import date

DIRECTIONAL_DAYS = 60
SETTLED_DAYS = 90
MIN_HISTORY = 6
LOOKBACK = 12
SPIKE_FACTOR = 1.5


def freshness_label(period_end: date, today: date, freshness: str) -> str | None:
    """'directional', 'firming' or None (settled, or not a maturing metric)."""
    if freshness != "maturing":
        return None
    age = (today - period_end).days
    if age < DIRECTIONAL_DAYS:
        return "directional"
    if age <= SETTLED_DAYS:
        return "firming"
    return None


def first_instinct_flag(value: float, history: list[float]) -> str | None:
    """A warning when value beats the last 12 months' record or is 1.5x their average."""
    if len(history) < MIN_HISTORY:
        return None
    recent = history[-LOOKBACK:]
    record = max(recent)
    mean = sum(recent) / len(recent)
    if value > record:
        return (f"This is above every month of the last {len(recent)} (highest {record:,.0f}): "
                f"check the data first before treating it as a record.")
    if value > SPIKE_FACTOR * mean:
        return (f"This is {value / mean:.1f} times the average of the last {len(recent)} months "
                f"({mean:,.0f}): check the data first before treating it as real.")
    return None
