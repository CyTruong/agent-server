"""Entering text of any length: by PASTE (user decision 2026-12-04).

The PC agent puts the text on the PC clipboard (`clip_set`, pieces of <= 60 UTF-8
bytes: the device's command line is short), answers with the length it holds, and
the DEVICE's keyboard presses Ctrl+V (BLE HID, through the guard like any key). The
clipboard is emptied right after. Any Unicode goes in exactly: Vietnamese, Japanese
kana and kanji, full-width forms - no input method (Unikey / IME) is involved.
"""
import asyncio
import re
import unicodedata

from agent_log import log
from screen import DeviceError

CLIP_MAX_BYTES = 60        # firmware AI_CLIP_MAX: UTF-8 bytes per clip_set call
CLIP_TIMEOUT_S = 8         # one clip_set: the PC agent checks the clipboard holds it
PASTE_SETTLE_S = 0.4       # the app reads the clipboard after Ctrl+V: then it is emptied
_JOINERS = {"‍", "️"}
_CLIP_OK = re.compile(r"clip ok n=(\d+)")


def _split_long_word(word: str, max_bytes: int) -> list[str]:
    """A single word longer than a chunk, cut between characters (never before a
    combining mark or emoji joiner)."""
    out, cur = [], ""
    for ch in word:
        stays = cur and (unicodedata.combining(ch) or ch in _JOINERS or cur[-1] in _JOINERS)
        if cur and len((cur + ch).encode("utf-8")) > max_bytes and not stays:
            out.append(cur)
            cur = ""
        cur += ch
    if len(cur.encode("utf-8")) > max_bytes:
        raise ValueError("no safe place to cut the value")
    return out + [cur]


def split_for_type(text: str, max_bytes: int = CLIP_MAX_BYTES) -> list[str]:
    """Cut text (NFC) into chunks of at most max_bytes UTF-8 bytes, at word
    boundaries when it can (a word keeps the spaces after it), else between
    characters; joined they give the text back exactly. Raises ValueError if no
    safe cut exists."""
    text = unicodedata.normalize("NFC", text)
    chunks, cur = [], ""
    for token in re.findall(r"\S+\s*|\s+", text):
        if len((cur + token).encode("utf-8")) <= max_bytes:
            cur += token
            continue
        if cur:
            chunks.append(cur)
            cur = ""
        if len(token.encode("utf-8")) <= max_bytes:
            cur = token
        else:
            *full, cur = _split_long_word(token, max_bytes)
            chunks += full
    if cur or not chunks:
        chunks.append(cur)
    return chunks


def utf16_len(text: str) -> int:
    """Length as the PC (.NET) counts it."""
    return len(text.encode("utf-16-le")) // 2


class InputMixin:
    """Needs self.call(tool, args) (one device call, never retried) and
    self.clear_clipboard()."""

    async def type_text(self, text: str) -> None:
        """Enter one line of text at the focus by paste. Nothing is pasted unless the
        whole text is on the clipboard (checked by its length); the caller must not
        press Enter on half a value. The clipboard is emptied afterwards, also when
        something failed."""
        text = unicodedata.normalize("NFC", text)
        chunks = [c for c in split_for_type(text) if c]
        if not chunks:
            return
        try:
            held = None
            for i, chunk in enumerate(chunks):
                try:
                    detail = await self.call("clip_set", {"text": chunk, "append": i > 0},
                                             timeout=CLIP_TIMEOUT_S)
                except DeviceError as e:
                    if "not allowed" in str(e) or "không rõ" in str(e) or "chỉ còn" in str(e):
                        raise DeviceError("the device firmware / PC agent cannot put text on "
                                          "the clipboard (needs the 2026-12-04 versions)") from None
                    raise
                m = _CLIP_OK.search(detail or "")
                held = int(m.group(1)) if m else None
            if held != utf16_len(text):
                raise DeviceError(f"the clipboard holds {held} characters, not "
                                  f"{utf16_len(text)}: nothing pasted")
            await self.call("hotkey", {"combo": "ctrl+v"})
            await asyncio.sleep(PASTE_SETTLE_S)
        finally:
            if not await self.clear_clipboard():
                log("không xoá được clipboard sau khi dán")
