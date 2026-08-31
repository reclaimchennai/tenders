"""_estimate_doc — the evidence link beside a value this archive derived.

value_estimate.py deliberately never writes ``tender_value_num``: a figure the
archive read off a PDF and a figure the department published are different
claims (see that module's docstring). The page therefore has to show the
derived number *with the document it came from*, so a reader can check it
rather than trust it — and that link is only honest if it actually resolves to
a document this tender still has.
"""

from __future__ import annotations

from tenders.web.app import _estimate_doc


def _doc(doc_id, filename, status="captured"):
    return {"id": doc_id, "filename": filename, "status": status}


def test_the_source_filename_resolves_to_that_tender_s_document():
    docs = [_doc(1, "BOQ_841178.xls"), _doc(2, "Tendernotice_1.pdf")]
    tender = {"value_estimated_source": "notice_emd_row:Tendernotice_1.pdf"}
    assert _estimate_doc(tender, docs)["id"] == 2


def test_a_tender_with_no_estimate_links_nothing():
    assert _estimate_doc({"value_estimated_source": None}, [_doc(1, "a.pdf")]) is None
    assert _estimate_doc({}, [_doc(1, "a.pdf")]) is None


def test_a_source_without_the_method_prefix_is_refused():
    """The column's contract is "<method>:<filename>". A bare string is not a
    filename this code may guess at."""
    assert _estimate_doc({"value_estimated_source": "Tendernotice_1.pdf"},
                         [_doc(1, "Tendernotice_1.pdf")]) is None


def test_a_document_that_is_no_longer_captured_is_not_linked():
    """Better no link than a link to a document the reader cannot open — the
    whole point of showing the source is that it can be checked."""
    docs = [_doc(1, "Tendernotice_1.pdf", status="failed")]
    tender = {"value_estimated_source": "notice_emd_row:Tendernotice_1.pdf"}
    assert _estimate_doc(tender, docs) is None


def test_a_source_document_that_has_since_been_replaced_is_not_linked():
    """A re-capture can rename the file the estimate was read from. The link
    resolves against the tender's current documents, so it simply goes away
    rather than pointing at a different document that happens to be there."""
    docs = [_doc(9, "Tendernotice_2.pdf")]
    tender = {"value_estimated_source": "notice_emd_row:Tendernotice_1.pdf"}
    assert _estimate_doc(tender, docs) is None


def test_the_filename_may_itself_contain_a_colon():
    """Only the first colon separates the method, so a filename is never
    truncated at one of its own."""
    docs = [_doc(3, "notice: revised.pdf")]
    tender = {"value_estimated_source": "notice_emd_row:notice: revised.pdf"}
    assert _estimate_doc(tender, docs)["id"] == 3
