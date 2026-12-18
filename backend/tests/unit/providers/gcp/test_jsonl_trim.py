import json
import tracemalloc

import pytest

from studio.providers.gcp import jsonl_trim
from studio.providers.gcp.jsonl_trim import Cut, cut_text, trim_lines


@pytest.fixture(autouse=True, params=["load", "scan"])
def path(request, monkeypatch):
    """Run every test on both the whole-line path and the scanning path so they keep the same
    rules."""
    if request.param == "scan":
        monkeypatch.setattr(jsonl_trim, "LOAD_CHARS", 0)
    return request.param


async def _chunks(data: bytes, size: int):
    for start in range(0, len(data), size):
        yield data[start : start + size]


async def _trim(data: bytes, limit: int, size: int = 64 * 1024):
    return [line async for line in trim_lines(_chunks(data, size), limit)]


def _jsonl(*rows) -> bytes:
    return "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows).encode()


async def test_a_line_within_the_limit_comes_through_unchanged():
    data = _jsonl({"span_id": "a", "input": "짧은 본문"}, {"span_id": "b", "input": None})

    lines = await _trim(data, limit=1_000)

    assert [json.loads(line.text) for line in lines] == [
        {"span_id": "a", "input": "짧은 본문"},
        {"span_id": "b", "input": None},
    ]
    assert [line.cut for line in lines] == [{}, {}]


async def test_a_long_plain_string_keeps_its_head_and_tail_and_its_length():
    text = "가" * 500 + "나" * 2_000 + "다" * 500
    data = _jsonl({"span_id": "a", "input": text, "attrs": "{}"})

    [line] = await _trim(data, limit=1_000)

    row = json.loads(line.text)
    assert row["span_id"] == "a"
    assert row["attrs"] == "{}"
    value = row["input"]
    assert line.cut == {value: Cut(chars=3_000, json=False)}
    assert len(value) <= 1_000
    head, _, tail = value.partition("…[")
    assert head == "가" * len(head)
    assert tail.endswith("다" * 400)
    # The count written in the middle plus the kept head and tail is the original length.
    shown = len(head) + len(tail.split("]…", 1)[1])
    assert f"…[{3_000 - shown:,} chars cut]…" in value


async def test_json_inside_a_long_string_keeps_its_structure():
    """`input` is a string holding JSON; only inner strings shrink, so the screen can still expand
    it."""
    messages = [{"role": "user", "content": "x" * 3_000}, {"role": "assistant", "content": "ok"}]
    data = _jsonl({"input": json.dumps(messages)})

    [line] = await _trim(data, limit=1_000)

    value = json.loads(line.text)["input"]
    assert line.cut[value] == Cut(chars=len(json.dumps(messages)), json=True)
    inner = json.loads(value)
    assert [one["role"] for one in inner] == ["user", "assistant"]
    assert inner[1]["content"] == "ok"
    assert " chars cut]" in inner[0]["content"]
    assert len(value) <= 1_000


async def test_a_json_string_inside_a_long_string_keeps_almost_the_whole_budget():
    """`harbor/spans.py` stores plain-text output as a JSON string too, and one can use nearly all
    of the limit."""
    data = _jsonl({"output": json.dumps("y" * 5_000)})

    [line] = await _trim(data, limit=1_000)

    inner = json.loads(json.loads(line.text)["output"])
    assert inner.startswith("y" * 400)
    assert inner.endswith("y" * 400)


async def test_inner_off_cuts_a_long_string_to_head_and_tail_without_reading_its_json():
    messages = [{"role": "user", "content": "x" * 3_000}]
    data = _jsonl({"input": json.dumps(messages)})

    lines = [line async for line in trim_lines(_chunks(data, 4096), 1_000, inner=False)]

    value = json.loads(lines[0].text)["input"]
    assert lines[0].cut[value] == Cut(chars=len(json.dumps(messages)), json=False)


async def test_json_whose_structure_alone_passes_the_limit_falls_back_to_head_and_tail():
    data = _jsonl({"input": json.dumps(list(range(2_000)))})

    [line] = await _trim(data, limit=1_000)

    value = json.loads(line.text)["input"]
    assert line.cut[value].json is False
    assert value.startswith("[0, 1, 2")


