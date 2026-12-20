"""主机边界复测。虚拟单调时钟和替身串口分别控制事件到达、调度及主动断开。"""

import asyncio
import threading
import time
from dataclasses import asdict, replace

import pytest
from hostsim import Service
from test_physical import A, B, Bench, forbid_real_devices, profile  # noqa: F401

from serial_mcp.runtime import Grant, Lease, Refusal, resolve
from serial_mcp.storage import Store
from serial_mcp.stream import check_rule, match

OK = {"kind": "line", "value": "OK"}


class ClockPort:
    """为单个服务入口提供确定性输入，不使用系统驱动或墙钟。"""

    def __init__(self, path):
        self.now = 0
        self.s = Service(Store(path), clock=lambda: self.now)

    async def open(self):
        key = (await self.s.call("A", "acquire", {"device": "SIM-A"}))["task"]
        self.t = self.s.tasks[key]
        return self.t

    async def call(self, tool, who="A", **args):
        return await self.s.call(who, tool, {"task": self.t.id, **args})

    async def wait(self, rule=OK, **args):
        work = asyncio.create_task(self.call("wait", match=rule, **args))
        await asyncio.sleep(0)
        return work

    def feed(self, at, data):
        self.now = at
        self.s.receive(self.t, data, at)


def test_identity_01_02(tmp_path):
    """四接口换号、缺字段、重复和双别名改绑。角色只从已批准绑定得出。"""

    async def run():
        h = Bench(tmp_path)
        h.devices = [
            A,
            B,
            replace(A, interface=3, name="COM918"),
            replace(B, interface=3, name="COM919"),
        ]
        for alias in ["bench", "other"]:
            h.s.access.confirm(profile(alias=alias), 60)
            assert (await h.call("bind", alias=alias, device=A.name))["ok"]
        rows = (await h.call("list", vid=A.vid, pid=A.pid, role="test"))["devices"]
        assert [r["name"] for r in rows] == [A.name]
        assert not (await h.call("list", role="other"))["devices"]
        h.devices[0] = replace(A, name="COM917")
        assert resolve(A, h.devices).name == "COM917"
        h.devices[0] = A
        for values in [
            [],
            [A, A],
            [replace(A, serial="")],
            [replace(A, container="bad")],
            [replace(B, location=A.location)],
        ]:
            with pytest.raises(Refusal):
                resolve(A, values)
        t = await h.start()
        try:
            assert not (await h.call("bind", alias="other", device=B.name))["ok"]
            h.s.access.confirm(profile(alias="other", identity=asdict(B)), 60)
            assert (await h.call("bind", alias="other", device=B.name))["code"] == "busy"
            assert h.s.bindings["other"] == A and t.tx == 0
            assert (await h.call("release"))["ok"]
            assert (await h.call("bind", alias="other", device=B.name))["previous"] == A.name
            h.s.access.path("other").unlink()
            assert len((await h.call("list", role="test"))["devices"]) == 1
        finally:
            await h.stop()

    asyncio.run(run())


def test_observers_01_05(tmp_path):
    """授权区间两端均验证，退出读者不改变控制权和另一读者的位置。"""

    async def run():
        h = Bench(tmp_path)
        t = await h.start()
        try:
            h.s.receive(t, bytes(range(16)))
            expiry = t.lease.expires
            for who in ("B", "C"):
                assert (await h.call("observe", who, start=11, end=15))["ok"]
            assert (await h.call("read", "B", limit=2))["hex"] == "0b0c"
            assert (await h.call("read", "C"))["hex"] == "0b0c0d0e"
            assert not (await h.call("read", "C"))["hex"]
            for verb, args in [
                ("send", {"data": "help"}),
                ("release", {}),
                ("cancel", {"operation": "other"}),
                ("read", {"start": 10}),
                ("export", {"start": 12, "end": 16, "epoch": t.epoch}),
            ]:
                assert not (await h.call(verb, "B", **args))["ok"]
            await h.call("_renew", "B")
            await h.call("_exit", "C")
            assert "C" not in t.readers and t.lease.expires == expiry and t.tx == 0
            assert (await h.call("read", "B"))["hex"] == "0d0e"
            assert (await h.call("read", start=10))["hex"] == "0a0b0c0d0e0f"
            assert not (await h.call("tasks", "B", state="ended"))["tasks"]
            assert "token" not in repr(await h.call("tasks", "B", state="active"))
            assert not (await h.call("read", "D"))["ok"]
            await h.call("release")
            h.profile["observe"] = False
            h.s.access.confirm(h.profile, 60)
            await h.start()
            assert not (await h.call("tasks", "D"))["tasks"]
            assert not (await h.call("status", "D"))["ok"]
        finally:
            await h.stop()

    asyncio.run(run())


