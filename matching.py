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


def title_key(s: str) -> str:
    """A window title folded for comparison: _norm, then without spaces, punctuation
    and symbols ("*" kept for patterns). The vision model reads the same title bar
    as 'Ver.0.1 (研修用)', 'Ver.0.1(研修用)' or 'Ver 0.1 （研修用）': one key."""
    return "".join(c for c in _norm(s) if c == "*"
                   or unicodedata.category(c)[0] not in "PSZ")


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
    tight = want.replace(" ", "")
    for line in (text or "").splitlines() or [""]:
        have = _norm(line)
        if want in have:
            return True
        # Spaces that only space out letters ('受　注' on a menu, read '受注'): aside.
        if tight and tight in have.replace(" ", ""):
            return True
        if len(have) < len(want):
            if have and SequenceMatcher(None, want, have).ratio() >= _LOOSE_MIN:
                return True
            continue
        for i in range(len(have) - len(want) + 1):
            if SequenceMatcher(None, want, have[i:i + len(want)]).ratio() >= _LOOSE_MIN:
                return True
    return False


_LABEL_SPLIT = re.compile(r"[\s:：|/、,，()（）\[\]「」『』<>＜＞]+")


def label_is(label: str, text: str) -> bool:
    """`label` is one whole label in `text` (a reading of a form row): a token equal to
    it - not a longer label that begins with it ('得意先備考2' is not '得意先': typed
    into the wrong field, live 2026-12-05). Spaces inside the label ('受 注') are
    allowed, and a near spelling (_LOOSE_MIN) of a label of 3+ characters - which for
    a short kanji label means none: safer to refuse than to type into another field."""
    want = _norm(label).replace(" ", "")
    if not want:
        return False
    for line in (text or "").splitlines() or [""]:
        tokens = [t for t in _LABEL_SPLIT.split(_norm(line)) if t]
        for i in range(len(tokens)):
            joined = ""
            for tok in tokens[i:i + 4]:            # '受 注' read as two tokens
                joined += tok
                if joined == want:
                    return True
                if (len(want) >= 3 and len(joined) == len(want)
                        and SequenceMatcher(None, want, joined).ratio() >= _LOOSE_MIN):
                    return True
                if len(joined) >= len(want):
                    break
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


def window_allowed(title: str | None, allowed: list, loose: bool = True) -> str | None:
    """The entry of `allowed` that the window title `title` matches (protocol §4.3),
    or None. Both are folded (accents, case, spaces). An entry matches when the
    title equals it or is at least 85 % similar as a whole, or - for an entry of 12
    characters or more - when the title contains it (a near spelling of a misread
    letter allowed). So "Thông báo" matches only a dialog titled exactly that, not
    "Thông báo cập nhật Windows"; "Tờ khai nhập khẩu" matches "Tờ khai nhập khẩu
    - 1234". An entry with "*" is a pattern over the whole title ("* - Notepad").
    Spaces, punctuation and symbols do not count (title_key). loose=False: only an
    equal title or a pattern match (no near spelling)."""
    have = title_key(title or "")
    if not have:
        return None
    for entry in allowed or []:
        if not isinstance(entry, str) or not entry.strip():
            continue
        want = title_key(entry)
        if "*" in want:
            # A pattern (AgentOffice, 2026-12-01): "*" = any text, e.g. "* - Notepad"
            # = any title ending in " - Notepad" (Windows 11 Notepad names its tab
            # after the first line). Folded like the title; the fixed parts must be
            # there exactly - punctuation too ("* - Notepad" is not "Notepad++");
            # only spaces are set aside.
            if wildcard_match(_norm(entry).replace(" ", ""), _norm(title).replace(" ", "")):
                return entry
            continue
        if have == want:
            return entry
        if not loose:
            continue
        if SequenceMatcher(None, want, have).ratio() >= _LOOSE_MIN:
            return entry
        if len(want) >= WINDOW_SUBSTRING_MIN and (want in have or loosely_contains(entry, title)):
            return entry
    return None


def entry_coverage(entry: str, title: str | None) -> float:
    """How much of an allowed entry's fixed text (without "*") shows, in order, in
    a title read off the screen: 0..1. '受発注*入力*' in '受完/却同時入力' -> 0.6."""
    fixed = title_key(entry).replace("*", "")
    have = title_key(title or "")
    if not fixed or not have:
        return 0.0
    same = sum(b.size for b in SequenceMatcher(None, fixed, have).get_matching_blocks())
    return same / len(fixed)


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
