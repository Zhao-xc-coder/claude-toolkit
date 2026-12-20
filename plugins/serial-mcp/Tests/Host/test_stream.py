"""P3 使用固定字节表，逐切点检查，断言与实现独立。"""

import pytest

from serial_mcp.runtime import Refusal
from serial_mcp.stream import Budget, Ring, check_rule, encode, match


@pytest.mark.parametrize("enc,ch", [("utf-8", "E4 B8 AD"), ("gbk", "D6 D0")])
def test_split_02_01(enc, ch):
    """同一消息跨任意字节边界。"""
    line = bytes.fromhex(ch) + b"\r\nOK\r\nlcm>"
    rule = {
        "kind": "sequence",
        "items": [
            {"kind": "line", "value": "中"},
            {"kind": "line", "value": "OK"},
            {"kind": "contains", "value": "lcm>"},
        ],
    }
    check_rule(rule, enc)
    for n in range(len(line) + 1):
        assert (match(line[:n], rule, enc).end >= 0) == (n == len(line))
        r = Ring()
        for part in (line[:n], line[n:] + b"NEXT"):
            r.append(part)
        hit = match(bytes(r.data), rule, enc)
        assert hit.end == len(line) and r.slice(hit.end, r.tail) == (b"NEXT", [])
    for end in ["\r", "\n", "\r\n", "~", ""]:
        assert encode("A", ending=end) == b"A" + end.encode("ascii")
    with pytest.raises(UnicodeEncodeError):
        encode("中", encoding="ascii")


def test_binary_02_02():
    """零值不截断，余量不丢失。"""
    raw = b"\x00U\xaa\x00\xff~\x00"
    assert encode("0055aa00ff7e00", "hex") == encode("AFWqAP9+AA==", "base64") == raw
    for kind, v, end in [("length", 7, 7), ("hex", "AA00", 4), ("until", "7e", 6)]:
        rule = {"kind": kind, "value": v}
        check_rule(rule)
        for i in range(8):
            assert (match(raw[:i], rule).end >= 0) == (i >= end)
        assert match(raw * 2, rule).end == end
    for mode, v in [("hex", "ABZ"), ("base64", "aaa"), ("bad", "A")]:
        with pytest.raises((ValueError, Refusal)):
            encode(v, mode)
    with pytest.raises(Refusal):
        encode("00", "hex", ending="\n")


def test_text_02_03():
    """行、末尾提示符及受限表达式。"""
    stream = b"BOOK\r\nok\r\nOK\r\nlcm>"
    for kind, v, start in [
        ("contains", "OK", 2),
        ("exact", "OK", -1),
        ("line", "OK", 10),
        ("prompt", "lcm>", 14),
    ]:
        assert match(stream, {"kind": kind, "value": v}).start == start
    assert match(stream, {"kind": "line", "value": "OK", "insensitive": True}).start == 6
    assert match(b"message lcm>", {"kind": "prompt", "value": "lcm>"}).end == -1
    rule = {"kind": "regex", "value": "ID=[0-9][0-9]"}
    check_rule(rule)
    assert match(b"ID=42", rule).end == 5
    with pytest.raises(Refusal):
        match(b"x" * 65537, rule)
    for kind, v in [
        ("regex", "["),
        ("regex", "(.*)"),
        ("regex", "a*"),
        ("length", 0),
        ("hex", " "),
        ("unknown", "x"),
    ]:
        with pytest.raises(Refusal):
            check_rule({"kind": kind, "value": v})


def test_scope_02_04():
    """组合匹配不能跨消息拼接。"""
    a, b = [{"kind": "contains", "value": k} for k in ("OK", "ERR")]
    assert match(b"ERR ARGS\nok", {"kind": "any", "items": [a, b]}).branch == 1
    assert match(b"X", {"kind": "any", "items": [a, b]}).end == -1
    with pytest.raises(Refusal):
        match(b"OK", {"kind": "any", "items": [a, a]})
    assert match(b"ERR OK", {"kind": "sequence", "items": [a, b]}).end == -1
    assert match(b"OK ERR", {"kind": "sequence", "items": [a, b]}).end == 6
    both = {"kind": "all", "items": [a, b]}
    assert match(b"OK\nERR\n", both).end == -1
    assert match(b"OK ERR\nother", both).end == 7
    assert match(b"OK ERR", both).end == -1


@pytest.mark.parametrize("phase,offset,span", [("write", 60, 20), ("first", 40, 40), ("gap", 70, 10)])
def test_boundary_02_10(phase, offset, span):
    """截止前、等于截止、截止后，验证最早者优先。"""
    opts = {"total_ms": 80, "write_ms": 20, "first_ms": 40, "gap_ms": 10}
    budget = Budget(0, opts)
    assert budget.expired(80) == ("total_timeout",)
    budget.enter(phase, 0)
    assert not budget.expired(span - 1)
    for t in [span, span + 1, 81]:
        assert budget.expired(t) == (phase + "_timeout",)
    budget.enter(phase, offset)
    assert budget.expired(80) == ("total_timeout", phase + "_timeout")
    budget.enter(phase, offset + 1)
    assert budget.expired(80) == ("total_timeout",)
    with pytest.raises(Refusal):
        Budget(0, {"gap_ms": 0})


def test_ring_02_09():
    """缓存覆盖报告绝对范围。"""
    r = Ring(8)
    for n in range(0, 12, 3):
        r.append(bytes(range(n, n + 3)))
    assert r.slice(0, 7) == (bytes([4, 5, 6]), [0, 4])
    assert r.slice(0, 1) == (b"", [0, 1])
    assert r.slice(10, 12) == (bytes([10, 11]), [])
    with pytest.raises(Refusal):
        r.slice(5, 13)