def test_deadline_01_07(tmp_path):
    """越过多个保活周期，等号即拒绝；硬限、主动放弃和延迟派发独立观察。"""

    async def run():
        h = ClockPort(tmp_path)
        t = await h.open()
        await h.call("mark", pause_ms=240000)
        for ms in (59000, 118000, 177000):
            h.now = ms
            await h.s.call("A", "_renew", {})
            assert t.lease.expires == ms + 60000
        assert (await h.call("resume", device=t.device.name, epoch=t.epoch, feedback=True))["ok"]
        h.now = 236999
        await t.queue.acquire()
        queued = asyncio.create_task(h.call("send", data="PING"))
        await asyncio.sleep(0)
        h.now += 1
        t.queue.release()
        assert not (await queued)["ok"] and not t.driver.writes
        await h.s.call("A", "_renew", {})
        assert t.lease.state == "frozen"
        assert (await h.s.call("B", "acquire", {"device": "SIM-A"}))["code"] == "busy"
        h.now += 120000
        h.s.sweep()
        assert not h.s.tasks

    asyncio.run(run())
    for hard in [40, 500]:
        g = Grant("a", 1)
        lease = Lease(g, 60, hard, 60, 120)
        lease.freeze(10)
        assert lease.recover_until == min(130, hard)
        lease.refresh(lease.recover_until)
        assert lease.state == "ended"
        with pytest.raises(Refusal):
            lease.renew(g, 140)


def test_feedback_01_08(tmp_path):
    """三种人工占用策略，保存行号不等于读回成功。"""

    async def run():
        for offset in (-1, 0, 1):
            h = ClockPort(tmp_path)
            t = await h.open()
            await h.call("mark", pause_ms=90000)
            h.now = 50000
            await h.s.call("A", "_renew", {})
            h.feed(90000 + offset, b"1")
            args = {"device": t.device.name, "epoch": t.epoch, "feedback": True}
            result = await h.call("resume", **args)
            assert result["ok"] == (offset < 0)
            assert not (await h.call("resume", **args))["ok"]
            if offset < 0:
                assert (await h.call("send", data="PING"))["ok"]
            else:
                assert t.lease.reason == "human_timeout" and not t.lease.recover_until
            assert t.driver.writes == int(offset < 0)
        for cancel in (False, True):
            h = ClockPort(tmp_path)
            t = await h.open()
            assert (await h.call("capture", duration_ms=300))["ready"]
            await h.call("observe", "B")
            assert (await h.call("release"))["retained"]
            assert (await h.s.call("B", "acquire", {"device": "SIM-A"}))["code"] == "busy"
            h.feed(99, b"2")
            assert not (await h.call("cancel", "B", capture=True))["ok"]
            if cancel:
                assert (await h.call("cancel", capture=True))["last_saved"]
            else:
                h.now = 300
                h.s.sweep()
            assert not t.driver.opened
        h = ClockPort(tmp_path)
        t = await h.open()
        checkpoint = (2, t.device.key, t.epoch, 90)
        await h.call("release")
        new = await h.s.call("B", "acquire", {"device": "SIM-B"})
        other = h.s.tasks[new["task"]]
        assert other.device.key != checkpoint[1] and not t.driver.writes
        assert not (await h.call("resume", epoch=checkpoint[2], device=t.device.name, feedback=True))[
            "ok"
        ]
        await h.s.call("B", "release", {"task": other.id})
        t = await h.open()
        await h.call("observe", "B")
        await h.call("mark", pause_ms=75000)
        h.now = 59000
        await h.s.call("B", "_renew", {})
        assert t.lease.expires == 60000
        h.now = 75000
        h.s.sweep()
        assert not h.s.tasks and not t.driver.writes and checkpoint[0] == 2

    asyncio.run(run())


