"""Recurring purchases (series.py)."""

from __future__ import annotations

from pathlib import Path

from tenders.series import _same, bidder_totals, detect, fiscal_year, parse_itemwise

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
    cross arms; its own "Total in Figures" equals that figure, so it is the
    line amount: Rs 158.20 a unit."""
    rows = parse_itemwise(Path(__file__).parent / "fixtures" / "comparative_chart_line_amounts.xlsx")
    l1 = next(r for r in rows if r["rank"] == "L1")
    assert l1["bidder"] == "ELECTRON STEELS"
    assert l1["rate_wo_tax"] == 158.2 and round(l1["rate_with_tax"], 2) == 186.68


def test_unit_rates_are_left_alone_when_quantity_is_one():
    rows = parse_itemwise(CHART)
    assert next(r for r in rows if r["rank"] == "L1")["rate_with_tax"] == 7235.10
