"""补充受控主机判据。测试的所有端口由内存工厂产生。"""

import asyncio
import threading
import time

import pytest
from lcm_fixture import diag_pair, switches
from test_physical import A, Bench, forbid_real_devices, memory_port  # noqa: F401

from serial_mcp.review import ManualStep, recovery
from serial_mcp.runtime import Grant, Lease, Refusal
from serial_mcp.stream import check_rule, match


def test_late_open_01_04_09(tmp_path):
    """@brief 操作超时后仍独占预留项，迟到句柄被准确关闭。"""
    opened = []
    release = threading.Event()

    def delayed(**config):
        port = memory_port(**config)
        opened.append(port)
        original = port.open

        def late():
            release.wait(2)
            original()

        port.open = late
        return port

    async def run():
        h = Bench(tmp_path, factory=delayed)
        h.s.open_timeout = 0.08
        assert (await h.call("bind", device=A.name, alias="bench"))["ok"]
        try:
            assert (await h.call("acquire", device="bench"))["code"] == "open_timeout"
            assert (await h.call("acquire", "B", device="bench"))["code"] == "busy"
        finally:
            release.set()
        await asyncio.wait_for(asyncio.gather(*h.s.pending_open.values()), 1)
        assert len(opened) == 1 and not opened[0].is_open
        assert not h.s.tasks and not h.s.opening and not h.s.owners

    asyncio.run(run())


def test_hung_writer_02_11(tmp_path):
    """@brief 驱动拒绝取消时，及时返回未知副作用并保留仲裁到旧写结束。"""

    async def run():
        h = Bench(tmp_path)
        t = await h.start()
        finish = threading.Event()

        def hold(data):
            finish.wait(3)
            return len(data)

        t.driver.port.write = hold
        t.driver.port.cancel_write = lambda: None
        try:
            out = await asyncio.wait_for(h.call("send", data="READ\r\n", write_ms=70), 1)
            assert out["effect"] == "unknown" and out["code"] == "write_timeout"
            assert (await h.call("acquire", "B", device="bench"))["code"] == "busy"
        finally:
            finish.set()
        await t.driver.tx_pending
        h.s.sweep()
        assert not h.s.tasks and not t.driver.port.is_open

    asyncio.run(run())


def test_parallel_01_02_04_05_07(tmp_path):
    """@brief 并行恢复仅一个成功，旧执行者无法使用原任务号写入。"""

    async def run():
        h = Bench(tmp_path)
        t = await h.start()
        try:
            args = {"epoch": t.epoch, "device": A.name}
            assert not (await h.call("resume", "B", **args))["ok"]
            assert (await h.call("bind", alias="bench", device=A.name))["code"] == "busy"
            await h.call("_exit")
            pair = await asyncio.gather(*(h.call("resume", who, **args) for who in ("B", "C")))
            assert sum(r["ok"] for r in pair) == 1 and t.lease.generation == 2
            assert not (await h.call("send", data="READ\r\n"))["ok"] and t.tx == 0
            winner = "B" if pair[0]["ok"] else "C"
            r = await h.call(
                "exchange", winner, data="READ\r\n", match={"kind": "line", "value": "READ"}
            )
            assert r["text"] == "READ\r\n" and t.tx == 6
        finally:
            await h.stop()

    asyncio.run(run())


def test_duration_01_07():
    """@brief 分开验证续租、写与恢复时钟，过期等号不豁免。"""
    for delta in (-1, 0, 1):
        for action in ("renew", "check", "resume"):
            grant = Grant("A", 1)
            lease = Lease(grant, 60, 999, 60, 120)

            def submit(which, held, old, offset):
                if which == "resume":
                    held.freeze(60)
                    return held.resume("B", 180 + offset, True)
                return getattr(held, which)(old, 60 + offset)

            if delta < 0:
                submit(action, lease, grant, delta)
                assert lease.expires == {"check": 60, "renew": 119, "resume": 239}[action]
            else:
                with pytest.raises(Refusal):
                    submit(action, lease, grant, delta)
                assert lease.grant is None


