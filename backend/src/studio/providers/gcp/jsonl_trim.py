"""Read a JSONL byte stream line by line, keeping only head and tail of long string values.

A single string value in a span row can be tens of MB, so lines are not collected whole: text
outside strings passes through and strings over `limit` characters become head and tail. Structure
is not interpreted, so field order and nesting do not matter.

Long strings that hold JSON (a span's `input`, `output` and `attrs`) are scanned as inner documents
and every inner string is cut to the same count, so the screen can still expand them. If the inner
text is not JSON or still exceeds `limit`, the outer string keeps head and tail only. A trimmed line
is valid only if the original was: undecodable strings become an invalid escape (`_BROKEN`).

Lines within the larger of `LOAD_CHARS` and `limit` are held whole. Longer lines hold one chunk,
the head, tail and inner fragment of one long string, and the reduced line.
"""

import codecs
import json
import re
from bisect import bisect_right
from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from contextlib import aclosing
from dataclasses import dataclass
from typing import Any

# Outside strings. Outer lines break at newlines.
_LINE_OUTSIDE = re.compile(r'[^"\n]*+')
# String body up to an escape boundary. `\u` must be grouped with four digits so it is not split.
# Newlines cannot appear inside JSON strings, so it stops there.
_BODY = re.compile(r'[^"\\\n]*+(?:(?:\\u[0-9a-fA-F]{4}|\\[^u\n])[^"\\\n]*+)*+')
# Without these characters the raw text is the decoded value. Control characters are left for
# `json.loads` to reject.
_ESCAPED = re.compile(r"[\\\x00-\x1f]")
# Length of the longest escape, `\uXXXX`. Less than this left at a chunk end waits for the next.
_ESCAPE_CHARS = 6
# Minimum characters kept per inner string. Needing less to fit gives up on the inner structure.
_MIN_KEEP = 64
# Text outside strings in the inner document plus short escape-free strings, passed at once as
# fixed raw text; a method call per short string was much slower than `json.loads`.
_DOC_OUTSIDE = re.compile(rf'(?:[^"]++|"[^"\\\n]{{0,{_MIN_KEEP}}}+")*+')
# Lines within this many characters are `json.loads`ed whole and cut (`_Lines`), faster than
# scanning. Parsed objects take several times the raw size, so it stays small for pod limits.
LOAD_CHARS = 1_000_000
# Value put where a string failed to decode. The invalid escape makes `json.loads` fail the line.
_BROKEN = '"\\q"'


@dataclass(frozen=True)
class Cut:
    """One cut string. `chars` is the original character count; the screen draws `input_chars`
    from it.

    When `json` is true only inner strings were shortened and the structure is intact. When false
    it is head-and-tail text that must not be parsed, even if it happens to be valid JSON.
    """

    chars: int
    json: bool


@dataclass(frozen=True)
class TrimmedLine:
    """One trimmed line. Strings in `json.loads(text)` matching the keys in `cut` were cut."""

    text: str
    cut: dict[str, Cut]


async def trim_lines(
    chunks: AsyncGenerator[bytes, None], limit: int, *, inner: bool = True
) -> AsyncIterator[TrimmedLine]:
    """Split byte chunks into lines and shorten string values over `limit` characters.

    With `inner` false, JSON inside long strings is not scanned, which saves most of the time for
    callers that never read long strings. Takes over closing `chunks`, so the GCS response closes
    at once when reading stops.
    """
    # Invalid bytes become replacement characters, so one byte does not discard the row's span.
    decode = codecs.getincrementaldecoder("utf-8")(errors="replace").decode
    lines = _Lines(limit, inner)
    async with aclosing(chunks) as stream:
        async for chunk in stream:
            for line in lines.feed(decode(chunk), final=False):
                yield line
    for line in lines.feed(decode(b"", final=True), final=True):
        yield line


def cut_text(text: str, limit: int) -> str:
    """Keep only head and tail when over `limit` characters; otherwise unchanged."""
    if len(text) <= limit:
        return text
    kept = _Kept(limit, limit)
    kept.add(text)
    return kept.render(limit)


def _marker(count: int) -> str:
    return f"…[{count:,} chars cut]…"


