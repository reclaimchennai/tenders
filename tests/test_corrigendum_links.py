"""Linking an amendment card to the document it produced.

The portal does not record which document a corrigendum produced — the
amendment list carries a title and a type and nothing else. Across the whole
archive there is no corrigendum document *section* at all, and 132 filenames
out of more than 650,000 contain "corrig". So most amendments genuinely have
nothing to point at, and the tests that matter here are the ones asserting
that those stay unlinked: scrolling a reader to the wrong document is worse
than not moving, on an archive people quote.
"""

from __future__ import annotations

from tenders.web.app import _link_corrigenda


def test_an_explicitly_named_corrigendum_document_is_linked():
    corr = [{"title": "Corrigendum No 1", "type": "Technical Bid"}]
    docs = [{"id": 1, "filename": "Tendernotice_1.pdf"},
            {"id": 2, "filename": "Corrigendum_1.pdf"}]
    _link_corrigenda(corr, docs)
    assert corr[0]["doc_id"] == 2


def test_a_date_extension_has_nothing_to_point_at():
    """The commonest amendment of all moves a deadline and produces no
    document. It must not be given a link to something unrelated."""
    corr = [{"title": "Date Extension...", "type": "Date"}]
    docs = [{"id": 1, "filename": "Tendernotice_1.pdf"},
            {"id": 2, "filename": "BOQ_798844.xls"}]
    _link_corrigenda(corr, docs)
    assert corr[0]["doc_id"] is None


def test_a_boq_corrigendum_finds_the_boq():
    corr = [{"title": "BOQ Corrigendum", "type": "BOQ"}]
    docs = [{"id": 1, "filename": "Tendernotice_1.pdf"},
            {"id": 2, "filename": "BOQ_798844.xls"}]
    _link_corrigenda(corr, docs)
    assert corr[0]["doc_id"] == 2


def test_the_title_is_read_when_the_type_is_just_other():
    """The portal's type is a dropdown and is frequently "Other" while the
    department's free text says exactly what was amended — the real shape of
    2026_MAWS_665153_1."""
    corr = [{"title": "Pre Bid Queries Corrigendum", "type": "Other"}]
    docs = [{"id": 1, "filename": "Tendernotice_1.pdf"},
            {"id": 2, "filename": "PreBid_Meeting_Document.zip"}]
    _link_corrigenda(corr, docs)
    assert corr[0]["doc_id"] == 2


def test_two_amendments_never_claim_the_same_document():
    """Each named corrigendum document is taken once, in order, so a second
    amendment does not silently point at the first one's file."""
    corr = [{"title": "Corrigendum 1", "type": "Other"},
            {"title": "Corrigendum 2", "type": "Other"}]
    docs = [{"id": 5, "filename": "corrigendum_a.pdf"},
            {"id": 6, "filename": "corrigendum_b.pdf"}]
    _link_corrigenda(corr, docs)
    assert [c["doc_id"] for c in corr] == [5, 6]


def test_every_amendment_gets_the_key_even_when_unmatched():
    """The template checks c.doc_id; a missing key would raise rather than
    render a plain card."""
    corr = [{"title": "Something", "type": "Date"}]
    _link_corrigenda(corr, [])
    assert "doc_id" in corr[0] and corr[0]["doc_id"] is None
