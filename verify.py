"""Check that every figure in a written answer exists in the source data.

This proves that numbers were not invented or recalculated. It does not prove
that each number is attached to the right company or that the wording is right,
which is why the data table is always shown beside the answer.
"""

import re

_NUMBER = re.compile(r"(?<![A-Za-z0-9_.])\d[\d,]*(?:\.\d+)?")
_LIST_MARKER = re.compile(r"^\s*\d+[.)]\s+", re.MULTILINE)
# Numbers that are part of a fixed term, not a figure.
_TERMS = re.compile(r"\b(?:52[- ]week|5[- ]minute|24[- ]hours?)\b", re.IGNORECASE)
# Small whole numbers without a unit are counts ("both", "top 3"), not figures.
_MAX_COUNT = 10


def _parse(token: str) -> tuple[float, int]:
    cleaned = token.rstrip(",").replace(",", "")
    _, _, fraction = cleaned.partition(".")
    return float(cleaned), len(fraction)


def numbers_in(text: str) -> list[float]:
    return [_parse(match.group())[0] for match in _NUMBER.finditer(text)]


def _is_count(text: str, start: int, end: int, value: float, decimals: int) -> bool:
    if decimals or value > _MAX_COUNT:
        return False
    before = text[:start].rstrip()
    after = text[end:].lstrip()
    return not (before.endswith("₹") or after.startswith("%"))


def verify(answer: str, *sources: str) -> dict:
    allowed = [number for source in sources for number in numbers_in(source)]
    text = _TERMS.sub(" ", _LIST_MARKER.sub("", answer))
    checked = 0
    unverified: list[str] = []
    for match in _NUMBER.finditer(text):
        token = match.group().rstrip(",")
        value, decimals = _parse(token)
        if _is_count(text, match.start(), match.start() + len(token), value, decimals):
            continue
        checked += 1
        # Allow the answer to quote a source figure with fewer decimals.
        tolerance = 0.5 * 10 ** -decimals + 1e-9
        if not any(abs(candidate - value) <= tolerance for candidate in allowed):
            unverified.append(token)
    if unverified:
        status = "unverified"
    elif checked:
        status = "verified"
    else:
        status = "no_figures"
    return {"status": status, "checked": checked, "unverified": list(dict.fromkeys(unverified))}
