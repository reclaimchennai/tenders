"""Recover Tamil text that was extracted as Latin gibberish.

2,125 documents in this archive — the Tamil-language tender notices from town
panchayats and rural development blocks, which is to say the small local works
where procurement is hardest to watch — hold text that no search can reach.
They are typeset in pre-Unicode Tamil fonts (VANAVIL-Avvaiyar, LT-TM-Lakshman,
Bamini, JFKovalan, the TT-series), which encode Tamil glyphs at Latin
codepoints. A PDF text extractor faithfully reports the codepoints, so
"ஒப்பந்தப்புள்ளி" arrives as "x¥gªj¥òŸë". The embedded ToUnicode CMaps do not
help: they map each glyph back to the Latin codepoint it is impersonating,
which is exactly how the text became mojibake in the first place.

Different vendors, one encoding: 2,026 of the 2,125 contain the same signature
sequence, because these fonts all implement the same TAM ("Tamil Monolingual")
glyph layout.

Two structural facts drive the converter:

* **One legacy code is usually a whole syllable.** ``¥`` is ப் (consonant plus
  pulli), ``F`` is கு, ``Â`` is தி. So this is a substitution over a table, not
  a byte-for-byte transcoding.
* **Some vowel signs are written before their consonant.** ``ெ``, ``ே`` and
  ``ை`` are drawn to the left of the letter they modify, so the font stores
  them first: ``brŒ`` is ெ + ச + ய், and Unicode wants ச + ெ + ய் — செய். The
  converter therefore reorders, and combines ``ெ`` + ``ா`` into ``ொ``.

**Accuracy is gated, not assumed.** A wrong transliteration is worse than no
transliteration: it would put plausible-looking nonsense into the search index,
where nobody could tell it from real text, and this archive is worth something
only while what it publishes holds up. So every mapping below was verified by
decoding it inside a real word from the corpus rather than recalled from a
table, and ``convert`` refuses to return anything for a document whose legacy
characters are not almost entirely covered by those verified mappings — see
``MIN_COVERAGE``. Unrecognised codes are reported by ``coverage_report`` so the
table can be extended from evidence instead of from guesswork.

The original extracted text is never overwritten. Recovered Tamil is stored
alongside it, so a mapping error can be corrected by re-running rather than by
restoring a backup.
"""

from __future__ import annotations

import re
import unicodedata

# Fraction of a document's legacy characters that must map to a verified code
# before the conversion is trusted. Set high deliberately: a document that
# needs a code this table has never seen is a document this module does not
# understand, and the honest output for it is nothing at all.
MIN_COVERAGE = 0.98

# Every mapping below was verified by decoding it inside a real word taken
# from this archive; the word is named beside it. That discipline was not
# ceremony: an earlier draft filled the gaps from memory and half of those
# guesses were wrong — 'T' is கூ (TLjš = கூடுதல்) not வு, 'G' is ழு
# (vGÂ = எழுதி) not பூ, 'Q' is ணு (fhQ« = காணும்) not ஞ், 'Z' is ஷ்
# (eZl« = நஷ்டம்) not ணு. Each would have produced fluent-looking Tamil
# nonsense that no reader could have distinguished from the real text.
# Nothing goes in this file that has not been read back out of a document.

# --- Independent vowels -----------------------------------------------------
# m: mšyJ=அல்லது   M: M©L=ஆண்டு        Ï: Ïju=இதர       <: <LgL¤j=ஈடுபடுத்த
# c: cŸs=உள்ள      C: Cuh£Á=ஊராட்சி    v: v©=எண்        V: V‰gL«=ஏற்படும்
# I: IªJ=ஐந்து     x: x¥gªj=ஒப்பந்த     X: X¥gªj¥=ஓப்பந்தப்
_VOWELS = {
    "m": "அ", "M": "ஆ", "Ï": "இ", "<": "ஈ", "c": "உ", "C": "ஊ",
    "v": "எ", "V": "ஏ", "I": "ஐ", "x": "ஒ", "X": "ஓ",
}

