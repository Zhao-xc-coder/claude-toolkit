"""普通 COM 的独立向量。真实硬件入口一律封锁，模拟驱动记录打开和写入。"""

import asyncio
import sys
import threading
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import serial
from test_physical import A, forbid_real_devices, profile  # noqa: F401
from test_rules import Port

from serial_mcp import approval, transport
from serial_mcp.runtime import Device, Refusal, port_name
from serial_mcp.service import Service
from serial_mcp.storage import Store, atom


def direct(port="COM5", **changes):
    """@brief 直连清单不含别名和 USB 身份，避免两个入口借用同一授权。"""
    return {
        "port": port,
        "project": "host",
        "batch": "run1",
        "stage": "dev",
        "role": "listener",
        "level": 0,
    } | changes


class Recorder(Port):
    def __init__(self, trace):
        super().__init__()
        self.trace = trace

    def open(self, device, settings):
        self.trace.append((device.name, settings["baud"]))
        super().open(device, settings)


def test_names_01_14():
    """只接受 ASCII 正整数。Windows 保留名不能作为文件名，设备路径不能作为端口名。"""
    for value in ("COM1", "COM5", "COM9", "COM120", "COM256", "COM3000"):
        assert port_name(value.lower()) == value
        assert approval.check_profile(direct(value)).key == ("port", value)
    for value in (
        "COM",
        "COM0",
        "COM-1",
        "COM05",
        "COM５",
        "COM5 ",
        " COM1",
        "COM1\n",
        "COM1:",
        "loop://",
        r"\\.\COM1",
        "socket://localhost:5",
        None,
    ):
        assert port_name(value) is None
        with pytest.raises(Refusal):
            approval.check_profile(direct(value))
    for bad in (direct(alias="target"), direct(identity={}), direct(login={}), profile(alias="COM120")):
        with pytest.raises(Refusal):
            approval.check_profile(bad)


def test_local_03_11(tmp_path, monkeypatch):
    """终端确认，编码带 BOM 的本地文件可用，同名稳定别名不能占用直连空间。"""
    monkeypatch.setenv("SERIAL_MCP_HOME", str(tmp_path))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    store = approval.Approvals(tmp_path)

    def cli(*args, typed="COM5"):
        monkeypatch.setattr(sys, "argv", ["admin", *map(str, args)])
        monkeypatch.setattr("builtins.input", lambda prompt: typed)
        approval.main()

    with pytest.raises(Refusal):
        cli("port", "COM0")
    with pytest.raises(Refusal):
        cli("port", "COM5", typed="COM6")
    assert not store.path("COM5").exists()
    cli("port", "com5", "--project", "mytest", "--baud", "9600", "--seconds", "45")
    record = store.read("com5")
    assert record["settings"]["baud"] == 9600 and record["level"] == 0 and record["project"] == "mytest"
    assert record["expires"] - record["issued"] == 45
    assert store.path("com5").name == "port-COM5.json"
    cli("show", "COM5")
    cli("revoke", "com5")
    with pytest.raises(Refusal):
        store.read("COM5")
    path = tmp_path / "approval.json"
    atom(path, direct())
    path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes())
    cli("approve", path)
    assert store.read("COM5")["port"] == "COM5"
    with pytest.raises(Refusal, match="approval_scope"):
        atom(store.path("COM6"), store.read("COM5"))
        store.read("COM6")


def test_listing_01_14(tmp_path, monkeypatch):
    """列表可降级显示，稳定身份模式不能将冲突掩盖成唯一设备。"""
    from serial.tools import list_ports

    rows = [
        SimpleNamespace(device=n, vid=None, pid=None, serial_number=None, location=None)
        for n in ["COM5", "com120", "COM0", "COM９"]
    ]
    monkeypatch.setattr(list_ports, "comports", lambda: rows)
    monkeypatch.setattr(transport, "windows_ids", Mock(side_effect=OSError()))

    async def run():
        s = Service(Store(tmp_path), driver=lambda: pytest.fail("no driver"))
        summary = await s.call("A", "list", {})
        assert [d["name"] for d in summary["devices"]] == ["COM5", "COM120"]
        assert all(
            d["direct"] and not d["stable"] and d["identity"] == "identity_missing"
            for d in summary["devices"]
        )
        assert (await s.call("A", "acquire", {"device": "bench"}))["code"] == "enumeration_failed"
        assert (await s.call("A", "info", {"require": ["direct_com", "stable_identity"]}))["ok"]

    asyncio.run(run())


