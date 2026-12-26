from datetime import datetime, timezone
from decimal import Decimal

import pytest

from veriforge.planner import usage as s1


def usage(**changes):
    return dict(dict(prompt_tokens=8192, completion_tokens=1536, total_tokens=9728,
                     prompt_cache_hit_tokens=0, prompt_cache_miss_tokens=8192), **changes)


def test_conservative_two_slot_ceiling():
    r = s1.reservation()
    assert r["prompt_tokens"] == 8192 and r["completion_tokens"] == 1536
    assert Decimal(r["peak_usd"]) * 2 == Decimal("0.0086016") < Decimal("0.01")
    facts = s1.measure(usage())
    assert facts["known"] and not facts["overrun"]
    assert facts["peak_usd"] == r["peak_usd"] and facts["off_peak_usd"] == "0.0021504"
    assert facts["calculated_usd"] is facts["invoice_usd"] is None


def test_cache_reconciliation_does_not_double_charge_subtotals():
    measured = s1.measure(usage(prompt_cache_hit_tokens=8192, prompt_cache_miss_tokens=0,
                                prompt_tokens_details={"cached_tokens": 8192},
                                completion_tokens_details={"reasoning_tokens": 7}))
    assert measured["known"]
    assert Decimal(measured["peak_usd"]) == Decimal("0.001892352")
    assert Decimal(measured["off_peak_usd"]) == Decimal("0.000946176")


@pytest.mark.parametrize("change", [
    {"prompt_tokens": False}, {"total_tokens": 0}, {"completion_tokens": 1536.0},
    {"prompt_cache_hit_tokens": None}, {"prompt_cache_miss_tokens": 8193}, {"prompt_cache_hit_tokens": -1},
    {"prompt_tokens_details": {"cached_tokens": 1}}, {"prompt_tokens_details": {"cached_tokens": False}},
    {"completion_tokens_details": {"reasoning_tokens": 1700}}, {"completion_tokens_details": []},
])
def test_contradictions_never_quoted(change):
    for obj in (usage(**change), None, {}, []):
        facts = s1.measure(obj)
        assert not facts["known"] and facts["peak_usd"] is facts["off_peak_usd"] is None


@pytest.mark.parametrize("change", [
    {"completion_tokens": 1537, "total_tokens": 9729},
    {"prompt_tokens": 8193, "prompt_cache_hit_tokens": 1, "total_tokens": 9729},
])
def test_overrun_keeps_accounting(change):
    facts = s1.measure(usage(**change))
    assert facts["known"] and facts["overrun"] and facts["peak_usd"]


@pytest.mark.parametrize("hour,peak", [(0, False), (1, True), (3, True), (4, False), (5, False),
                                        (6, True), (9, True), (10, False), (23, False)])
def test_tariff_is_utc_and_unknown_holiday_never_asserts_invoice(hour, peak):
    monday = int(datetime(2026, 12, 28, hour, tzinfo=timezone.utc).timestamp())
    assert s1.period(monday, chinese_holiday=True) == "off_peak"
    assert s1.period(monday - 86400) == "off_peak"
    assert s1.period(monday, chinese_holiday=False) == ("peak" if peak else "off_peak")
    facts = s1.measure(usage(), monday)
    assert facts["period"] == ("holiday_unverified" if peak else "off_peak")
    assert facts["calculated_usd"] == (None if peak else facts["off_peak_usd"])
    assert facts["invoice_usd"] is None
