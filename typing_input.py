"""Typing text of any length: the DEVICE types it key by key (BLE HID keyboard).

Nothing goes through the PC clipboard. The device turns Vietnamese letters into the
keys of the PC's input method (Unikey / EVKey) in the mode set on its web page (Telex
or VNI; "ascii" = no input method, Vietnamese refused): see the firmware's
components/ble_hid/src/vn_keys.c. The tone key of a Vietnamese word is typed at the END
of the word, so a word is never cut between two `type` calls (unless one word alone
is longer than a chunk).
"""
import re
import unicodedata

from screen import DeviceError

# The device takes at most 60 UTF-8 bytes per `type` call (AI_TYPE_MAX) and types
# ~120-180 ms a key (slow enough for the input method): 30 bytes keep a call short.
TYPE_MAX_BYTES = 30
TYPE_S_PER_BYTE = 0.4      # generous: Vietnamese letters add mark / tone keys
_JOINERS = {"‍", "️"}


class CannotType(DeviceError):
    """The device refused the text: a character its typing mode cannot type
    (Vietnamese with mode ascii, a symbol outside ASCII and Vietnamese)."""


def _split_long_word(word: str, max_bytes: int) -> list[str]:
    """A single word longer than a chunk, cut between characters (never before a
    combining mark or emoji joiner)."""
    out, cur = [], ""
    for i, ch in enumerate(word):
        stays = cur and (unicodedata.combining(ch) or ch in _JOINERS or cur[-1] in _JOINERS)
        if cur and len((cur + ch).encode("utf-8")) > max_bytes and not stays:
            out.append(cur)
            cur = ""
        cur += ch
    if len(cur.encode("utf-8")) > max_bytes:
        raise ValueError("không có điểm cắt an toàn")
    return out + [cur]


def split_for_type(text: str, max_bytes: int = TYPE_MAX_BYTES) -> list[str]:
    """Cut text (NFC) into chunks of at most max_bytes UTF-8 bytes at word boundaries
    (a word keeps the spaces after it), which typed one after another reproduce it
    exactly. Raises ValueError if no safe cut exists."""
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


class InputMixin:
    """Needs self.call(tool, args) (one device call, never retried)."""

    async def type_text(self, text: str) -> None:
        """Type a single line of text at the focus, key by key on the device. Stops
        at the first failing call: the caller must not press Enter on half a value."""
        for chunk in split_for_type(text):
            if not chunk:
                continue
            try:
                await self.call("type", {"text": chunk},
                                timeout=3 + TYPE_S_PER_BYTE * len(chunk.encode("utf-8")))
            except DeviceError as e:
                if "cannot type" in str(e):
                    raise CannotType(str(e)) from None
                raise
