"""GePNIC BoQ templates read as a reader sees them in Excel (sheets.py): no
enable-macros placeholder, no validation schema row, none of the template's
sample bill, and the real bill kept, in the viewer and in extracted text."""
from pathlib import Path

import pytest

from tenders.extract_text import _extract_xls
from tenders.sheets import _choose, _trim, is_placeholder
from tenders.web.docview import build_preview

FX = Path(__file__).parent / "fixtures"
# Two template versions: the type row is visible in the item-rate one and
# hidden in the percentage one, which is what the first fix missed.
CASES = [("gepnic_boq_item_rate.xls", "Cleaning and clearing", "47247"),
         ("gepnic_boq_percentage.xls", "Engaging for Mazdoor I class", "1660404.4")]
NOISE = ["Please Enable Macros", "NUMBER #", "TEXT #", "sluice plates", "item5"]


@pytest.mark.parametrize("name,item,figure", CASES)
def test_viewer_shows_the_bill_and_nothing_of_the_template(name, item, figure):
    view = build_preview(FX / name, "BOQ.xls")
    assert [s["name"] for s in view["sheets"]] == ["BoQ1"]
    cells = [c for s in view["sheets"] for r in [s["header"], *s["rows"]] for c in r]
    assert any(item in c for c in cells) and figure in cells
    assert not [c for c in cells if any(n in c for n in NOISE)]


@pytest.mark.parametrize("name,item,figure", CASES)
def test_extracted_text_matches_the_viewer(name, item, figure):
    text, method = _extract_xls(FX / name)
    assert method == "xls" and item in text and figure in text
    assert not [n for n in NOISE if n in text]


def test_sheet_rules():
    assert is_placeholder(["", "Please Enable Macros to View BoQ information"])
    assert not is_placeholder(["Enable macros", "Item", "Qty", "Rate"])
    bill = {"hidden": True, "rows": [["Item", "Qty"]]}
    notice = {"hidden": False, "rows": [["Please Enable Macros to View BoQ information"]]}
    lookup = {"hidden": True, "rows": [["Nos", "m2"]]}
    data = {"hidden": False, "rows": [["Item", "Qty"]]}
    assert _choose([bill, notice]) == [bill]          # the hidden bill is the document
    assert _choose([data, lookup]) == [data]          # a hidden helper sheet is not
    rows = [["Sl", "Item", "", "x"], ["NUMBER #", "TEXT #", "NUMBER #", ""], ["1", "Pipe", "3", "demo"]]
    assert _trim(rows, set(), set()) == [["Sl", "Item", "", ""], ["1", "Pipe", "3", ""]]
    assert _trim(rows, {0}, {1}) == [["1", "", "3", ""]]


def test_a_placeholder_padded_with_dots_is_still_a_placeholder():
    # BOQ_851633.xls: taking the "."s for content showed the notice and hid the bill.
    notice = {"hidden": False, "rows": [["Please Enable Macros to View BoQ information"], ["."], ["."]]}
    bill = {"hidden": True, "rows": [["Item", "Qty"]]}
    assert _choose([bill, notice]) == [bill]


def test_the_templates_column_bound_applies_to_every_sheet():
    # BOQ_841244.xls: the optional price schedule has no type row of its own
    # but carries the same sample bill past the template's last column.
    from tenders.sheets import _bound
    main = {"rows": [["NUMBER #", "TEXT #", "NUMBER #", ""], ["1", "Pipe", "3", "demo"]]}
    optional = {"rows": [["1", "Valve", "2", "demo"]]}
    assert _bound([main, optional]) == 2
    assert _trim(optional["rows"], set(), set(), _bound([main, optional])) == [["1", "Valve", "2", ""]]
