"""DEV-02 主机向量。补齐完整表示往返与清理前复核。"""

import pytest
from test_service import invoke, start
from test_storage import sample

from serial_mcp.service import Service, Simulated
from serial_mcp.storage import Refusal, Store
from serial_mcp.stream import Ring, encode, match


def test_split_02_02(tmp_path):
    """相同向量逐位置切开，原始字节、后缀和零写入均从独立观测点验证。"""
    raw = b"\x00\x55\xaa\x00\xff\x7e\x00"
    writes = []

    class Echo(Simulated):
        def write(self, data, receive):
            writes.append(data)
            receive(data[: self.cut])
            receive(data[self.cut :])
            return len(data)

    s = Service(Store(tmp_path), driver=Echo)
    key = start(s)
    driver = s.tasks[key].driver
    for mode, data in [("hex", "0055aa00ff7e00"), ("base64", "AFWqAP9+AA==")]:
        for cut in range(8):
            driver.cut = cut
            result = invoke(
                s, key, "exchange", format=mode, data=data, match={"kind": "length", "value": 7}
            )
            assert result["ok"] and result["written"] == 7 and result["end"] - result["start"] == 7
            assert bytes.fromhex(result["hex"]) == raw and writes[-1] == raw
    stream = Ring()
    stream.append(raw * 2)
    for kind, value, stop in [("length", 7, 7), ("hex", "AA 00", 4), ("until", "7e", 6)]:
        end = match(bytes(stream.data), {"kind": kind, "value": value}).end
        assert end == stop and stream.slice(end, stream.tail) == ((raw * 2)[stop:], [])
    for mode, bad in [("hex", "AG"), ("hex", "A"), ("base64", "AA"), ("base64", "**==")]:
        assert not invoke(s, key, "send", format=mode, data=bad)["ok"]
    for n in [-1, 0, 65537]:
        assert not invoke(
            s, key, "exchange", format="hex", data=raw.hex(), match={"kind": "length", "value": n}
        )["ok"]
    assert writes == [raw] * 16


def test_lines_02_01():
    """逐字节输入，不完整文字不成行。以具体字节而非工具自身的编码函数计算期望。"""
    for enc, b in [("utf-8", b"\xe4\xb8\xad"), ("gbk", b"\xd6\xd0")]:
        r = Ring()
        for byte in b + b"\r\nOK\r\nlcm>":
            r.append(bytes([byte]))
            data = bytes(r.data)
            a = match(data, {"kind": "line", "value": "中"}, enc)
            assert (a.end == len(b) + 2) == (len(data) >= len(b) + 2)
            p = match(data, {"kind": "prompt", "value": "lcm>"}, enc)
            assert (p.end == r.tail) == (len(data) == len(b) + 10)
    writes = []

    def record(text, ending="", encoding="utf-8"):
        writes.append(encode(text, encoding=encoding, ending=ending))

    for end in ("\r", "\n", "\r\n", "~", ""):
        record("A", end)
    record("A\r\n")
    record("A\r\n", "\r")
    with pytest.raises(UnicodeError):
        record("中", encoding="ascii")
    assert writes == [b"A\r", b"A\n", b"A\r\n", b"A~", b"A", b"A\r\n", b"A\r\n\r"]


def test_recheck_04_13(tmp_path):
    """复核到期快照、根目录与多种保护，不删除未登记内容。"""
    clock = [200]
    store = Store(tmp_path, retention=30, reserve=0, allow_cleanup=True, clock=lambda: clock[0])
    path = sample(store, "single", 15)
    rec = store.files[str(path)]
    clock[0] = 230
    assert store.cleanup("runner")["count"] == 1
    for reason in ["active", "critical", "issue", "pin", "formal"]:
        rec["reasons"] = [reason]
        preview = store.cleanup("runner")
        assert preview["count"] == 0 and reason in preview["details"][0]["reasons"]
    rec["reasons"] = ["pending", "critical", "pin", "unverified"]
    for reason in ("pin", "pending", "unverified", "critical"):
        assert store.cleanup("runner")["count"] == 0 and path.exists()
        rec["reasons"].remove(reason)
    for fault in ("not_due", "root", "permission", "missing", "expired", "identity"):
        plan = store.cleanup("runner")
        assert plan["count"] == 1
        if fault == "not_due":
            store.retention = 60
        if fault == "root":
            away = store.root.rename(tmp_path / "offline")
        if fault == "permission":
            store.allow_cleanup = False
        if fault == "missing":
            moved = path.rename(tmp_path / "hold")
        if fault == "expired":
            clock[0] += 60
        if fault == "identity":
            path.write_bytes(b"replacement")
        with pytest.raises(Refusal):
            store.cleanup("runner", plan["preview_id"])
        if fault == "root":
            away.rename(store.root)
        if fault == "missing":
            moved.rename(path)
        if fault == "identity":
            store.register(path, "run", [])
            clock[0] += 30
        assert path.exists()
        store.allow_cleanup = True
        store.retention = 30
    plan = store.cleanup("runner")
    assert path.exists()
    assert store.cleanup("runner", plan["preview_id"])["removed_bytes"] == 11 and not path.exists()