# --- Consonants carrying the inherent 'a' -----------------------------------
# f: eh£fŸ=நாட்கள்      r: brŒa=செய்ய        l: kht£l«=மாவட்டம்
# z: Ïizajs«=இணையதளம்  j: x¥gªjjhu®=ஒப்பந்ததாரர்  e: eh£fŸ=நாட்கள்
# g: gâfŸ=பணிகள்       k: kht£l«=மாவட்டம்    a: brŒa=செய்ய
# u: x¥gªjjhu®         y: mYty®=அலுவலர்      t: th®L=வார்டு
# H: tH§f=வழங்க         s: cŸs=உள்ள           w: bg‰w=பெற்ற
# d: mid¤J=அனைத்து
_CONSONANTS = {
    "f": "க", "r": "ச", "l": "ட", "z": "ண", "j": "த", "e": "ந",
    "g": "ப", "k": "ம", "a": "ய", "u": "ர", "y": "ல", "t": "வ",
    "H": "ழ", "s": "ள", "w": "ற", "d": "ன",
}

# --- Consonant + pulli, and the bare pulli ----------------------------------
# ¡: Â©L¡fš=திண்டுக்கல்   §: tH§f=வழங்க        ¢: ÂU¢Áuh¥gŸë=திருச்சிராப்பள்ளி
# £: eh£fŸ=நாட்கள்        ©: Â©L¡fš            ¤: c¤ÂuÎ=உத்திரவு
# ª: x¥gªj«=ஒப்பந்தம்     ¥: x¥gªj«            «: x¥gªj«
# Œ: brŒJ=செய்து          ®: th®L=வார்டு        š: Kjš=முதல்
# Ÿ: eh£fŸ                ‰: k‰W«=மற்றும்      ‹: mt®fë‹=அவர்களின்
# œ: jäœehL=தமிழ்நாடு     ›: x›bthU=ஒவ்வொரு    °: é°jç¥ò=விஸ்தரிப்பு
# Š: fhŠÁòu«=காஞ்சிபுரம்  Z: eZl«=நஷ்டம்
# ¦ is the bare pulli on its own: fhy¤Âw¦Fs¦ = காலத்திற்குள்.
_MEI = {
    "¡": "க்", "§": "ங்", "¢": "ச்", "£": "ட்", "©": "ண்", "¤": "த்",
    "ª": "ந்", "¥": "ப்", "«": "ம்", "Œ": "ய்", "®": "ர்", "š": "ல்",
    "Ÿ": "ள்", "‰": "ற்", "‹": "ன்", "œ": "ழ்", "›": "வ்", "°": "ஸ்",
    "Š": "ஞ்", "Z": "ஷ்", "¦": "்",
}
# õ: éõakhf=விஷயமாக — the bare ஷ, distinct from Z which carries the pulli.
_CONSONANTS_EXTRA = {"õ": "ஷ"}

