"""Layout rules that have each shipped broken on /db.

Every fault these guard against passed a source read and failed on screen: a
table clipped so "4,523" rendered as "4,52" with the Share column gone, a
header and body that stopped aligning, cards drawing over each other. The rules
are written out in ARCHITECTURE.md under "Front-end rules: never clip, never
silently truncate"; these assert them so the next change cannot quietly undo
one.

Deliberately cheap string checks over the stylesheet and script rather than a
browser. They cannot prove the page looks right, but they do catch the exact
constructs that broke it, which is what kept being reintroduced.
"""

from __future__ import annotations

import pathlib

import pytest

STATIC = pathlib.Path(__file__).resolve().parents[1] / "src" / "tenders" / "web" / "static"
TEMPLATES = (pathlib.Path(__file__).resolve().parents[1] / "src" / "tenders" / "web"
             / "templates")


@pytest.fixture(scope="module")
def css() -> str:
    return (STATIC / "style.css").read_text()


@pytest.fixture(scope="module")
def js() -> str:
    return (STATIC / "orgcharts.js").read_text()


def test_no_overflow_hidden_on_a_card_that_holds_data(css):
    """Clipping is worse than overflowing.

    overflow:hidden on the tile clipped the bidders table: "4,523" rendered as
    "4,52" and the whole Share column vanished, with no scrollbar to hint that
    anything was missing. An overflow gets reported and fixed; a clip reads as
    data that does not exist, and on this archive a truncated number gets
    quoted.
    """
    assert ".oc-tile{margin:0;min-width:0}" in css.replace(" ", "").replace("\n", ""), \
        "the tile must keep min-width:0 and nothing that clips"
    block = css[css.index(".oc-tile{"):css.index(".oc-tile{") + 200]
    assert "overflow:hidden" not in block.replace(" ", "")


def test_tables_are_never_restyled_to_scroll(css):
    """display:block on a table splits its header from its body.

    With thead and tbody as display:table they become two independent tables,
    their columns stop aligning and the cells overlap — the "nothing is
    aligned" report. Scrolling belongs on a wrapper around the table.
    """
    flat = css.replace(" ", "").replace("\n", "")
    assert "db-table{display:block" not in flat
    assert "tbody{display:table" not in flat
    assert ".oc-tablewrap{overflow-x:auto" in flat, \
        "the scroll must live on a wrapper instead"


def test_every_generated_table_sits_inside_a_scroll_wrapper(js):
    """A data table must still be able to scroll rather than burst its card."""
    opened = js.count('<table class="db-table oc-table"')
    wrapped = js.count('oc-tablewrap"><table class="db-table oc-table"')
    closed = js.count("</table></div>")
    assert opened > 0
    assert wrapped == opened, f"{opened - wrapped} table(s) rendered without a wrapper"
    assert closed == opened, "every wrapper must be closed"


def test_grid_items_can_shrink(css):
    """A grid item defaults to min-width:auto and refuses to shrink below its
    content, which is how the tables came to draw over the next card."""
    flat = css.replace(" ", "").replace("\n", "")
    assert "min-width:0" in flat
    assert ".oc-split>div{min-width:0}" in flat


def test_chart_colours_are_literal_not_css_variables(js):
    """An SVG serialised for the download button carries no stylesheet, so
    var(--text) exports as black on black."""
    # Comments stripped first: this file explains the rule in prose, and
    # matching that prose would make the test pass or fail on its own wording.
    import re
    code = re.sub(r"/\*.*?\*/", "", js, flags=re.S)
    code = re.sub(r"^\s*//.*$", "", code, flags=re.M)

    assert "function readTheme()" in code
    for var in ("var(--text)", "var(--panel)", "var(--muted)", "var(--faint)"):
        assert var not in code, f"{var} would not survive being exported"


def test_legend_data_is_structured_so_the_export_can_redraw_it(js):
    """The on-page legend is HTML beside the SVG. Passing pre-built HTML meant
    every saved image came out with unlabelled colours."""
    assert "return { label: label, color: series(i) };" in js
    assert "charts[id] = { title: title, items: items };" in js


def test_axis_ticks_land_on_round_numbers(js):
    """Dividing the maximum into equal parts gave axes reading 4,994 / 9,988 /
    14,981 / 19,975 — precise about nothing and unreadable against a bar."""
    assert "function niceMax(" in js and "function niceStep(" in js
    assert js.count("niceMax(max, 4)") >= 3, \
        "every chart must scale to the nicened maximum, or bars and ticks disagree"


def test_static_assets_are_cache_busted():
    """orgcharts.js shipped without a version and browsers held the old build,
    so three separate fixes appeared not to work."""
    page = (TEMPLATES / "procurement.html").read_text()
    assert 'orgcharts.js?v={{ js_v }}' in page
    base = (TEMPLATES / "base.html").read_text()
    assert "style.css?v={{ css_v }}" in base


def test_data_tables_do_not_use_the_key_value_table_style(css, js):
    """.kv sets table-layout:fixed with th{width:240px}.

    Fixed layout cannot grow a column to fit its content, and .db-table .num
    sets white-space:nowrap, so "4,523" rendered as "4,52" and the Share column
    collapsed to nothing. The table clipped itself; no wrapper could have saved
    it. These are data tables, not key-value pairs.
    """
    assert "kv db-table" not in js, "generated tables must not carry .kv"
    flat = css.replace(" ", "").replace("\n", "")
    assert ".oc-table{table-layout:auto" in flat, \
        "data tables must size their columns to content"


def test_db_gets_dashboard_width():
    """The 1040px reading measure suits a tender page and cramps a dashboard:
    two cards side by side each got ~470px for a table wanting 440."""
    page = (TEMPLATES / "procurement.html").read_text()
    assert "wrap-wide" in page
    css_text = (STATIC / "style.css").read_text()
    assert ".wrap-wide{max-width:" in css_text.replace(" ", "")
