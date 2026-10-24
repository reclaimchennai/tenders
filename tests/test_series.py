"""Recurring purchases (series.py)."""

from __future__ import annotations

from pathlib import Path

from tenders.series import _TOTAL_ROW, _same, _unit_rates, bidder_totals, detect, fiscal_year, parse_itemwise

CHART = Path(__file__).parent / "fixtures" / "comparative_chart_itemwise.xlsx"


def test_itemwise_rates_are_read_per_item_and_bidder():
    """The 2026-27 bicycle chart has no BOQ Summary sheet; the item-wise
    sheet still gives every rate."""
    rows = parse_itemwise(CHART)
    boy = [r for r in rows if r["item_code"] == "item1"]
    assert len(rows) == 6 and len(boy) == 3
    l1 = next(r for r in boy if r["rank"] == "L1")
    assert l1["bidder"] == "Hero cycles Limited"
    assert l1["rate_wo_tax"] == 6820.0 and l1["rate_with_tax"] == 7235.10
    assert "Helmet and Water Bottle" in l1["item"]


def test_bidder_totals_rank_full_quotes():
    ranked = bidder_totals(parse_itemwise(CHART))
    assert ranked[0]["bidder"] == "Hero cycles Limited" and ranked[0]["rank"] == "L1"
    assert ranked[0]["value_num"] == 14711.70


def test_the_year_a_purchase_is_for():
    assert fiscal_year("03/2023-24", "Procurement of Boys and Girls Bicycles for the year 2024-25",
                       "2024-03-11T18:35:00") == 2024
    assert fiscal_year("Supply of tape", None, "2026-02-01T10:00:00") == 2025
    assert fiscal_year("Supply of tape", None, "2026-05-01T10:00:00") == 2026


def test_series_are_seeded_not_chained():
    """A like B and B like C must not make A and C one series."""
    rows = []
    for y in (2021, 2022, 2023):
        rows.append((f"A{y}", "Org", "Supply of bleaching powder grade one", None, f"{y}-06-01T00:00:00"))
    for y in (2021, 2022, 2023):
        rows.append((f"B{y}", "Org", "Supply of powder coated street poles", None, f"{y}-06-01T00:00:00"))
    found = detect(rows)
    assert len(found) == 2
    assert {len(s["members"]) for s in found} == {3}


def test_formatting_alone_is_not_a_change():
    assert _same("GIRL BICYCLE (ONE)", "GIRL BICYCLE ( ONE)")
    assert _same("Fixed-rate", "Fixed Rate Contract")
    assert not _same("BOY BICYCLE (ONE)", "One Boy Modern Bicycle along with Helmet and Water Bottle")


def test_older_charts_are_read_from_the_boq_sheet():
    """Charts before the item-wise sheet existed: one Rate/Amount column pair
    per bidder. 2025_TNCSF_541597_1: five bidders on 70 inter-carrier slats,
    L1 Rs 568 each (Rs 39,760 in the chart's own summary)."""
    rows = parse_itemwise(Path(__file__).parent / "fixtures" / "comparative_chart_boq_only.xlsx")
    assert len(rows) == 5
    l1 = next(r for r in rows if r["rank"] == "L1")
    assert l1["bidder"] == "M/s. N.V. KALIA STEEL INDUSTRIES"
    assert l1["rate_with_tax"] == 568.0 and l1["qty"] == 70.0 and l1["bid_number"] == "1288479"


def test_line_amounts_under_a_rate_heading_become_unit_rates():
    """2025_EB_634898_1 prints Rs 1,42,380 under "Rate Without Tax" for 900
    cross arms. One item, so the bid amount cannot tell; the estimate can:
    EMD Rs 1,820 bounds it at Rs 1,82,000, which the figure is near and
    900 times it is not. So it is the line amount: Rs 158.20 a unit."""
    rows = parse_itemwise(Path(__file__).parent / "fixtures" / "comparative_chart_line_amounts.xlsx",
                          estimate=182000)
    l1 = next(r for r in rows if r["rank"] == "L1")
    assert l1["bidder"] == "ELECTRON STEELS"
    assert l1["rate_wo_tax"] == 158.2 and round(l1["rate_with_tax"], 2) == 186.68


def test_unit_rates_are_left_alone_when_quantity_is_one():
    rows = parse_itemwise(CHART)
    assert next(r for r in rows if r["rank"] == "L1")["rate_with_tax"] == 7235.10


def _one_item(v, qty=2000.0):
    return [{"item_code": "1", "item": "LT Three phase Angle X arm", "qty": qty, "unit": "Nos",
             "bid_number": "9", "bidder": "A", "rate_wo_tax": round(v / 1.18, 2), "tax": None,
             "rate_with_tax": v, "rank": "L1"}]


def test_one_item_rate_is_kept_when_the_estimate_says_rate():
    """2024_EB_512986_1: Rs 552.24 for each of 2,000 arms, and the portal's
    bid amount is also Rs 552.24. EMD Rs 11,000 bounds the tender at
    Rs 11 lakh, which 2,000 x 552.24 matches: a rate, left alone (it was
    once divided to Rs 0.28)."""
    rows = _one_item(552.24)
    assert not _unit_rates(rows, {"9": 552.24}, 1100000)
    assert rows[0]["rate_with_tax"] == 552.24


def test_one_item_is_left_alone_without_an_estimate():
    rows = _one_item(168008.4, qty=900.0)
    assert not _unit_rates(rows, {"9": 168008.4}, None)


def test_amount_under_with_tax_beside_a_rate_is_divided_back():
    """2023_EB_402766_1: Rs 487.34 without tax, Rs 19,49,360 "with tax"
    for 4,000 stay sets."""
    rows = [{"item_code": "1", "item": "Stay Set Complete", "qty": 4000.0, "unit": "Sets",
             "bid_number": "9", "bidder": "A", "rate_wo_tax": 487.34, "tax": None,
             "rate_with_tax": 1949360.0, "rank": "L1"}]
    _unit_rates(rows, {}, None)
    assert rows[0]["rate_with_tax"] == 487.34 and rows[0]["tax"] == 0


def test_total_rows_are_not_items():
    assert _TOTAL_ROW.match("TOTAL QUANTITY") and _TOTAL_ROW.match("Grand Total")
    assert not _TOTAL_ROW.match("Totalizer meter")


def test_one_quote_per_bidder_across_items_is_decided_by_the_estimate():
    """2024_EB_467753_1: two items, each bidder quoting one; the portal's bid
    amounts (Rs 164.49, Rs 447) are rates, which a sum test reads as
    amounts. The estimate (Rs 16.65 lakh) says rates; left alone."""
    rows = _one_item(164.49, qty=5000.0) + [dict(_one_item(447.0, qty=1800.0)[0], item_code="2", bid_number="8", bidder="B")]
    assert not _unit_rates(rows, {"9": 164.49, "8": 447.0}, 1665000)
    assert rows[0]["rate_with_tax"] == 164.49


def test_supply_of_does_not_split_an_item():
    from tenders.series import _desc_key
    assert _desc_key("Supply of LT Single Phase Angle Cross Arm") == _desc_key("LT Single Phase Angle  Cross arm")