def test_access_01_14_03_11(tmp_path, monkeypatch):
    """即使系统枚举无条目，明确批准的 COM 仍能直达驱动。"""
    trace = []

    def create():
        return Service(
            Store(tmp_path), driver=lambda: Recorder(trace), discover=lambda: pytest.fail("enumeration")
        )

    async def run():
        s = create()

        async def open_port(port="COM5", **kw):
            return await s.call(
                "A", "acquire", {"device": port, "project": "host", "batch": "run1", **kw}
            )

        assert (await open_port())["code"] == "approval_required"
        s.access.confirm(direct(settings={"baud": 9600}), 60)
        s.access.confirm(direct("COM120"), 60)
        assert (await open_port(baud=115200))["code"] == "settings_denied" and not trace
        with monkeypatch.context() as m:
            m.setattr(approval.time, "time", lambda: saved)
            saved = 10**11
            assert (await open_port())["code"] == "approval_expired"
        first = await open_port("com5")
        second = await open_port("com120")
        assert first["connection_mode"] == "direct" and first["ready"] and second["ready"]
        assert trace == [("COM5", 9600), ("COM120", 115200)]
        assert not s.bindings and not s.binding_file.exists()
        assert (await open_port())["code"] == "busy"
        t = s.tasks[first["task"]]
        t.driver.rx(b"sample", 0)
        assert (await s.call("A", "read", {"task": t.id}))["text"] == "sample"
        for extra in [{"data": "READ"}, {"credential": "not-real", "start": 0, "epoch": t.epoch}]:
            assert not (await s.call("A", "send", {"task": t.id, **extra}))["ok"]
        assert not t.driver.sent
        s.access.path("COM5").unlink()
        s.sweep()
        assert t.fault == "approval_revoked" and t.id not in s.tasks
        assert (await s.call("A", "release", {"task": second["task"]}))["ok"]
        s = create()
        again = await open_port("COM120")
        assert again["ready"] and again["epoch"] != second["epoch"]
        assert (await s.call("A", "release", {"task": again["task"]}))["ok"]
        assert len(trace) == 3
        s.access.confirm(
            direct(
                level=1,
                actions=[
                    {"text": "READ", "ending": "\r\n", "risk": 1},
                    {"hex": "00ff", "raw_approved": True, "risk": 1},
                ],
            ),
            60,
        )
        current = await open_port()
        t = s.tasks[current["task"]]
        for kw, ok in [
            ({"data": "READ", "ending": "\r\n"}, True),
            ({"data": "READ"}, False),
            ({"data": "READ\r\nX"}, False),
            ({"data": "00ff", "format": "hex"}, True),
        ]:
            assert (await s.call("A", "send", {"task": t.id, **kw}))["ok"] == ok
        assert t.driver.sent == [b"READ\r\n", b"\0\xff"]
        s.access.confirm(direct(), 60)
        assert not (await s.call("A", "send", {"task": t.id, "data": "READ\r\n"}))["ok"]
        assert not s.ports and not s.tasks

    asyncio.run(run())