def _side(count: int, limit: int) -> int | None:
    """Characters to keep at each of head and tail of a string over `limit`.

    None when the cap cannot fit the marker; then only the first `limit` characters are kept, since
    a marker would make the value longer than the original.
    """
    room = limit - len(_marker(count))
    return room // 2 if room >= 2 else None


class _Kept:
    """The first `head_cap` and last `tail_cap` characters of one decoded string, plus its length.
    Fragments are joined only when needed; re-cutting the tail per fragment was slow."""

    __slots__ = ("_head", "_head_chars", "_tail", "_tail_chars", "count", "head_cap", "tail_cap")

    def __init__(self, head_cap: int, tail_cap: int) -> None:
        self.head_cap = head_cap
        self.tail_cap = tail_cap
        self._head: list[str] = []
        self._head_chars = 0
        self._tail: list[str] = []
        self._tail_chars = 0
        self.count = 0

    def add(self, piece: str) -> None:
        if not piece:
            return
        self.count += len(piece)
        if self._head_chars < self.head_cap:
            taken = piece[: self.head_cap - self._head_chars]
            self._head.append(taken)
            self._head_chars += len(taken)
        self._tail.append(piece)
        self._tail_chars += len(piece)
        if self._tail_chars > 2 * self.tail_cap:
            self._set_tail(self.tail()[-self.tail_cap :])

    def head(self) -> str:
        if len(self._head) > 1:
            self._head = ["".join(self._head)]
        return self._head[0] if self._head else ""

    def tail(self) -> str:
        if len(self._tail) > 1:
            self._tail = ["".join(self._tail)]
        return self._tail[0] if self._tail else ""

    def _set_tail(self, tail: str) -> None:
        self._tail = [tail]
        self._tail_chars = len(tail)

    def shrink(self, head_cap: int, tail_cap: int) -> None:
        """Lower the characters kept. Discarded characters cannot come back, so the caps must not
        exceed the current ones."""
        self.head_cap = head_cap
        self.tail_cap = tail_cap
        head = self.head()[:head_cap]
        self._head = [head]
        self._head_chars = len(head)
        self._set_tail(self.tail()[-tail_cap:])

    def size(self) -> int:
        """Characters to keep, from the length and caps alone, not from what the buffer holds.

        The buffer depends on how fragments arrived. Deciding `_Doc._halve` from it would cut the
        same line differently by chunk size.
        """
        return min(self.count, self.head_cap) + min(
            max(self.count - self.head_cap, 0), self.tail_cap
        )

    def render(self, limit: int) -> str:
        """A value within `limit` characters; over that, head and tail with the cut count between.

        Always shorter than the original, since the screen detects a cut by comparing with
        `input_chars` (`_truncated` in `span.py`). `limit` must not exceed `head_cap + tail_cap`.
        """
        if self.count <= limit:
            head = self.head()
            missing = self.count - len(head)
            return head + self.tail()[-missing:] if missing else head
        side = _side(self.count, limit)
        if side is None:
            return self.head()[:limit]
        tail = self.tail()[-side:]
        return self.head()[:side] + _marker(self.count - 2 * side) + tail


class _Decoder:
    """Decode raw fragments split at escape boundaries.

    A surrogate pair escape split across fragments would decode as two characters. A high
    surrogate at the end of a fragment is held and joined with the next; otherwise the character
    count is one too high.
    """

    __slots__ = ("high",)

    def __init__(self) -> None:
        self.high = ""

    def feed(self, raw: str) -> str:
        text = json.loads(f'"{raw}"') if _ESCAPED.search(raw) else raw
        if self.high:
            text = self.high + text
            self.high = ""
            if len(text) > 1 and "\udc00" <= text[1] <= "\udfff":
                pair = text[:2].encode("utf-16", "surrogatepass").decode("utf-16")
                text = pair + text[2:]
        if text and "\ud800" <= text[-1] <= "\udbff":
            self.high = text[-1]
            text = text[:-1]
        return text

    def flush(self) -> str:
        high, self.high = self.high, ""
        return high


