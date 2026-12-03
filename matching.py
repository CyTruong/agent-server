"""Comparing text read off the screen with what was expected. Pure functions.

Two kinds of comparison:
  * Labels and window titles are UI text: the vision model sometimes misreads
    an accent, so they match without accents and tolerate a near spelling.
  * Values (an item to pick in a list, a name) must keep their accents: a wrong
    accent is a different value here ("Trường"/"Tường", "Tâm"/"Tám").
"""
from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher


def _norm(s: str) -> str:
    """Fold for comparisons where accents and widths must not matter, the same steps
    as AgentOffice's compare.window_matches (protocol v2 §9): NFKC (full / half width
    as one: 'ＡＢＣ' == 'ABC', 'ｶﾀｶﾅ' == 'カタカナ'), drop every combining mark (Vietnamese
    accents; Japanese ゛゜: 'ガ' -> 'カ'), đ -> d, lower case, collapse spaces."""
    s = unicodedata.normalize("NFKC", s or "")
    s = unicodedata.normalize("NFD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.replace("đ", "d").replace("Đ", "D")
    return " ".join(s.lower().split())


def _words(s: str) -> list:
    """Case-folded whole words, accents kept, full / half width as one (NFKC)."""
    return re.findall(r"\w+", unicodedata.normalize("NFKC", s or "").casefold())


def _seq_at(needle: list, hay: list) -> int:
    """Index of the word sequence `needle` inside `hay`, or -1."""
    for i in range(len(hay) - len(needle) + 1):
        if hay[i:i + len(needle)] == needle:
            return i
    return -1


# --- UI text: labels, window titles -------------------------------------------

_LOOSE_MIN = 0.85


def loosely_contains(expected: str, text: str) -> bool:
    """`expected` appears in `text`, accents and case aside, allowing a near
    spelling (a misread letter) of the same length."""
    want = _norm(expected)
    if not want:
        return False
    for line in (text or "").splitlines() or [""]:
        have = _norm(line)
        if want in have:
            return True
        if len(have) < len(want):
            if have and SequenceMatcher(None, want, have).ratio() >= _LOOSE_MIN:
                return True
            continue
        for i in range(len(have) - len(want) + 1):
            if SequenceMatcher(None, want, have[i:i + len(want)]).ratio() >= _LOOSE_MIN:
                return True
    return False


WINDOW_SUBSTRING_MIN = 12   # protocol §4.3: shorter entries must match the whole title
WILDCARD_FIXED_MIN = 4      # a pattern must keep this much fixed text ("*" alone: no)


def wildcard_match(pattern: str, text: str) -> bool:
    """`pattern` (folded, "*" = any text, possibly none) matches the whole folded
    `text`. A pattern with less than 4 fixed characters matches nothing, so "*"
    can never allow every window."""
    fixed = pattern.replace("*", "")
    if len(fixed.strip()) < WILDCARD_FIXED_MIN:
        return False
    rx = ".*".join(re.escape(part) for part in pattern.split("*"))
    return re.fullmatch(rx, text) is not None


def window_allowed(title: str | None, allowed: list) -> str | None:
    """The entry of `allowed` that the window title `title` matches (protocol §4.3),
    or None. Both are folded (accents, case, spaces). An entry matches when the
    title equals it or is at least 85 % similar as a whole, or - for an entry of 12
    characters or more - when the title contains it (a near spelling of a misread
    letter allowed). So "Thông báo" matches only a dialog titled exactly that, not
    "Thông báo cập nhật Windows"; "Tờ khai nhập khẩu" matches "Tờ khai nhập khẩu
    - 1234". An entry with "*" is a pattern over the whole title ("* - Notepad")."""
    have = _norm(title or "")
    if not have:
        return None
    for entry in allowed or []:
        if not isinstance(entry, str) or not entry.strip():
            continue
        want = _norm(entry)
        if "*" in want:
            # A pattern (AgentOffice, 2026-12-01): "*" = any text, e.g. "* - Notepad"
            # = any title ending in " - Notepad" (Windows 11 Notepad names its tab
            # after the first line). Folded like the title; the fixed parts must be
            # there exactly.
            if wildcard_match(want, have):
                return entry
            continue
        if have == want or SequenceMatcher(None, want, have).ratio() >= _LOOSE_MIN:
            return entry
        if len(want) >= WINDOW_SUBSTRING_MIN and loosely_contains(entry, title):
            return entry
    return None


# --- values: accents count ------------------------------------------------------

EXACT, SUFFIX, PARTIAL, ACCENT, FUZZY, NONE = (
    "exact", "suffix", "partial", "accent", "fuzzy", "none")
CERTAIN_MATCHES = (EXACT, SUFFIX, PARTIAL)
_FUZZY_MIN = 0.8


def name_match(name: str, text: str) -> str:
    """How `text` (read off the screen) relates to `name`: exact, suffix (ends with
    it: 'Phạm Nhật Trường' for 'Trường'), partial (has it elsewhere), accent (same
    letters, different accents), fuzzy (a near spelling) or none."""
    n, t = _words(name), _words(text)
    if not n or not t:
        return NONE
    if n == t or "".join(n) == "".join(t):   # a dropped space: "AVinh"
        return EXACT
    i = _seq_at(n, t)
    if i >= 0:
        return SUFFIX if i + len(n) == len(t) else PARTIAL
    bare_n, bare_t = [_norm(w) for w in n], [_norm(w) for w in t]
    if _seq_at(bare_n, bare_t) >= 0 or "".join(bare_n) == "".join(bare_t):
        return ACCENT
    joined = " ".join(bare_n)
    ratio = max([SequenceMatcher(None, joined, " ".join(bare_t)).ratio()]
                + [SequenceMatcher(None, joined, w).ratio() for w in bare_t])
    return FUZZY if ratio >= _FUZZY_MIN else NONE


def value_in(value: str, text: str | None) -> bool:
    """Does a line of `text` show `value`, accents included?"""
    return any(name_match(value, line.strip()) in CERTAIN_MATCHES
               for line in (text or "").splitlines())