# --- Consonant + vowel ligatures (one glyph each) ---------------------------
_LIGATURES = {
    # + ி   »: mU»š=அருகில்     Á: ng%uh£Á=பேரூராட்சி  o: Ko¡f=முடிக்க
    #       â: gâfŸ=பணிகள்      Â: c¤ÂuÎ=உத்திரவு      Ã: F¿¥Ã£l=குறிப்பிட்ட
    #       ä: ä‹=மின்          æ: bjhifæš=தொகையில்    ç: cça=உரிய
    #       è: g£oaèš=பட்டியலில் é: bjUés¡F=தெருவிளக்கு ë: x¥gªj¥òŸë
    #       ¿: F¿¥Ã£l            ã: ãÂ=நிதி             å: K‹åiy=முன்னிலை
    #       ê: bjhêš=தொழில்
    "»": "கி", "Á": "சி", "o": "டி", "â": "ணி", "Â": "தி", "Ã": "பி",
    "ä": "மி", "æ": "யி", "ç": "ரி", "è": "லி", "é": "வி", "ë": "ளி",
    "¿": "றி", "ã": "நி", "å": "னி", "ê": "ழி",
    # á and Ë and Æ are second glyph slots for சி / ளி / யி that some of these
    # fonts use interchangeably with Á / ë / æ.
    #       á: Cuh£á=ஊராட்சி    Ë: x¥gªj¥òŸË=ஒப்பந்தப்புள்ளி
    #       Æ: bjhl¡f¥gŸËÆš=தொடக்கப்பள்ளியில்
    "á": "சி", "Ë": "ளி", "Æ": "யி",
    # + ீ   Ñ: Ñœf©l=கீழ்கண்ட   Õ: kÂ¥ÕL=மதிப்பீடு     Ú: FoÚ®=குடிநீர்
    #       Å: rjÅj«=சதவீதம்    Ô: Ô®khd«=தீர்மானம்
    #       Ó: gçÓyid=பரிசீலனை  Û: ÛJ=மீது   ß: ßÂahf=ரீதியாக
    "Ñ": "கீ", "Õ": "பீ", "Ú": "நீ", "Å": "வீ", "Ô": "தீ",
    "Ó": "சீ", "Û": "மீ", "ß": "ரீ",
    # + ு   F: mt®fS¡F=அவர்களுக்கு  R: R¤j«=சுத்தம்     L: nt©L«=வேண்டும்
    #       Q: fhQ«=காணும்          J: brŒJ=செய்து      E: bjhêšE£g=தொழில்நுட்ப
    #       ò: x¥gªj¥òŸë            K: Ko¡f=முடிக்க     Í: brŒÍ«=செய்யும்
    #       U: mU»š=அருகில்         Y: mYty®=அலுவலர்     Î: c¤ÂuÎ=உத்திரவு
    #       S: mt®fS¡F              W: k‰W«=மற்றும்      D: mDkÂ=அனுமதி
    #       G: vGÂ=எழுதி
    "F": "கு", "R": "சு", "L": "டு", "Q": "ணு", "J": "து", "E": "நு",
    "ò": "பு", "K": "மு", "Í": "யு", "U": "ரு", "Y": "லு", "Î": "வு",
    "S": "ளு", "W": "று", "D": "னு", "G": "ழு",
    # + ூ   T: TLjš=கூடுதல்    ^: fh£^®=காட்டூர்    ö: K¤ö®=முத்தூர்
    #       N: tNè¡f=வசூலிக்க  ó: ÂU¥ó®=திருப்பூர்  _: _‹W=மூன்று
    #       ÿ: flÿ®=கடலூர்     ñ: jŠrhñ®=தஞ்சாவூர்  %: ng%uh£Á=பேரூராட்சி
    "T": "கூ", "^": "டூ", "ö": "தூ", "N": "சூ", "ó": "பூ", "_": "மூ",
    "ÿ": "லூ", "ñ": "வூ", "%": "ரூ",
    # $: $KZz«=ஸ்ரீமுஷ்ணம்
    "$": "ஸ்ரீ",
}

# --- Vowel signs written before their consonant -----------------------------
# brŒ = ெ + ச + ய் -> செய்;  nt©L« = ே + வ + ண் + டு + ம் -> வேண்டும்;
# gh®it = ப + ா + ர் + ை + வ -> பார்வை.
_PREBASE = {"b": "ெ", "n": "ே", "i": "ை"}

# ா following a pre-base ெ/ே is not a second vowel: the pair is one sign.
# bjhif = ெ + த + ா + ... -> தொகை.
_COMPOSE = {("ெ", "ா"): "ொ", ("ே", "ா"): "ோ"}

# Order matters only in that pre-base signs are handled by the parser, not the
# table; everything else is a straight per-character substitution.
_TABLE: dict[str, str] = {}
_TABLE.update(_LIGATURES)
_TABLE.update(_MEI)
_TABLE.update(_CONSONANTS_EXTRA)
_TABLE.update(_CONSONANTS)
_TABLE.update(_VOWELS)
_TABLE["h"] = "ா"

# A legacy character is one this encoding could plausibly be using for Tamil.
# ASCII digits, punctuation and whitespace pass through untouched, because the
# notices are bilingual: rupee amounts and dates are already correct.
_LEGACY_CHARS = re.compile(
    "[A-Za-z\u00a1-\u00ff\u0152\u0153\u0160\u0161\u0178\u017d\u017e"
    "\u0192\u2020\u2021\u2030\u2039\u203a$%^_]")