def test_pattern_02_03_04(tmp_path, monkeypatch):
    """把长正则阻塞在工作线程，验证独立读取仍能在其完成前返回。"""
    import serial_mcp.service as core

    raw = b"BOOK\r\nok\r\nOK\r\nlcm>"
    for kind, value, first in [("contains", "OK", 2), ("line", "OK", 10), ("prompt", "lcm>", 14)]:
        assert match(raw, {"kind": kind, "value": value}).start == first
    assert match(raw, {"kind": "exact", "value": "OK"}).end < 0
    assert match(raw, {"kind": "line", "value": "OK", "insensitive": True}).start == 6
    regex = {"kind": "regex", "value": "ID=[0-9][0-9]"}
    check_rule(regex)
    assert match(b"ID=42\n", regex).end == 5
    with pytest.raises(Refusal):
        check_rule({"kind": "regex", "value": "("})
    entered = threading.Event()
    released = threading.Event()

    def slow(*args):
        entered.set()
        released.wait(2)
        raise Refusal("search_limit")

    async def run():
        h = ClockPort(tmp_path)
        await h.open()
        await h.call("observe", "B")
        with monkeypatch.context() as m:
            m.setattr(core, "match", slow)
            work = await h.wait(regex)
            h.feed(1, b"ID=42\n")
            try:
                assert await asyncio.to_thread(entered.wait, 1)
                before = time.monotonic()
                assert (await h.call("read", "B"))["text"] == "ID=42\n"
                assert not work.done() and time.monotonic() - before < 1
            finally:
                released.set()
            assert (await work)["code"] == "search_limit"
        markers = [{"kind": "contains", "value": v} for v in ("OK", "ERR")]
        state = h.t.driver.writes
        denied = await h.wait({"kind": "any", "items": markers})
        h.feed(2, b"ERR ARGS\nlcm>")
        got = await denied
        assert got["ok"] and got["branch"] == 1 and h.t.driver.writes == state
        ordered = {
            "kind": "sequence",
            "items": [{"kind": "contains", "value": v} for v in ("cmd", "value", "OK", "ready>")],
        }
        for row, complete in [
            (b"cmd value OK ready>", True),
            (b"value cmd OK ready>", False),
            (b"cmd OK ready>", False),
        ]:
            assert (match(row, ordered).end >= 0) == complete
        both = {"kind": "all", "items": markers}
        assert match(b"OK\nERR\n", both).end < 0
        conflict = match(b"OK ERR\n", both)
        assert len(conflict.parts) == 2 and h.t.driver.writes == state
        assert {b"OK ERR\n"[a:b] for a, b in conflict.parts} == {b"OK", b"ERR"}

    asyncio.run(run())


