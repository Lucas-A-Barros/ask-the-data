from askdata.access import can_see


def test_everyone_sees_everything_for_now():
    assert can_see("U123", "revenue") is True
