"""Group 08 S1. Frozen Flash quote, separate from any provider invoice."""
from datetime import datetime, timezone


TARIFF = "deepseek-flash-2026-12-27-usd-v1"
INPUT_LIMIT = 8192
OUTPUT_LIMIT = 1536
CALLS = 2
CEILING_NANO_USD = 10_000_000
# USD per million tokens 0.006 / 0.30 / 1.20, half off-peak.
PEAK_NANO_USD = (6, 300, 1200)
RESERVED = INPUT_LIMIT * PEAK_NANO_USD[1] + OUTPUT_LIMIT * PEAK_NANO_USD[2]
COUNTERS = ("prompt_tokens", "completion_tokens", "total_tokens",
            "prompt_cache_hit_tokens", "prompt_cache_miss_tokens")


def _dollars(nano: int) -> str:
    dollars, fraction = divmod(nano, 10**9)
    return f"{dollars}." + (f"{fraction:09d}".rstrip("0") or "0")


def reservation() -> dict:
    if CALLS * RESERVED > CEILING_NANO_USD:
        raise ValueError("spending_ceiling")
    return dict(prompt_tokens=INPUT_LIMIT, completion_tokens=OUTPUT_LIMIT,
                peak_usd=_dollars(RESERVED), tariff=TARIFF)


def period(created: int, *, chinese_holiday: bool | None = None) -> str:
    """Provider creation UTC, with no guess about statutory holiday exceptions."""
    if type(created) is not int or not 0 < created <= 2**32:
        return "unknown"
    dt = datetime.fromtimestamp(created, timezone.utc)
    if (dt.weekday() >= 5 or not (1 <= dt.hour < 4 or 6 <= dt.hour < 10)
            or chinese_holiday is True):
        return "off_peak"
    return "peak" if chinese_holiday is False else "holiday_unverified"


def measure(usage: object, created: int | None = None, *, chinese_holiday: bool | None = None,
            has_output: bool = False) -> dict:
    """Require reconciled counters even when the typed proposal is rejected."""
    result = dict.fromkeys(COUNTERS)
    result.update(known=False, overrun=False, tariff=TARIFF, invoice_usd=None,
                  time_basis="provider_created_utc", period=period(created, chinese_holiday=chinese_holiday),
                  peak_usd=None, off_peak_usd=None, calculated_usd=None)
    if type(usage) is not dict:
        return result
    for name in COUNTERS:
        n = usage.get(name)
        if type(n) is not int or not 0 <= n <= 2**32 - 1:
            return result
        result[name] = n
    prompt, completion, total, hits, misses = (result[k] for k in COUNTERS)
    if (prompt == 0 or prompt != hits + misses or total != prompt + completion
            or (has_output and completion == 0)):
        return result
    for key, name, limit in (("prompt_tokens_details", "cached_tokens", hits),
                             ("completion_tokens_details", "reasoning_tokens", completion)):
        if key not in usage:
            continue
        details = usage[key]
        if type(details) is not dict:
            return result
        if name in details:
            n = details[name]
            if type(n) is not int or not 0 <= n <= limit or (name == "cached_tokens" and n != hits):
                return result
    peak = sum(n * rate for n, rate in zip((hits, misses, completion), PEAK_NANO_USD))
    result.update(known=True, overrun=prompt > INPUT_LIMIT or completion > OUTPUT_LIMIT,
                  peak_usd=_dollars(peak), off_peak_usd=_dollars(peak // 2))
    if result["period"] in ("peak", "off_peak"):
        result["calculated_usd"] = result[result["period"] + "_usd"]
    return result