# The high-range codes. A line containing one of these is a line of encoded
# Tamil; a line without one is English and is never touched. This is the outer
# gate, and it matters because plenty of encoded Tamil is pure ASCII — "bjhif"
# is தொகை — so a token-level test on "does this look Latin" cannot work.
_HIGH = re.compile("[\u00a1-\u00ff\u0152-\u017e\u2018-\u203a]")


def _english_lexicon() -> frozenset[str]:
    """English words that genuinely occur inside the legacy documents.

    Built offline from the 36,153 archive documents that contain no legacy-font
    character at all, so nothing encoded can contaminate it, then narrowed to
    the words that actually turn up in legacy documents. Consulted only inside
    a line already known to be Tamil, to keep "Class", "GST" and "shall" out of
    the transliterator.

    Listing a word wrongly costs recall — one Tamil token left as Latin, which
    is what it already was. Omitting one corrupts readable English. The bias is
    deliberately toward listing.
    """
    global _LEXICON
    if _LEXICON is None:
        from pathlib import Path

        path = Path(__file__).with_name("data") / "english_in_tamil_docs.txt"
        try:
            words = {ln.strip().lower() for ln in path.read_text().splitlines()
                     if ln.strip() and not ln.startswith("#")}
        except OSError:
            words = set()
        _LEXICON = frozenset(words)
    return _LEXICON


_LEXICON: frozenset[str] | None = None


def _is_english_word(token: str) -> bool:
    """True for a token to be left exactly as it is.

    A token carrying a high-range code is encoded Tamil by construction. Any
    other token is English if the lexicon knows it, or if it carries a digit
    (dates, rupee figures, tender numbers are already correct).
    """
    if not token:
        return False
    if _HIGH.search(token):
        return False
    if any(c.isdigit() for c in token):
        return True
    bare = token.strip(".,;:()[]/-'\"")
    if not bare:
        return False
    # A lone Latin letter is a Roman numeral or an initial far more often than
    # it is a Tamil word: "Class I" must not become "Class ஐ", which is the one
    # corruption this converter could plausibly introduce into a sentence a
    # reader would otherwise trust.
    if len(bare) == 1:
        return True
    # ALL-CAPS is an acronym — PWD, GST, EMD, BOQ, CCTV. The encoding does use
    # capitals (K is மு, F is கு), but it interleaves them with lowercase, so a
    # wholly uppercase run is not Tamil.
    if bare.isupper():
        return True
    return bare.lower() in _english_lexicon()


# A SECOND, INCOMPATIBLE ENCODING.
#
# Some of these documents are not in the TAM layout above at all. In that other
# layout "åŠð‰îˆ" is ஒப்பந்தத் — å is ஒ, Š is ப், ‰ is ந். In the table above
# those same codes are னி, ஞ் and ற். The overlap is the danger: a document in
# the second layout does not fail loudly against the first, it quietly produces
# fluent, confident, wrong Tamil, which is the single worst thing this module
# could put into a search index.
#
# Rather than guess, such documents are refused. These marker characters carry
# no meaning in the TAM layout, so their presence identifies the other one.
# Chosen to appear ONLY in the other layout. An earlier attempt at this list
# included ‹, ›, ó and Á, all of which are verified codes in the table above —
# it rejected essentially the whole corpus. The markers are ™ ˆ ˜ (unused by
# the TAM layout) plus two digraphs that layout cannot produce.
_OTHER_ENCODING = re.compile("[\u2122\u02c6\u02dc]|\u00aa\u00ee|\u00ac\u00e8")


def uses_other_encoding(text: str) -> bool:
    """True if this text is in the second legacy layout, which is not supported.

    Refusing is not a limitation to work around later without care: the two
    layouts share codes with different meanings, so anything that converts both
    with one table is wrong about one of them.
    """
    hits = len(_OTHER_ENCODING.findall(text))
    return hits / max(1, len(text)) > 0.002


# Faux-bold in these PDFs is drawn by stamping the same text twice with a
# small offset, and the extractor reports both passes — "kkhhtt££ll««" is one
# rendering of kht£l« (மாவட்டம்). Left alone it also breaks the pre-base vowel
# reordering, because the parser sees two ே in a row and has to flush the
# first, so கோ comes out as ேகே.
_DOUBLED = re.compile(r"(?:(.)\1){3,}")