async def test_a_head_and_tail_that_happen_to_parse_are_still_marked_as_text():
    """If both head and tail cut inside inner strings, the remaining text can be valid JSON.

    Parsing it would draw an array missing its middle items as if complete, so `json` must be
    false for the caller to keep it as text.
    """
    inner = json.dumps([{"content": "z" * 40} for _ in range(400)])
    data = _jsonl({"input": inner})

    [line] = await _trim(data, limit=1_000)

    value = json.loads(line.text)["input"]
    assert line.cut[value].json is False
    assert isinstance(json.loads(value), list)


@pytest.mark.parametrize("size", [1, 3, 7, 4096])
async def test_escapes_and_multibyte_characters_split_across_chunks(size):
    text = ('따옴표" 역슬래시\\ 줄\n 탭\t 이모지😀 \u0001 é' * 200) + "끝"
    data = _jsonl({"input": text})
    escaped = json.dumps({"input": text}).encode() + b"\n"

    for raw in (data, escaped):
        [line] = await _trim(raw, limit=500, size=size)
        value = json.loads(line.text)["input"]
        assert line.cut[value].chars == len(text)
        assert value.endswith("끝")


async def test_the_same_line_is_cut_the_same_way_however_it_is_chunked():
    """If shrinking inner strings depended on chunk boundaries, the same span would differ per
    read."""
    inner = json.dumps([{"content": f"{i}" + "w\\" * (300 + i)} for i in range(40)])
    data = _jsonl({"input": inner})

    results = [await _trim(data, limit=8_000, size=size) for size in (1, 7, 4096)]

    assert results[0] == results[1] == results[2]
    value = json.loads(results[0][0].text)["input"]
    assert results[0][0].cut[value].json is True


async def test_a_line_over_load_chars_keeps_as_much_inner_text_as_a_short_line():
    """A line over `LOAD_CHARS` takes the scanning path but keeps as much of the same `input`."""
    messages = json.dumps([{"role": "user", "content": "x" * 20_000} for _ in range(9)])
    short = _jsonl({"input": messages})
    long = _jsonl({"input": messages, "output": "y" * 1_100_000})

    [alone] = await _trim(short, limit=65_536)
    [beside] = await _trim(long, limit=65_536)

    assert json.loads(beside.text)["input"] == json.loads(alone.text)["input"]


async def test_invalid_utf8_is_replaced_instead_of_dropping_the_line():
    [line] = await _trim(b'{"input": "ok\xff"}\n', limit=100)

    assert json.loads(line.text) == {"input": "ok\ufffd"}


async def test_a_broken_long_string_breaks_only_its_own_line():
    broken = b'{"input": "' + b"a" * 2_000 + b'\\x"}\n'
    data = broken + _jsonl({"span_id": "next"})

    lines = await _trim(data, limit=500)

    with pytest.raises(json.JSONDecodeError):
        json.loads(lines[0].text)
    assert json.loads(lines[1].text) == {"span_id": "next"}


async def test_a_line_without_a_trailing_newline_is_still_read():
    [line] = await _trim(b'{"input": "' + b"b" * 2_000 + b'"}', limit=500)

    assert json.loads(line.text)["input"].startswith("b")


async def test_memory_stays_flat_however_long_the_line_is():
    """Lines are not buffered; reading a 20MB line stays within a few times the limit in memory."""
    inner = json.dumps(
        [{"role": "tool", "content": '출력 "따옴표"\n' * 50} for _ in range(20_000)],
        ensure_ascii=False,
    )
    data = _jsonl({"span_id": "big", "input": inner})
    assert len(data) > 20_000_000

    tracemalloc.start()
    try:
        lines = await _trim(data, limit=65_536)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert json.loads(lines[0].text)["span_id"] == "big"
    assert peak < 8_000_000


async def test_stopping_early_closes_the_chunk_stream():
    closed = []

    async def chunks():
        try:
            yield _jsonl({"a": 1}, {"a": 2})
            yield _jsonl({"a": 3})
        finally:
            closed.append(True)

    lines = trim_lines(chunks(), 100)
    assert json.loads((await anext(lines)).text) == {"a": 1}
    await lines.aclose()

    assert closed == [True]


def test_cut_text_is_always_shorter_than_the_original():
    assert cut_text("abc", 10) == "abc"
    assert len(cut_text("x" * 100, 50)) <= 50
    # Below the room for the marker only the head is kept, since the marker would make it longer.
    assert cut_text("abcdefgh", 3) == "abc"