def test_guards_01_15_03_11(tmp_path):
    """端口预留覆盖别名、普通模式、迟到驱动和外部占用。"""

    async def run():
        trace = []
        s = Service(Store(tmp_path), driver=lambda: Recorder(trace), discover=lambda: [A])
        s.access.confirm(profile(), 60)
        s.access.confirm(direct(A.name), 60)
        assert (await s.call("A", "bind", {"alias": "bench", "device": A.name}))["ok"]
        assert not (await s.call("A", "bind", {"alias": "COM120", "device": A.name}))["ok"]

        async def take(name):
            return await s.call(
                "A",
                "acquire",
                {"device": name, **({} if name == "bench" else {"project": "host", "batch": "run1"})},
            )

        d = Recorder(trace)
        s.factory = lambda: d
        d.open = Mock(side_effect=serial.SerialException("[WinError 32]"))
        assert (await take(A.name))["code"] == "port_busy" and not s.ports
        gate = threading.Event()
        entered = threading.Event()

        def stall(*args):
            entered.set()
            gate.wait(3)

        d.open = stall
        s.open_timeout = 0.08
        op = asyncio.create_task(take(A.name))
        try:
            assert await asyncio.to_thread(entered.wait, 1)
            assert (await take("bench"))["code"] == "busy"
            assert (await op)["code"] == "open_timeout"
            assert (await take("bench"))["code"] == "busy"
        finally:
            gate.set()
        await next(iter(s.pending_open.values()))
        await asyncio.sleep(0)
        assert not s.ports
        s.factory = lambda: Recorder(trace)
        s.open_timeout = 2
        task = await take("bench")
        assert task["connection_mode"] == "stable"
        assert (await take(A.name))["code"] == "busy"
        assert (await s.call("A", "release", {"task": task["task"]}))["ok"]
        task = await take(A.name)
        assert task["ready"] and len(trace) == 2
        assert (await take("bench"))["code"] == "busy"
        assert (await s.call("A", "release", {"task": task["task"]}))["ok"]
        assert not s.ports and not s.owners

    asyncio.run(run())


def test_reconnect_01_15(tmp_path):
    """直连监控期互斥。改号后旧批准不可跟随，稳定别名才可核实重开。"""

    async def run():
        trace = []
        devices = [A]
        s = Service(
            Store(tmp_path, reserve=0), driver=lambda: Recorder(trace), discover=lambda: list(devices)
        )
        s.access.confirm(profile(), 60)
        s.access.confirm(direct(A.name, observe=True, resume=True), 60)
        assert (await s.call("A", "bind", {"alias": "bench", "device": A.name}))["ok"]

        async def take(name):
            return await s.call(
                "A",
                "acquire",
                {"device": name, **({} if name == "bench" else {"project": "host", "batch": "run1"})},
            )

        first = await take(A.name)
        k = first["task"]
        await s.call("A", "_exit", {})
        ref = {"task": k, "device": A.name, "epoch": first["epoch"]}
        assert (await s.call("B", "resume", ref))["generation"] == 2
        assert (await s.call("B", "capture", {"task": k, "duration_ms": 3000}))["ready"]
        assert (await s.call("B", "release", {"task": k}))["retained"]
        assert (await take("bench"))["code"] == "busy"
        assert (await s.call("B", "cancel", {"task": k, "capture": True}))["ok"]
        s.access.confirm(direct(A.name), 60)
        current = await take(A.name)
        t = s.tasks[current["task"]]
        t.driver.rx(b"O", 1)
        t.driver.lost("disconnected", 1167)
        devices[:] = [replace(A, name="COM917"), Device(A.name, None, None, "", None)]
        assert (await take("COM917"))["code"] == "approval_required"
        assert (await take(A.name))["code"] == "batch_interrupted"
        assert len(trace) == 2 and not t.driver.sent
        new = await take("bench")
        assert new["device"] == "COM917" and new["epoch"] != current["epoch"]
        assert not (await s.call("A", "release", {"task": k}))["ok"]
        new_task = s.tasks[new["task"]]
        new_task.driver.rx(b"K", 2)
        assert (await s.call("A", "read", {"task": new_task.id}))["text"] == "K"
        assert not new_task.driver.sent
        assert (await s.call("A", "release", {"task": new_task.id}))["ok"]

    asyncio.run(run())