def _undouble(token: str) -> str:
    """Collapse a token whose every character is stamped twice.

    Only applied when the whole token is exact adjacent pairs, so "1122" or a
    word with one incidental double letter is untouched.
    """
    if len(token) < 6 or len(token) % 2:
        return token
    if any(token[i] != token[i + 1] for i in range(0, len(token), 2)):
        return token
    return token[::2]


def convert(text: str) -> str | None:
    """Return ``text`` as Unicode Tamil, or None if it cannot be trusted.

    None means the document used codes this table has not verified; the caller
    should keep the original rather than store a guess.
    """
    if not text:
        return None
    if uses_other_encoding(text):
        return None
    out: list[str] = []
    known = unknown = 0
    # Per line, because a notice is bilingual down to the paragraph: a line
    # with no high-range code is English and must survive untouched.
    for line in text.splitlines(keepends=True):
        if not _HIGH.search(line):
            out.append(line)
            continue
        for token in re.split(r"(\s+)", line):
            if not token or token.isspace():
                out.append(token)
                continue
            if _is_english_word(token):
                out.append(token)
                continue
            token = _undouble(token)
            converted, k, u = _convert_token(token)
            out.append(converted)
            known += k
            unknown += u
    total = known + unknown
    if total == 0:
        return None
    if known / total < MIN_COVERAGE:
        return None
    return unicodedata.normalize("NFC", "".join(out))


def _convert_token(token: str) -> tuple[str, int, int]:
    """Convert one whitespace-delimited token. Returns (text, known, unknown)."""
    out: list[str] = []
    pending: str | None = None      # a pre-base vowel sign awaiting its letter
    known = unknown = 0
    i = 0
    while i < len(token):
        ch = token[i]
        if ch in _PREBASE:
            # Two pre-base signs in a row cannot happen in Tamil; if it does,
            # the first was not really a vowel sign and is emitted as-is.
            if pending is not None:
                out.append(pending)
            pending = _PREBASE[ch]
            known += 1
            i += 1
            continue
        mapped = _TABLE.get(ch)
        if mapped is None:
            if _LEGACY_CHARS.match(ch):
                unknown += 1
            if pending is not None:
                out.append(pending)
                pending = None
            out.append(ch)
            i += 1
            continue
        known += 1
        out.append(mapped)
        if pending is not None:
            # The sign belongs after the consonant it was drawn before. If an
            # 'ா' follows, the two are one compound sign (ெ + ா = ொ).
            nxt = token[i + 1] if i + 1 < len(token) else ""
            combo = _COMPOSE.get((pending, "ா" if nxt == "h" else nxt))
            if nxt == "h" and combo:
                out.append(combo)
                known += 1
                i += 1
            else:
                out.append(pending)
            pending = None
        i += 1
    if pending is not None:
        out.append(pending)
    return "".join(out), known, unknown


def looks_legacy(text: str) -> bool:
    """True if this text is encoded Tamil rather than ordinary Latin.

    Requires the absence of real Tamil (a document already in Unicode needs
    nothing) plus a density of high-range characters that ordinary English
    never reaches.
    """
    if not text or re.search("[஀-௿]", text):
        return False
    high = len(re.findall("[¡-ÿŒ-ž‘-›]", text))
    return high / max(1, len(text)) > 0.02


def coverage_report(text: str) -> dict:
    """Which codes this text uses that the table does not know.

    The tool for extending the table from evidence: run it over the corpus,
    take the most frequent unknown code, find a word containing it, decode that
    word, and add the mapping.
    """
    from collections import Counter

    unknown: Counter = Counter()
    known = total = 0
    tokens = [t for line in text.splitlines() if _HIGH.search(line)
              for t in re.split(r"\s+", line)]
    for token in tokens:
        if _is_english_word(token):
            continue
        for ch in token:
            if not _LEGACY_CHARS.match(ch):
                continue
            total += 1
            if ch in _TABLE or ch in _PREBASE:
                known += 1
            else:
                unknown[ch] += 1
    return {"known": known, "total": total,
            "coverage": known / total if total else 0.0,
            "unknown": unknown}