def test_arrival_02_06_07_08(tmp_path):
    """分离回显、异步日志与新旧数据。没有设备关联号时，完成经核实的新会话后再独立采样。"""

    async def run():
        h = ClockPort(tmp_path)
        t = await h.open()
        t.driver.opened = False
        assert (await h.call("mark"))["code"] == "not_ready"
        t.driver.opened = True
        h.feed(1, b"OK\n")
        mark = await h.call("mark")
        pending = await h.wait(start=mark["start"])
        assert not pending.done() and not t.driver.writes
        h.feed(2, b"# log\nOK\n")
        assert (await pending)["match_start"] == 9

        def respond(data, receive):
            assert t.writing
            receive(b"PING\n# noise\nOK\nNEXT")
            assert t.pending
            return len(data)

        t.driver.write = respond
        r = await h.call("exchange", data="PING", match=OK)
        assert r["text"] == "PING\n# noise\nOK\n"
        assert (await h.call("read", start=r["end"]))["text"] == "NEXT"
        mark = await h.call("mark")
        assert (await h.call("send", data="PING"))["effect"] == "local_write_only"
        assert (await h.call("wait", start=mark["start"], match=OK))["ok"]

        def partial(data, receive):
            receive(b"O")
            h.now = 10
            return len(data)

        t.driver.write = partial
        pending = asyncio.create_task(h.call("exchange", data="PING", match=OK, gap_ms=10))
        await asyncio.sleep(0)
        h.feed(19, b"K\n")
        assert (await pending)["times"]["gap"] == 10
        await h.call("release")
        t = await h.open()
        args = {"data": "SILENT", "match": OK, "first_ms": 10}
        first = asyncio.create_task(h.call("exchange", **args))
        second = asyncio.create_task(h.call("exchange", **args))
        await asyncio.sleep(0)
        h.feed(30, b"heartbeat=41\nOK\n")
        assert (await first)["code"] == "first_timeout"
        assert (await second)["code"] == "resync_required"
        assert t.driver.writes == 1 and (await h.call("read"))["text"].startswith("heartbeat=41")
        assert not (await h.call("exchange", **args))["ok"]
        await h.call("release")
        fresh = await h.open()
        assert fresh.epoch != t.epoch
        # 模拟可信的复位交接，单凭 login 字样不构成同步。
        h.feed(33, b"boot-2\nlogin:\n")
        assert (await h.call("read"))["text"] == "boot-2\nlogin:\n"
        samples = []
        for n in (51, 62):

            def diag(data, receive, n=n):
                receive(f"# heartbeat=99\nheartbeat={n}\nOK\n".encode())
                return len(data)

            fresh.driver.write = diag
            r = await h.call("exchange", data="PING", match=OK)
            samples.append((r["start"], r["end"], r["operation"], r["text"].splitlines()[1]))
        assert [x[3] for x in samples] == ["heartbeat=51", "heartbeat=62"]
        assert samples[0][1] <= samples[1][0] and samples[0][2] != samples[1][2]
        assert match(b"heartbeat=5#noise\n1\n", {"kind": "line", "value": "heartbeat=51"}).end < 0

    asyncio.run(run())


def test_timing_02_10_11(tmp_path, monkeypatch):
    """排队、干扰、有效间隔、取消截止和零写续等均使用可复现时钟。"""

    async def run():
        h = ClockPort(tmp_path)
        t = await h.open()
        await t.queue.acquire()
        queued = asyncio.create_task(h.call("send", data="PING", total_ms=80))
        await asyncio.sleep(0)
        h.now = 80
        assert (await queued)["code"] == "total_timeout" and not t.driver.writes
        t.queue.release()
        for delta in (9, 10, 11):
            start = h.now
            rule = {
                "kind": "sequence",
                "items": [{"kind": "line", "value": "HEAD"}, {"kind": "line", "value": "END"}],
            }
            waiting = await h.wait(rule, first_ms=40, gap_ms=10, total_ms=80)
            h.feed(start + 39, b"HEAD\n")
            await h.call("read", start=0)
            h.feed(start + 43, b"# noise\n")
            with monkeypatch.context() as m:
                m.setattr(time, "time", lambda: -10000)
                h.feed(start + 39 + delta, b"END\n")
                out = await waiting
            assert out["code"] == ("ok" if delta < 10 else "gap_timeout")
        for delta in (39, 40, 41):
            base = h.now
            work = await h.wait(first_ms=40, operation="deadline")
            h.now = base + delta
            assert (await h.call("cancel", operation="deadline"))["ok"]
            assert (await work)["code"] == ("cancelled" if delta < 40 else "first_timeout")
        work = await h.wait(operation="paused", gap_ms=10, total_ms=40)
        h.feed(h.now + 1, b"O")
        await asyncio.sleep(0.001)
        assert not (await h.call("cancel", "B", operation="paused"))["ok"]
        await h.call("cancel", operation="paused")
        record = await work
        assert record["phase"] == "gap" and record["code"] == "cancelled"
        h.feed(h.now + 5, b"K\n")
        continuation = await h.call("wait", match=OK, continue_from="paused")
        assert continuation["ok"] and continuation["times"]["accepted"] == record["times"]["accepted"]
        assert not (await h.call("cancel", operation=continuation["operation"]))["ok"]
        assert not (await h.call("wait", match=OK, continue_from="paused"))["ok"]
        assert t.driver.writes == 0
        work = await h.wait(operation="stale", total_ms=20)
        await h.call("cancel", operation="stale")
        await work
        h.now += 20
        assert (await h.call("wait", match=OK, continue_from="stale"))["code"] == "budget_exhausted"
        assert t.driver.writes == 0

    asyncio.run(run())
