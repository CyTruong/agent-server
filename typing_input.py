"""Typing text of any length through the one-line device protocol.

The PC agent types by clipboard paste (Unicode), but one command line holds at
most 95 bytes, so the text is pasted in chunks that reproduce it exactly.
"""
import unicodedata

# The firmware's command line holds 95 bytes including "type ", and truncates
# silently beyond that.
TYPE_MAX_BYTES = 90
_JOINERS = {"‍", "️"}


def _can_split_before(text: str, i: int) -> bool:
    """The PC agent trims each command, so a space at a chunk edge would be lost;
    a combining mark or emoji joiner must stay with the character before it."""
    before, after = text[i - 1], text[i]
    return not (before.isspace() or after.isspace() or unicodedata.combining(after)
                or before in _JOINERS or after in _JOINERS)


def split_for_type(text: str, max_bytes: int = TYPE_MAX_BYTES) -> list[str]:
    """Cut text into chunks of at most max_bytes UTF-8 bytes that, pasted one after
    another, reproduce it exactly. Raises ValueError if no safe cut exists."""
    text = unicodedata.normalize("NFC", text)
    chunks, start, used, last_ok = [], 0, 0, 0
    i = 0
    while i < len(text):
        size = len(text[i].encode("utf-8"))
        if i > start and _can_split_before(text, i):
            last_ok = i
        if used + size > max_bytes:
            if last_ok <= start:
                raise ValueError("không có điểm cắt an toàn")
            chunks.append(text[start:last_ok])
            start, used, i = last_ok, 0, last_ok
            continue
        used += size
        i += 1
    chunks.append(text[start:])
    return chunks


class InputMixin:
    """Needs self.call(tool, args) (one device call, never retried)."""

    async def type_text(self, text: str) -> None:
        """Paste a single line of text at the focus. Stops at the first failing
        chunk (DeviceError): the caller must not press Enter on half a value."""
        for chunk in split_for_type(text):
            if chunk:
                await self.call("type", {"text": chunk})
