"""How long a chat reply may be, whichever model writes it.

A reply runs to `max_reply_tokens`, then finishes the sentence it is in. Text is passed on a whole sentence at a time, so a reply
never stops part-way through one, even if the model itself is cut off. A single sentence may be at most `max_sentence_tokens`.

Only the words the person sees are counted, at about 4 characters a token. (The model's own max_tokens also covers its hidden
thinking, which can use up most of it and leave one short sentence or nothing, so that cap is only a generous safety net.)
"""
from __future__ import annotations

import re

CHARS_PER_TOKEN = 4
GO_ON = "\n\n*(That's the most I can fit in one reply. Ask me to go on if you want the rest.)*"
NO_ROOM = "I ran out of room before I could answer. Please ask again, perhaps about a smaller part."

# Notes the app itself added to a reply (this one and the wording used before). They are taken out of the history, so the model
# doesn't read them as its own words and copy them.
_NOTES = re.compile(r"\s*\*?\((?:That's the most I can fit in one reply|Cut off here to keep replies short)\.[^)]*\)\*?\s*")

# The end of a sentence: . ! ? or … with any closing quotes, brackets or bold marks, then a space; or the end of a line.
_END = re.compile(r"[.!?…]+[\"'”’)\]*_]*(?=\s)|\n")
# A full stop that doesn't end one: "vs.", "e.g.", "Op. 9", "m. 4", or a list number at the start of a line. ("no." and "C." are
# left out on purpose: "Mostly no." and "in the key of C." are ordinary endings here.)
_NOT_END = re.compile(r"(?:\b(?:vs|e\.g|i\.e|cf|approx|op|mm?|mr|mrs|dr)|(?:^|\n)\s*\d+)\.$", re.I)


def without_notes(text: str) -> str:
    """A reply from the history as the model wrote it. A reply that was nothing but the note becomes an ellipsis (it can't be empty)."""
    return _NOTES.sub("\n\n", text).strip() or "…"


class ReplyLimiter:
    def __init__(self, reply_tokens: int, sentence_tokens: int):
        self.reply_chars = reply_tokens * CHARS_PER_TOKEN
        self.sentence_chars = sentence_tokens * CHARS_PER_TOKEN
        self.sent = 0  # characters passed on so far
        self.full = False  # the limit is reached and there was more to say
        self._held = ""  # the sentence still being written
        self._last = ""  # the last line passed on

    def _next_end(self) -> int | None:
        """Where the first whole sentence in the held text ends, or None if it isn't finished yet."""
        for m in _END.finditer(self._held):
            if m.group() == "\n" or not _NOT_END.search(self._held[: m.end()]):
                return m.end() if m.end() <= self.sentence_chars else self._break()
        return self._break() if len(self._held) > self.sentence_chars else None

    def _break(self) -> int:
        """A sentence past its limit is broken after its last clause, or else its last word, that fits."""
        fits = self._held[: self.sentence_chars]
        for mark in ("; ", ", ", " "):
            at = fits.rfind(mark)
            if at > 0:
                return at + len(mark)
        return self.sentence_chars

    def _pass_on(self, end: int) -> str:
        """The next piece of the held text, or nothing (and `full`) once the reply has reached its limit."""
        piece, rest = self._held[:end], self._held[end:]
        # A line that introduces a list ("Here they are:") isn't a place to stop.
        if piece.strip() and self.sent >= self.reply_chars and not self._last.rstrip(" *_\n").endswith(":"):
            self.full, self._held = True, ""
            return ""
        self._held = rest
        self.sent += len(piece)
        self._last = piece if piece.strip() else self._last
        return piece

    def feed(self, text: str) -> str:
        """Take in more of the reply; returns the whole sentences that are ready to show."""
        out = ""
        if not self.full:
            self._held += text
            while not self.full and (end := self._next_end()) is not None:
                out += self._pass_on(end)
        return out

    def finish(self, cut_off: bool = False) -> str:
        """The end of the reply. `cut_off`: the model was stopped part-way, so a sentence it didn't finish is left out."""
        out = ""
        if cut_off and not self.full:
            if re.search(r"[.!?…][\"'”’)\]*_]*\s*$", self._held):
                out = self._pass_on(len(self._held))
            self._held, self.full = "", True
        elif self._held:
            out = self._pass_on(len(self._held))
        if self.full:
            out += GO_ON if self.sent else NO_ROOM
        return out
