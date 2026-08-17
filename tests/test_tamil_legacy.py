"""tamil_legacy.py — recovering Tamil that was extracted as Latin gibberish.

The risk this module carries is not that it fails; it is that it succeeds
plausibly. A wrong glyph table produces fluent, confident, wrong Tamil that no
reader can tell from the real text, in an archive whose only asset is that what
it publishes holds up. So the tests here are mostly about what it must refuse
to do.

Every expected string below was decoded from a word that actually occurs in the
archive, named in the test.
"""

from __future__ import annotations

import pytest

from tenders.tamil_legacy import (
    convert,
    coverage_report,
    looks_legacy,
    uses_other_encoding,
)


# Real words from real tender notices, with what they say.
WORDS = [
    ("nt©L«", "வேண்டும்"),           # "must"
    ("k‰W«", "மற்றும்"),               # "and"
    ("ng%uh£Á", "பேரூராட்சி"),         # "town panchayat"
    ("x¥gªj¥òŸë", "ஒப்பந்தப்புள்ளி"),   # "tender"
    ("x¥gªjjhu®", "ஒப்பந்ததாரர்"),      # "contractor"
    ("mt®fS¡F", "அவர்களுக்கு"),        # "to them"
    ("F¿¥Ã£l", "குறிப்பிட்ட"),          # "specified"
    ("eilbgW«", "நடைபெறும்"),          # "will take place"
    ("kht£l«", "மாவட்டம்"),            # "district"
    ("Â©L¡fš", "திண்டுக்கல்"),          # Dindigul
    ("kÂ¥ÕL", "மதிப்பீடு"),             # "estimate"
    ("FoÚ®", "குடிநீர்"),               # "drinking water"
    ("bjhêš", "தொழில்"),               # "trade"
    ("ÂU¥ó®", "திருப்பூர்"),            # Tiruppur
    ("jŠrhñ®", "தஞ்சாவூர்"),           # Thanjavur
    ("rjÅj«", "சதவீதம்"),              # "percent"
]


@pytest.mark.parametrize("legacy,expected", WORDS)
def test_a_verified_word_round_trips(legacy, expected):
    assert convert(legacy + " x¥gªj«") == expected + " ஒப்பந்தம்"


def test_a_whole_bilingual_sentence():
    """The notices mix the two languages inside one line, as this does."""
    line = ("x¥gªj¡fhu®fŸ Ï¥ng%uh£Áæ‹ gÂÎbg‰w Class I "
            "x¥gªj¡fhu®fshf ÏU¡f nt©L«.")
    assert convert(line) == ("ஒப்பந்தக்காரர்கள் இப்பேரூராட்சியின் பதிவுபெற்ற "
                             "Class I ஒப்பந்தக்காரர்களாக இருக்க வேண்டும்.")


# ---------------------------------------------------------------------------
# What it must not do
# ---------------------------------------------------------------------------

def test_english_is_never_transliterated():
    """The one way this module could damage the archive.

    An English line has no high-range code, so it is never even considered.
    """
    line = "The bidder shall possess Class III registration and submit the EMD."
    assert convert(line) is None


def test_english_inside_a_tamil_line_survives():
    """"Class" must not become Tamil syllables just because its line is Tamil."""
    out = convert("nt©L« Class I Rs.25,000 GST mšyJ")
    assert "Class I" in out
    assert "Rs.25,000" in out
    assert "GST" in out


def test_a_lone_roman_numeral_is_not_a_vowel():
    """'I' is ஐ in this encoding and the numeral one in "Class I".

    Getting this wrong would put a Tamil letter in the middle of an eligibility
    clause that a reader would otherwise quote verbatim.
    """
    assert "Class I " in convert("nt©L« Class I x¥gªj«")
    assert "ஐ" not in convert("nt©L« Class I x¥gªj«")


def test_the_second_encoding_is_refused_rather_than_guessed():
    """Some documents use a different layout that shares codes with this one.

    There "åŠð‰îˆ" is ஒப்பந்தத் — å is ஒ, Š is ப். In the supported layout
    those are னி and ஞ். Converting anyway would yield fluent nonsense, so the
    document is refused instead.
    """
    assert uses_other_encoding("åŠð‰îˆ ªî£¬èJ™ ï¬ìªðÁ‹ ãî£õˆ")
    assert convert("åŠð‰îˆ ªî£¬èJ™ ï¬ìªðÁ‹ ãî£õˆ") is None


def test_a_document_full_of_unknown_codes_is_refused():
    """Below MIN_COVERAGE the honest output is nothing at all."""
    assert convert("nt©L« ÜÜÜÜÜÜÜÜ"
                   "ÜÜÜÜÜÜÜÜ") is None


def test_already_unicode_tamil_is_left_alone():
    assert not looks_legacy("இது ஏற்கனவே யூனிகோட் தமிழ் உரை ஆகும்.")


# ---------------------------------------------------------------------------
# Extraction artefacts
# ---------------------------------------------------------------------------

def test_faux_bold_doubling_is_collapsed():
    """These PDFs draw bold text twice and the extractor reports both passes.

    Left alone it also breaks the pre-base vowel reordering — two ே in a row
    force the first to be flushed, so கோ comes out as ேகே.
    """
    doubled = "ÁÁttff§§iiff kkhhtt££ll««"
    assert convert(doubled) == convert("Átf§if kht£l«") == "சிவகங்கை மாவட்டம்"


def test_an_incidental_double_letter_is_not_collapsed():
    """Only whole-token exact pairing counts, or real words would be mangled."""
    assert convert("nt©L«") == "வேண்டும்"


# ---------------------------------------------------------------------------
# Pre-base vowels
# ---------------------------------------------------------------------------

def test_a_pre_base_vowel_moves_after_its_consonant():
    """ெ ே ை are drawn left of the letter they modify, so the font stores them
    first; Unicode wants them after."""
    assert convert("brŒ x¥gªj«") == "செய் ஒப்பந்தம்"      # ெ + ச + ய்
    assert convert("nt© x¥gªj«") == "வேண் ஒப்பந்தம்"      # ே + வ + ண்


def test_a_pre_base_vowel_and_a_following_aa_are_one_sign():
    """ெ + ா is ொ, not two vowel signs: bjhif is தொகை."""
    assert convert("bjhif x¥gªj«") == "தொகை ஒப்பந்தம்"


# ---------------------------------------------------------------------------
# The tool for extending the table
# ---------------------------------------------------------------------------

def test_coverage_report_names_the_codes_the_table_lacks():
    report = coverage_report("nt©L« ÜÜ x¥gªj«")
    assert report["unknown"]["Ü"] == 2
    assert 0.0 < report["coverage"] < 1.0


def test_coverage_report_ignores_english_lines():
    """Otherwise every letter of an English paragraph reads as a missing code."""
    assert coverage_report("The bidder shall submit the EMD.")["total"] == 0
