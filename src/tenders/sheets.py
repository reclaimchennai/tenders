"""Which parts of a spreadsheet are the document, shared by the viewer
(web/docview.py) and text extraction (extract_text.py) so they never disagree.

GePNIC's BoQ templates (the ``BOQ_<n>.xls`` every works tender carries) are
built to be read in Excel with their macro enabled, and read raw they carry
three things that are not the tender's content (measured 2026-12-09):

* **A placeholder sheet.** The only visible sheet, ``Macros``, says "Please
  Enable Macros to View BoQ information"; the bill itself (``BoQ1``) is
  *very hidden* until the macro reveals it. 50,599 documents carried the
  placeholder into their extracted text.
* **The template's sample data.** Columns past the template's own last column
  (238-242 in both files examined) hold a demo bill shipped inside every
  template: "Construction of chamber for 100mm sluice plates, item5, 10 Nos"
  appeared in 49,159 unrelated tenders' text, from a power plant's cleaning
  contract to a water board's labour contract. The real items are in the
  template's columns (Sl. No., Item Description, Quantity, Units, ...).
* **The validation schema.** A row of ``NUMBER #`` / ``TEXT #`` cells tells
  the macro what each column may hold.

The rules, which match what a reader sees in Excel after the macro has run:

1. Drop a placeholder sheet (nothing but an enable-macros notice).
2. Hidden sheets are left out when a visible sheet with content remains;
   when none does (the GePNIC case), the hidden sheets are the document.
3. Rows and columns the file marks hidden are left out (.xls; .xlsx where the
   reader exposes them).
4. In a sheet with a GePNIC type row, columns beyond the last typed column
   are dropped and the type row itself is left out.

Display and search only: the stored file is untouched and downloads are the
file as the portal published it.
"""
from __future__ import annotations

import re
from pathlib import Path

_TYPE_CELL = re.compile(r"^(NUMBER|TEXT|DATE)\s*#?$", re.I)
_PLACEHOLDER = re.compile(r"enable\s+macros", re.I)
_WORDLESS = re.compile(r"^[\W_]*$")


def is_placeholder(cells: list[str]) -> bool:
    """A sheet whose only content is an enable-macros notice. Cells with no
    letter or digit do not count: BOQ_851633.xls pads its notice with "."s,
    and taking that for content hid the bill behind the notice."""
    filled = [c for c in cells if not _WORDLESS.match(c)]
    return 0 < len(filled) <= 3 and all(_PLACEHOLDER.search(c) for c in filled)


def type_row(rows: list[list[str]]) -> tuple[int, int] | None:
    """(row index, last typed column) of a GePNIC type row, or None."""
    for i, row in enumerate(rows[:30]):
        typed = [j for j, c in enumerate(row) if c and _TYPE_CELL.match(c.strip())]
        if len(typed) >= 3:
            return i, typed[-1]
    return None


def open_xls(path: Path):
    """xlrd workbook with formatting (for hidden rows and columns) when the
    file allows it, without when it does not."""
    import xlrd
    import xlrd.book

    def _open(formatting: bool):
        try:
            return xlrd.open_workbook(path, formatting_info=formatting)
        except ValueError:
            # A defined name whose formula references a deleted sheet makes
            # xlrd abort the whole workbook; the names do not matter here.
            original = xlrd.book.evaluate_name_formula
            xlrd.book.evaluate_name_formula = lambda *a, **k: None
            try:
                return xlrd.open_workbook(path, formatting_info=formatting)
            finally:
                xlrd.book.evaluate_name_formula = original

    try:
        return _open(True)
    except (NotImplementedError, AssertionError, IndexError, KeyError):
        return _open(False)


def _choose(sheets: list[dict]) -> list[dict]:
    """Rules 1 and 2 over sheets given as {"hidden": bool, "rows": [[str]]}."""
    kept = [s for s in sheets if not is_placeholder([c for r in s["rows"] for c in r])]
    visible = [s for s in kept if not s["hidden"] and any(c for r in s["rows"] for c in r)]
    return visible if visible else kept


def _bound(sheets: list[dict]) -> int | None:
    """The template's last typed column, from whichever sheet has a type row."""
    found = [t[1] for t in (type_row(s["rows"]) for s in sheets) if t]
    return max(found) if found else None


def _trim(rows: list[list[str]], hidden_rows: set[int], hidden_cols: set[int],
          bound: int | None = None) -> list[list[str]]:
    """Rules 3 and 4. ``bound`` is the workbook's last typed column, for a
    sheet without a type row of its own (BOQ_841244.xls's optional price
    schedule carries the same sample bill past it)."""
    t = type_row(rows)
    last = t[1] if t else bound
    out = []
    for i, row in enumerate(rows):
        if i in hidden_rows or (t and i == t[0]):
            continue
        out.append([("" if j in hidden_cols or (last is not None and j > last) else c)
                    for j, c in enumerate(row)])
    return out


def xls_sheets(book, cell, *, max_rows: int, max_cols: int) -> list[tuple[str, list[list[str]], int]]:
    """(name, rows, rows in the sheet) for the sheets of an xlrd workbook a
    reader would see; ``cell(sheet, r, c) -> str`` renders one cell."""
    raw = []
    for ws in book.sheets():
        hidden_rows = {r for r, ri in getattr(ws, "rowinfo_map", {}).items() if ri.hidden}
        hidden_cols = {c for c, ci in getattr(ws, "colinfo_map", {}).items() if ci.hidden}
        # Hidden rows are read too: the type row that bounds the template's
        # columns is itself hidden in some versions (BOQ_835214.xls).
        rows = [[cell(ws, r, c) for c in range(min(ws.ncols, max_cols))]
                for r in range(min(ws.nrows, max_rows + len(hidden_rows) + 30))]
        raw.append({"name": ws.name, "hidden": ws.visibility != 0, "rows": rows,
                    "hidden_rows": hidden_rows, "hidden_cols": hidden_cols,
                    "total": ws.nrows - len(hidden_rows)})
    bound = _bound(raw)
    return [(s["name"], _trim(s["rows"], s["hidden_rows"], s["hidden_cols"], bound)[:max_rows],
             s["total"]) for s in _choose(raw)]


def xlsx_sheets(wb, cell, *, max_rows: int, max_cols: int) -> list[tuple[str, list[list[str]], int]]:
    """The same for an openpyxl workbook (read-only mode exposes sheet state
    but not hidden rows and columns; the portal's .xlsx files use neither)."""
    raw = []
    for ws in wb.worksheets:
        rows, seen = [], 0
        for values in ws.iter_rows(values_only=True):
            seen += 1
            if len(rows) < max_rows + 30:
                rows.append([cell(v) for v in values[:max_cols]])
        state = getattr(ws, "sheet_state", "visible")
        raw.append({"name": ws.title, "hidden": state != "visible", "rows": rows, "total": seen})
    bound = _bound(raw)
    return [(s["name"], _trim(s["rows"], set(), set(), bound)[:max_rows], s["total"])
            for s in _choose(raw)]