def test_matching_02_03_04():
    """@brief 矛盾标志保留各自字节，业务层拒绝判优。受限表达式不能无限占用。"""
    rule = {"kind": "all", "items": [{"kind": "contains", "value": v} for v in ("OK", "ERR")]}
    assert match(b"OK\nERR\n", rule).end < 0
    raw = b"OK ERR\n"
    hit = match(raw, rule)
    assert [raw[a:b] for a, b in hit.parts] == [b"OK", b"ERR"]
    assert hit.end == len(raw)
    rule = {"kind": "regex", "value": "a+a+a+b"}
    check_rule(rule)
    begin = time.monotonic()
    with pytest.raises(Refusal, match="search_limit"):
        match(b"a" * 32000, rule)
    assert time.monotonic() - begin < 1


def test_history_04_14():
    """@brief 缺口仅可从唯一且一致的原件恢复，放大比独立复算。"""
    source = list(enumerate("abcdef", 1))
    for originals, missing in [(source, []), ([], [3]), ([(3, "x")], [3]), (source + source, [3])]:
        row = recovery(source, source[:2] + source[3:], originals, 1000, 4500)
        assert row["unresolved"] == missing and row["amplification"] == 4.5


def test_diagnosis_05_04():
    """@brief 单窗、同启动、同认证、独立操作与可信区间缺一不可。"""
    first = {
        "boot": "v",
        "epoch": 1,
        "login": 1,
        "op": "a",
        "start": 2,
        "end": 28,
        "data": "heartbeat=100\r\nOK\r\nlcm> ",
        "valid": True,
        "times": (0, 20),
    }
    second = first | {
        "op": "b",
        "start": 28,
        "end": 54,
        "data": "heartbeat=110\r\nOK\r\nlcm> ",
        "times": (1020, 1050),
    }
    assert diag_pair(first, second) == (10, True)
    for changes in [
        {"boot": "w"},
        {"epoch": 2},
        {"login": 2},
        {"op": "a"},
        {"start": 10},
        {"valid": False},
        {"times": (700, 1800)},
        {"data": "heartbeat=110"},
        {"data": second["data"] * 2},
        {"data": "heartbeat=4294967296\r\nOK\r\nlcm> "},
    ]:
        assert diag_pair(first, second | changes) is None


def test_indicators_05_07_09():
    """@brief 逐行独立反馈，读数必须在复电后取得。两灯的恢复另取样本。"""
    completed = []
    for folded in range(16):
        epoch = f"boot{folded}"
        row = ManualStep(epoch, 100, 60)
        reading = switches(f"{folded:04b}"[::-1])
        assert row.assess(14, epoch, 101, reading, folded) == "通过"
        completed.append(folded)
        with pytest.raises(Refusal):
            row.assess(14, epoch, 101, reading, folded)
    assert completed == list(range(16))
    for sample in [(1, 0), (0, 1), (1, 1), (0, 0), None]:
        row = ManualStep("session", 1, 100)
        assert row.assess(90, "session", 2, sample, (1, 0)) == (
            "受阻" if sample is None else "通过" if sample == (1, 0) else "失败"
        )
    for sample in [(1, 0), (0, 0)]:
        ok = sample == (0, 0)
        assert ManualStep("after", 1, 90).assess(30, "after", 3, sample, (0, 0)) == (
            "通过" if ok else "失败"
        )


def test_action_scope_03_04_05_10(tmp_path):
    """@brief 未知字段不回显，高风险动作一次确认只允许一次实际写入。"""
    from test_physical import profile

    from serial_mcp.approval import check_profile

    with pytest.raises(Refusal):
        check_profile(profile(unexpected=True))

    async def run():
        h = Bench(tmp_path, level=3, actions=[{"text": "READ", "risk": 3, "confirmed": True}])
        t = await h.start()
        try:
            assert (await h.call("send", data="READ"))["ok"]
            assert (await h.call("send", data="READ"))["code"] == "confirmation_spent"
            assert t.tx == 4
        finally:
            await h.stop()

    asyncio.run(run())


def test_approval_03_01(tmp_path, monkeypatch):
    """@brief 禁用真实凭据入口，只向合成提供方核对当前账户名、类型和字段编码。"""
    import win32cred

    from serial_mcp.approval import credential

    def sample(key, kind, flags):
        assert key == "serial-mcp/Fake" and kind == win32cred.CRED_TYPE_GENERIC and flags == 0
        return {"UserName": "A", "CredentialBlob": "测试".encode("utf-16-le")}

    monkeypatch.setattr(win32cred, "CredRead", sample)
    assert credential("Fake", "account") == "A"
    assert credential("Fake", "password") == "测试"
