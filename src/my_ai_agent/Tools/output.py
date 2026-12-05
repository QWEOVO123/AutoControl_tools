"""Bounded text pages with stable offsets for streaming command output."""

from dataclasses import dataclass
import re


OUTPUT_LIMIT = 256_000
LINE_BREAK = re.compile(r"([\r\n])")


def output_page(text, *, offset=0, has_more=False, dropped_chars=0, partial=""):
    return {
        "text": text, "next_offset": offset + len(text), "has_more": has_more,
        "dropped_chars": dropped_chars, "partial": partial,
    }


@dataclass
class OutputBuffer:
    text: str = ""
    dropped: int = 0
    line: str = ""
    carriage_return: bool = False
    line_dropped: int = 0

    def _commit(self, text):
        self.text += text
        excess = len(self.text) - OUTPUT_LIMIT
        if excess > 0:
            self.dropped += excess
            self.text = self.text[excess:]

    def append(self, text):
        if not text:
            return
        if "\r" not in text and not self.carriage_return and not self.line_dropped:
            complete, separator, tail = text.rpartition("\n")
            if separator and len(tail) <= OUTPUT_LIMIT:
                self._commit(self.line + complete + separator)
                self.line = tail
                return
        for piece in filter(None, LINE_BREAK.split(text)):
            if piece == "\n":
                self.finish("\n")
            elif piece != "\r":
                if self.carriage_return:
                    self.line = ""
                    self.line_dropped = 0
                self.line += piece
                if len(self.line) > OUTPUT_LIMIT:
                    self.line_dropped += len(self.line) - OUTPUT_LIMIT
                    self.line = self.line[-OUTPUT_LIMIT:]
            self.carriage_return = piece == "\r"

    def finish(self, ending=""):
        if self.line_dropped:
            self.dropped += len(self.text) + self.line_dropped
            self.text = ""
            self.line_dropped = 0
        self._commit(self.line + ending)
        self.line = ""
        self.carriage_return = False

    def read(self, offset, size):
        end = self.dropped + len(self.text)
        if not 0 <= offset <= end:
            raise ValueError("输出游标超出范围，请使用上次返回的 next_offset。")
        start = max(offset, self.dropped)
        text = self.text[start - self.dropped:start - self.dropped + size]
        return output_page(
            text, offset=start, has_more=start + len(text) < end,
            dropped_chars=start - offset, partial=self.line[-min(size, 500):],
        )
