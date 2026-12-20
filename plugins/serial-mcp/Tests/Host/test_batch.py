"""dev5 直连授权分离。使用独立临时批准与驱动替身，不调用操作系统串口。"""

import asyncio
import sys

import pytest
from test_direct import Recorder, direct
from test_physical import forbid_real_devices  # noqa: F401

from serial_mcp import approval
from serial_mcp.runtime import Refusal
from serial_mcp.service import Service
from serial_mcp.storage import Store, atom

SCOPE = {"device": "COM5", "project": "host", "batch": "run1"}
READ = {"text": "READ", "risk": 1}
CHANGE = {"text": "TEMP", "risk": 2}
HIGH = {"text": "SAVE", "risk": 3, "confirmed": True}
SPECIAL = {"text": "FINAL", "risk": 4, "confirmed": True, "special": True}


def bench(path):
    """@brief 即使测试误调用发现也必须失败。"""
    trace = []
    return Service(
        Store(path, reserve=0),
        driver=lambda: Recorder(trace),
        discover=lambda: pytest.fail("enumeration"),
    ), trace


def test_passive_01_17(tmp_path):
    async def run():
        s, trace = bench(tmp_path)
        for extra in ({"dtr": True}, {"rts": True}, {"flow": "xonxoff"}, {"flow": True}):
            assert (await s.call("A", "acquire", dict(device="COM5", **extra)))[
                "code"
            ] == "settings_denied"
        for i in range(3):
            if i == 1:
                s.access.confirm(direct(level=1, actions=[READ]), 60)
            r = await s.call("A", "acquire", {"device": "com5", "baud": 9600})
            assert r["ready"] and r["authorization_mode"] == "passive"
            t = s.tasks[r["task"]]
            assert (await s.call("B", "acquire", SCOPE))["code"] == "busy"
            assert (await s.call("B", "observe", {"task": t.id}))["code"] == "unknown_task"
            t.driver.rx(b"HELLO", 1)
            assert (await s.call("A", "read", {"task": t.id}))["text"] == "HELLO"
            for tool, payload in (
                ("send", {"data": "READ"}),
                ("exchange", {"data": "READ", "match": {"kind": "length", "value": 1}}),
                ("send", {"credential": "example", "epoch": t.epoch, "start": 0}),
            ):
                assert not (await s.call("A", tool, dict(task=t.id, **payload)))["ok"]
            assert not t.driver.sent
            if i == 2:
                assert (await s.call("A", "capture", {"task": t.id, "duration_ms": 1800}))["ready"]
                assert (await s.call("A", "cancel", {"task": t.id, "capture": True}))["ok"]
            assert (await s.call("A", "release", {"task": t.id}))["ok"]
            assert not s.tasks
        assert trace == [("COM5", 9600)] * 3

    asyncio.run(run())


def test_scope_03_12(tmp_path):
    async def run():
        s, trace = bench(tmp_path)
        for b in ("", " name", "x" * 81, 4):
            with pytest.raises(Refusal):
                approval.check_profile(direct(batch=b))
        old = direct(level=1, actions=[READ])
        del old["batch"]
        s.access.confirm(old, 60)
        assert (await s.call("A", "acquire", SCOPE))["code"] == "batch_scope"
        s.access.confirm(direct(level=1, actions=[READ]), 60)
        for scope in (
            {"device": "COM5", "batch": "run1"},
            {"device": "COM5", "project": "host"},
            SCOPE | {"project": "other"},
            SCOPE | {"batch": "other"},
            SCOPE | {"device": "COM6"},
            SCOPE | {"baud": 9600},
        ):
            assert not (await s.call("A", "acquire", scope))["ok"]
        assert not trace
        r = await s.call("A", "acquire", SCOPE)
        t = s.tasks[r["task"]]
        assert r["authorization_mode"] == "batch"
        assert not (await s.call("B", "send", {"task": t.id, "data": "READ"}))["ok"]
        assert not (await s.call("A", "send", {"task": t.id, "data": "SAVE", "risk": 1}))["ok"]
        assert not (await s.call("A", "send", {"task": t.id, "data": "SAVE", "confirmed": True}))["ok"]
        s.access.path("COM5").unlink()
        assert not (await s.call("A", "send", {"task": t.id, "data": "READ"}))["ok"]
        assert t.fault == "approval_revoked" and not t.driver.sent
        assert (await s.call("A", "acquire", SCOPE))["code"] == "approval_required"

    asyncio.run(run())


