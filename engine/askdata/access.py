"""Who may see what.

Today everyone sees everything. This function is the single place that decides,
and every tool calls it, so restricting a metric later is a change here only.
"""


def can_see(user: str, metric: str) -> bool:
    return True
