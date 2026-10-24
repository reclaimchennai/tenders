"""Checks against the Act and Rules (statutory.py)."""

from __future__ import annotations

from tenders.statutory import checks


def _t(**kw):
    t = {"published_date": "2026-10-10T18:55:00", "closing_date": "2026-10-17T10:00:00",
         "tender_value_num": None, "tender_category": "Goods", "title": "cake"}
    t.update(kw)
    return t


def ids(found):
    return [f["id"] for f in found]


def test_rule20_bounds_an_unpublished_value_from_the_deposit():
    """2026_TCSC_712979_1: value NA, EMD Rs 9,27,685, 6.6 days."""
    f = checks(_t(), {"EMD Amount in ₹": "9,27,685"})
    r = next(x for x in f if x["id"] == "rule20")
    assert r["need"] == 15 and r["days"] == 6.6 and r["basis"] == "emd"
    assert "100 times its earnest money deposit" in r["detail"]


def test_rule20_leaves_low_value_tenders_out():
    """Section 16(d) and Rule 33: under Rs 25 lakh for goods since Dec 2022."""
    assert "rule20" not in ids(checks(_t(tender_value_num=20e5), {}))
    assert "rule20" in ids(checks(_t(tender_value_num=30e5), {}))
    # Construction's threshold is Rs 50 lakh.
    assert "rule20" not in ids(checks(_t(tender_value_num=40e5, tender_category="Works"), {}))


def test_rule20_uses_the_limit_in_force_on_the_day():
    """Rs 2 crore until 20 January 2023, Rs 10 crore after: a Rs 5 crore
    tender needed 30 days in 2022 and 15 in 2024."""
    old = checks(_t(published_date="2022-06-01T10:00:00", closing_date="2022-06-21T10:00:00",
                    tender_value_num=5e7), {})
    new = checks(_t(published_date="2024-06-01T10:00:00", closing_date="2024-06-21T10:00:00",
                    tender_value_num=5e7), {})
    assert next(x for x in old if x["id"] == "rule20")["need"] == 30
    assert "rule20" not in ids(new)


def test_a_deposit_bound_never_demands_thirty_days():
    """100 x EMD is a floor on the value, so it can establish the 15-day
    minimum but not the 30-day one."""
    f = checks(_t(closing_date="2026-11-02T10:00:00"), {"EMD Amount in ₹": "20,00,000"})
    assert "rule20" not in ids(f)


def test_ties_are_exact_even_for_prices_under_a_rupee():
    bids = [{"bidder": "A", "value_num": 0.24}, {"bidder": "B", "value_num": 0.24},
            {"bidder": "C", "value_num": 0.27}, {"bidder": "D", "value_num": 0.28}]
    tie = next(x for x in checks(_t(), {}, bids=bids) if x["id"] == "sec10_5")
    assert tie["title"].startswith("2 bidders")
    assert "Rs 0" not in tie["detail"]


def test_bid_validity_under_ninety_days_is_a_note():
    f = checks(_t(), {"Bid Validity(Days)": "30"})
    assert next(x for x in f if x["id"] == "rule14_2")["kind"] == "note"
    assert "rule14_2" not in ids(checks(_t(), {"Bid Validity(Days)": "120"}))