def test_confirm_03_13(tmp_path, monkeypatch):
    """人工确认必须独立于 JSON 声明。测试只替换临时终端的合成输入。"""
    monkeypatch.setenv("SERIAL_MCP_HOME", str(tmp_path))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    path = tmp_path / "review.json"
    monkeypatch.setattr(sys, "argv", ["admin", "approve", str(path)])
    store = approval.Approvals(tmp_path)
    atom(path, direct(level=4, actions=[READ, HIGH, SPECIAL]))
    for answer in (["COM5", "no"], ["COM5", "L3 COM5 2", "no"], ["COM5", "L3 COM5 2", "L4 COM5 3"]):
        items = iter(answer)
        monkeypatch.setattr("builtins.input", lambda prompt, items=items: next(items))
        if answer[-1] == "no":
            with pytest.raises(Refusal, match="unconfirmed"):
                approval.main()
            assert not store.path("COM5").exists()
        else:
            approval.main()
            assert store.read("COM5")["actions"] == [READ, HIGH, SPECIAL]
    with pytest.raises(Refusal, match="confirmation_required"):
        approval.check_profile(direct(level=4, actions=[HIGH | {"confirmed": False}]))
    with pytest.raises(Refusal, match="confirmation_required"):
        approval.check_profile(direct(level=4, actions=[SPECIAL | {"special": False}]))


def test_privilege_03_12_13(tmp_path):
    async def run():
        s, _ = bench(tmp_path)
        with pytest.raises(Refusal, match="bench_denied"):
            s.access.confirm(direct(level=2, actions=[CHANGE]), 60)
        s.access.confirm(
            direct(
                level=4, actions=[READ, CHANGE, HIGH, SPECIAL], bench=True, restore="restore default"
            ),
            60,
        )
        for i in range(3):
            s, _ = bench(tmp_path)
            r = await s.call("A", "acquire", SCOPE)
            t = s.tasks[r["task"]]
            for action in ("READ", "TEMP", "SAVE", "FINAL"):
                result = await s.call("A", "send", {"task": t.id, "data": action})
                assert result["code"] == (
                    "confirmation_spent" if i and action in ("SAVE", "FINAL") else "ok"
                )
            assert t.driver.sent == [b"READ", b"TEMP"] + ([] if i else [b"SAVE", b"FINAL"])
            assert (await s.call("A", "release", {"task": t.id}))["ok"]

    asyncio.run(run())


@pytest.mark.parametrize("failure", ["lost", "crash", "short", "marker", "late"])
def test_interrupted_03_14(tmp_path, failure):
    """故障、未决副作用及失联不得由新任务静默续发。"""

    async def run():
        s, trace = bench(tmp_path)
        s.access.confirm(direct(level=1, actions=[READ]), 60)
        first = await s.call("A", "acquire", SCOPE)
        t = s.tasks[first["task"]]
        if failure == "lost":
            t.driver.lost("disconnected", 1167)
        elif failure == "crash":
            # 仿真进程中断，操作系统收回句柄，服务未清除在途记录。
            t.driver.close()
        elif failure == "late":
            t.lease.hard = 0
            s.sweep()
        else:
            if failure == "short":

                async def partial(data):
                    return 1, None

                t.driver.response = partial
                assert (await s.call("A", "send", {"task": t.id, "data": "READ"}))[
                    "code"
                ] == "short_write"
            else:
                atom(s.access.path("COM5").with_suffix(".used"), "another")
            assert (await s.call("A", "release", {"task": t.id}))["recovery"] == "unknown"
        s, trace = bench(tmp_path)
        assert (await s.call("B", "acquire", SCOPE))["code"] == "batch_interrupted"
        assert not trace
        s.access.confirm(direct(batch="next", level=1, actions=[READ]), 60)
        assert not (await s.call("B", "acquire", SCOPE))["ok"]
        fresh = await s.call("B", "acquire", SCOPE | {"batch": "next"})
        assert fresh["epoch"] != first["epoch"] and not s.tasks[fresh["task"]].driver.sent
        assert (await s.call("B", "release", {"task": fresh["task"]}))["ok"]

    asyncio.run(run())
