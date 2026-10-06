"""GSTIN validation and single-character OCR repair.

A GSTIN's last character is a mod-36 checksum of the other fourteen, so an OCR
misreading is usually detectable, and when exactly one common confusion
(2/Z, 0/O, 1/I, 5/S, 8/B, 6/G) makes it valid, repairable. The confirmed case:
the OCR of 2022_CoC_243151_1 read 33AASPE1312P2ZN as ...P22N, which fails the
checksum; swapping that 2 for Z is the only valid variant.

colab/tender_ocr.py carries its own copy so the notebook stays one file.
"""

from __future__ import annotations

import re

_A = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_SHAPE = re.compile(r"\d{2}[A-Z]{5}\d{4}[A-Z][0-9A-Z]Z[0-9A-Z]")
_CONFUSE = {"2": "Z", "Z": "2", "0": "O", "O": "0", "1": "I", "I": "1",
            "5": "S", "S": "5", "8": "B", "B": "8", "6": "G", "G": "6"}


def valid(g: str) -> bool:
    if len(g) != 15 or any(c not in _A for c in g) or not _SHAPE.fullmatch(g):
        return False
    s = 0
    for i, ch in enumerate(g[:14]):
        p = _A.index(ch) * (1 if i % 2 == 0 else 2)
        s += p // 36 + p % 36
    return _A[(36 - s % 36) % 36] == g[14]


def repair(g: str) -> tuple[str, str]:
    """(gstin, 'valid' | 'corrected' | 'invalid')."""
    g = re.sub(r"\s+", "", g.upper())
    if valid(g):
        return g, "valid"
    found = {g[:i] + _CONFUSE[c] + g[i + 1:] for i, c in enumerate(g)
             if c in _CONFUSE and valid(g[:i] + _CONFUSE[c] + g[i + 1:])}
    if len(found) == 1:
        return found.pop(), "corrected"
    return g, "invalid"