class _Scanner:
    """Find string boundaries and pass them to `_outside` and `_string_*`, which subclasses get."""

    _outside_pattern = _DOC_OUTSIDE

    def __init__(self) -> None:
        self._in_string = False
        self._carry = ""

    def _scan(self, text: str, final: bool) -> None:
        if self._carry:
            text = self._carry + text
            self._carry = ""
        pos, end = 0, len(text)
        while pos < end:
            if not self._in_string:
                stop = self._outside_pattern.match(text, pos).end()
                if stop > pos:
                    self._outside(text[pos:stop])
                pos = stop
                if pos == end:
                    break
                if text[pos] == "\n":
                    self._newline()
                else:
                    self._in_string = True
                    self._string_start()
                pos += 1
                continue
            stop = _BODY.match(text, pos).end()
            if stop > pos:
                self._string_body(text[pos:stop])
            pos = stop
            if pos == end:
                break
            if text[pos] == '"':
                self._in_string = False
                self._string_end()
                pos += 1
            elif text[pos] == "\n":
                self._in_string = False
                self._string_broken()
                self._newline()
                pos += 1
            elif not final and end - pos < _ESCAPE_CHARS and "\n" not in text[pos:]:
                # An escape broke at the chunk end; join with the next chunk and retry. If a
                # newline follows, it is an invalid escape, not a break.
                self._carry = text[pos:]
                break
            else:
                # Invalid escape. Left in the raw text so decoding fails.
                self._string_body("\\")
                pos += 1
        if final and self._in_string:
            self._in_string = False
            self._string_broken()

    def _outside(self, text: str) -> None:
        raise NotImplementedError

    def _newline(self) -> None:
        raise NotImplementedError

    def _string_start(self) -> None:
        raise NotImplementedError

    def _string_body(self, raw: str) -> None:
        raise NotImplementedError

    def _string_end(self) -> None:
        raise NotImplementedError

    def _string_broken(self) -> None:
        raise NotImplementedError


class _Lines(_Scanner):
    """Outer lines, handled three ways by length.

    - Within `limit`: emitted as-is. Raw length is never less than decoded length, so the line
      has no string to shorten. Most span rows go here.
    - Within `LOAD_CHARS`: `json.loads` the whole line and cut in the object (`_load_line`).
      Faster than scanning, and memory can handle parsing at this size.
    - Longer: scanned without collecting. Text outside strings and short strings pass through
      raw; long strings get the value `_Long` shortened.
    """

    _outside_pattern = _LINE_OUTSIDE

    def __init__(self, limit: int, inner: bool) -> None:
        super().__init__()
        self._limit = limit
        self._inner = inner
        # The line so far without a newline, held until it exceeds the larger of `LOAD_CHARS` and
        # `limit`. A list, since concatenating would recopy per chunk.
        self._pending: list[str] = []
        self._pending_chars = 0
        # Scanning a line; drops back at the newline.
        self._scanning = False
        self._out: list[str] = []
        self._cut: dict[str, Cut] = {}
        self._raw: list[str] = []
        self._raw_chars = 0
        self._long: _Long | None = None
        self._ready: list[TrimmedLine] = []

    def feed(self, text: str, final: bool) -> Iterator[TrimmedLine]:
        held = max(self._limit, LOAD_CHARS)
        pos, end = 0, len(text)
        while pos < end:
            newline = text.find("\n", pos)
            if self._scanning:
                stop = end if newline == -1 else newline + 1
                self._scan(text[pos:stop], final=False)
                pos = stop
                continue
            stop = end if newline == -1 else newline
            if self._pending_chars + stop - pos > held:
                # Scan the held head first. This line takes the full scanning path.
                self._scanning = True
                self._scan(self._take_pending(), final=False)
                continue
            if newline == -1:
                self._pending.append(text[pos:])
                self._pending_chars += end - pos
                break
            self._pending.append(text[pos:newline])
            self._ready.append(self._whole(self._take_pending()))
            pos = newline + 1
        if final and self._pending:
            self._ready.append(self._whole(self._take_pending()))
        if final and self._scanning:
            self._scan("", final=True)
            self._newline()
        ready, self._ready = self._ready, []
        return iter(ready)

    def _take_pending(self) -> str:
        line = "".join(self._pending)
        self._pending = []
        self._pending_chars = 0
        return line

    def _whole(self, line: str) -> TrimmedLine:
        if len(line) <= self._limit:
            return TrimmedLine(line, {})
        return _load_line(line, self._limit, self._inner)

    def _outside(self, text: str) -> None:
        self._out.append(text)

    def _newline(self) -> None:
        self._ready.append(TrimmedLine("".join(self._out), self._cut))
        self._out = []
        self._cut = {}
        self._scanning = False

    def _string_start(self) -> None:
        self._raw = []
        self._raw_chars = 0
        self._long = None

    def _string_body(self, raw: str) -> None:
        if self._long is not None:
            self._long.feed(raw)
            return
        self._raw.append(raw)
        self._raw_chars += len(raw)
        # Raw text within the cap means the decoded value is too, so the raw text passes without
        # decoding.
        if self._raw_chars > self._limit:
            self._long = _Long(self._limit, self._inner)
            self._long.feed("".join(self._raw))
            self._raw = []

    def _string_end(self) -> None:
        if self._long is None:
            self._out.append('"' + "".join(self._raw) + '"')
            return
        result = self._long.finish()
        self._long = None
        if result is None:
            self._out.append(_BROKEN)
            return
        value, cut = result
        self._out.append(json.dumps(value, ensure_ascii=False))
        if cut is not None:
            self._cut[value] = cut

    def _string_broken(self) -> None:
        self._long = None
        self._raw = []
        self._out.append(_BROKEN)


class _Long:
    """One outer string that may exceed the cap. Holds head, tail and the inner document."""

    __slots__ = ("_broken", "_decoder", "_doc", "_kept", "_limit")

    def __init__(self, limit: int, inner: bool) -> None:
        self._limit = limit
        self._decoder = _Decoder()
        # The head is held up to the cap. If it ends within the cap, that is the whole value.
        self._kept = _Kept(limit, limit // 2 + 1)
        self._doc: _Doc | None = _Doc(limit) if inner else None
        self._broken = False

    def feed(self, raw: str) -> None:
        if self._broken:
            return
        try:
            text = self._decoder.feed(raw)
        except json.JSONDecodeError:
            self._broken = True
            return
        self._add(text)

    def _add(self, text: str) -> None:
        self._kept.add(text)
        if self._doc is not None and not self._doc.feed(text):
            self._doc = None
        # A head past the cap means the value will be cut; keep only what rendering uses.
        if self._kept.count > self._limit and self._kept.head_cap > self._kept.tail_cap:
            self._kept.shrink(self._kept.tail_cap, self._kept.tail_cap)

    def finish(self) -> tuple[str, Cut | None] | None:
        """(value, cut). cut is None within the cap. None if it could not be decoded."""
        if self._broken:
            return None
        self._add(self._decoder.flush())
        count = self._kept.count
        if count <= self._limit:
            return self._kept.head(), None
        doc = self._doc.finish() if self._doc is not None else None
        if doc is not None:
            return doc, Cut(count, json=True)
        return self._kept.render(self._limit), Cut(count, json=False)


def _load_line(line: str, limit: int, inner: bool) -> TrimmedLine:
    """Parse the whole line and cut strings over `limit`, by the same rule as `_Long` and `_Doc`.

    The result is reserialized, so whitespace and number notation in uncut parts may differ from
    the original; values are the same. If parsing fails the original is returned, so the caller's
    `json.loads` fails the same way.
    """
    try:
        row = json.loads(line)
    except ValueError:
        return TrimmedLine(line, {})
    cut: dict[str, Cut] = {}

    def visit(value: Any) -> Any:
        if isinstance(value, str):
            if len(value) <= limit:
                return value
            trimmed, one = _cut_loaded(value, limit, inner)
            cut[trimmed] = one
            return trimmed
        if isinstance(value, dict):
            return {key: visit(item) for key, item in value.items()}
        if isinstance(value, list):
            return [visit(item) for item in value]
        return value

    row = visit(row)
    if not cut:
        return TrimmedLine(line, {})
    return TrimmedLine(json.dumps(row, ensure_ascii=False), cut)


def cut_value(value: Any, limit: int, *, inner: bool = True) -> tuple[str, Cut | None]:
    """Write the value as JSON text, shortened like a long string in a line when over `limit`.

    Gives the result `trim_lines` would have for a value that used to arrive as a JSON string in a
    line, such as a span's `input` (`PrefixedInputs` in `span.py`).
    """
    text = json.dumps(value, ensure_ascii=False)
    if len(text) <= limit:
        return text, None
    if inner:
        fitted = _fit_loaded(value, limit)
        if fitted is not None:
            return fitted, Cut(len(text), json=True)
    return cut_text(text, limit), Cut(len(text), json=False)


def _cut_loaded(text: str, limit: int, inner: bool) -> tuple[str, Cut]:
    if inner:
        try:
            doc = json.loads(text)
        except ValueError:
            pass
        else:
            fitted = _fit_loaded(doc, limit)
            if fitted is not None:
                return fitted, Cut(len(text), json=True)
    return cut_text(text, limit), Cut(len(text), json=False)


def _choose_keep(
    counts: list[int], encoded: list[int], fixed: int, budget: int, high: int
) -> int | None:
    """Characters to keep per long string: the largest value whose result fits `budget`, or None.

    `counts` holds long string lengths in ascending order, `encoded` their encoded lengths, and
    `fixed` the rest. The estimate assumes the whole string's escape ratio, so the caller renders,
    subtracts any overflow from the budget and calls again.
    """
    whole = [0]
    for size in encoded:
        whole.append(whole[-1] + size)
    # Escape ratio summed from the end. Cut strings are at the end of the sorted order.
    ratio = [0.0] * (len(counts) + 1)
    for index in range(len(counts) - 1, -1, -1):
        ratio[index] = ratio[index + 1] + (encoded[index] - 2) / counts[index]

    def estimate(keep: int) -> float:
        split = bisect_right(counts, keep)
        return fixed + whole[split] + keep * ratio[split] + 2 * (len(counts) - split)

    low = _MIN_KEEP
    if high < low or estimate(low) > budget:
        return None
    while low < high:
        middle = (low + high + 1) // 2
        if estimate(middle) <= budget:
            low = middle
        else:
            high = middle - 1
    return low


# The value `_fit_loaded` puts in place of long strings. It encodes as `"\u0000"`, so the skeleton
# text can be split there. The same string elsewhere in the document is caught by a slot count
# mismatch.
_SLOT = "\x00"
_SLOT_ENCODED = json.dumps(_SLOT)


def _fit_loaded(doc: Any, limit: int) -> str | None:
    """Fit a parsed inner document within `limit`, by the same rule as `_Doc._fit`.

    The skeleton, with long strings as slots, is encoded once; rendering only inserts the cut
    strings. Keys are not cut.
    """
    longs: list[str] = []

    def strip(value: Any) -> Any:
        if isinstance(value, str):
            if len(value) <= _MIN_KEEP:
                return value
            longs.append(value)
            return _SLOT
        if isinstance(value, dict):
            return {key: strip(item) for key, item in value.items()}
        if isinstance(value, list):
            return [strip(item) for item in value]
        return value

    skeleton = strip(doc)
    if not longs:
        return None
    # `json.dumps` encodes in document order, so slots come out in the order they went into `longs`.
    pieces = json.dumps(skeleton, ensure_ascii=False).split(_SLOT_ENCODED)
    if len(pieces) != len(longs) + 1:
        return None
    fixed = sum(map(len, pieces))
    ordered = sorted(range(len(longs)), key=lambda index: len(longs[index]))
    counts = [len(longs[index]) for index in ordered]
    encoded = [len(json.dumps(longs[index], ensure_ascii=False)) for index in ordered]

    budget = limit
    while True:
        keep = _choose_keep(counts, encoded, fixed, budget, limit)
        if keep is None:
            return None
        parts = [pieces[0]]
        for text, piece in zip(longs, pieces[1:], strict=True):
            parts.append(json.dumps(cut_text(text, keep), ensure_ascii=False))
            parts.append(piece)
        rendered = "".join(parts)
        over = len(rendered) - limit
        if over <= 0:
            return rendered
        budget -= over


def _encoded_chars(kept: _Kept, cap: int) -> int:
    """Encoded length of `kept`. If not fully held, estimated from the kept head and tail's escape
    ratio."""
    if kept.count <= cap:
        return len(json.dumps(kept.render(cap), ensure_ascii=False))
    # The buffer's tail can exceed the cap depending on how fragments split. Using only the cap
    # keeps the cut of a line the same whatever the chunk size.
    sample = kept.head() + kept.tail()[-kept.tail_cap :]
    extra = len(json.dumps(sample, ensure_ascii=False)) - 2 - len(sample)
    return kept.count + 2 + round(extra * kept.count / max(len(sample), 1))


class _Doc(_Scanner):
    """A JSON document inside a long string, whose inner strings are shortened to one count to fit
    `limit`.

    Returns None if the fixed text alone exceeds `limit`, if it still exceeds at the minimum, or if
    the inner text is not JSON.
    """

    def __init__(self, limit: int) -> None:
        super().__init__()
        self._limit = limit
        self._keep = limit
        self._parts: list[str | _Kept] = []
        self._fixed: list[str] = []
        self._fixed_chars = 0
        self._kept: list[_Kept] = []
        self._held = 0
        self._raw: list[str] = []
        self._raw_chars = 0
        self._current: _Kept | None = None
        self._decoder = _Decoder()
        self._failed = False

    def feed(self, text: str) -> bool:
        """Consume one fragment. False when there is no need to look further."""
        self._scan(text, final=False)
        return not self._failed

    def finish(self) -> str | None:
        self._scan("", final=True)
        if self._failed:
            return None
        self._flush_fixed()
        rendered = self._fit()
        if rendered is None:
            return None
        try:
            json.loads(rendered)
        except json.JSONDecodeError:
            return None
        return rendered

    def _fit(self) -> str | None:
        """Render with the count `_choose_keep` picked; on overflow, lower the budget and repick."""
        ordered = sorted(self._kept, key=lambda kept: kept.count)
        counts = [kept.count for kept in ordered]
        # Each string holds `_keep` characters at head and tail, so up to `2 * _keep` can render.
        # Capping at `_keep` would keep less than the whole-line path (`_fit_loaded`).
        high = min(self._limit, 2 * self._keep)
        # Encoded length is known only for fully held strings. The rest are always cut and only
        # their ratio matters, so it is estimated from head and tail.
        encoded = [_encoded_chars(kept, high) for kept in ordered]

        budget = self._limit
        while True:
            keep = _choose_keep(counts, encoded, self._fixed_chars, budget, high)
            if keep is None:
                return None
            rendered = "".join(
                part if isinstance(part, str) else json.dumps(part.render(keep), ensure_ascii=False)
                for part in self._parts
            )
            over = len(rendered) - self._limit
            if over <= 0:
                return rendered
            budget -= over

    def _flush_fixed(self) -> None:
        if self._fixed:
            self._parts.append("".join(self._fixed))
            self._fixed = []

    def _add_fixed(self, text: str) -> None:
        self._fixed_chars += len(text)
        if self._fixed_chars > self._limit:
            self._fail()
            return
        self._fixed.append(text)

    def _outside(self, text: str) -> None:
        if not self._failed:
            self._add_fixed(text)

    def _newline(self) -> None:
        # Outside strings in the document, newlines are whitespace and never get here. Only
        # newlines inside strings arrive, and `_string_broken` right before already failed them.
        pass

    def _string_start(self) -> None:
        self._raw = []
        self._raw_chars = 0
        self._current = None

    def _string_body(self, raw: str) -> None:
        if self._failed:
            return
        if self._current is None:
            self._raw.append(raw)
            self._raw_chars += len(raw)
            # Raw length is never less than decoded length; raw within the minimum needs no cut.
            if self._raw_chars <= _MIN_KEEP:
                return
            self._current = _Kept(self._keep, self._keep)
            self._flush_fixed()
            self._parts.append(self._current)
            self._kept.append(self._current)
            raw = "".join(self._raw)
            self._raw = []
        try:
            text = self._decoder.feed(raw)
        except json.JSONDecodeError:
            self._fail()
            return
        self._hold(text)

    def _string_end(self) -> None:
        if self._failed:
            return
        if self._current is None:
            self._add_fixed('"' + "".join(self._raw) + '"')
            return
        self._hold(self._decoder.flush())
        self._current = None

    def _string_broken(self) -> None:
        self._fail()

    def _hold(self, text: str) -> None:
        assert self._current is not None
        before = self._current.size()
        self._current.add(text)
        self._held += self._current.size() - before
        while not self._failed and self._held > 2 * self._limit:
            self._halve()

    def _halve(self) -> None:
        self._keep //= 2
        if self._keep < _MIN_KEEP:
            self._fail()
            return
        self._held = 0
        for kept in self._kept:
            kept.shrink(self._keep, self._keep)
            self._held += kept.size()

    def _fail(self) -> None:
        """No need to look further. Release what is held so memory is not kept until the outer
        string ends."""
        self._failed = True
        self._parts = []
        self._fixed = []
        self._kept = []
        self._raw = []
        self._current = None
