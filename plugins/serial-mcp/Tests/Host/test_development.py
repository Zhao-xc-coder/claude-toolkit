"""通用开发模式。替换驱动，禁用真实枚举、串口和凭据访问。"""

import asyncio
import sys
from dataclasses import replace

import pytest
from test_batch import bench
from test_physical import A, forbid_real_devices, memory_port  # noqa: F401

from serial_mcp import approval
from serial_mcp.service import Service
from serial_mcp.storage import Store, atom
from serial_mcp.transport import SerialPort


def test_development_cli(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SERIAL_MCP_HOME", str(tmp_path))
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("unexpected confirmation"))
    store = approval.Approvals(tmp_path)

    def admin(command, value):
        monkeypatch.setattr(sys, "argv", ["admin", command, value])
        approval.main()
        return capsys.readouterr().out

    assert "development off" in admin("development", "status")
    assert "development on" in admin("development", "on")
    current = store.development_id()
    assert current
    assert "skipped" in admin("approve", str(tmp_path / "absent.json"))
    assert "skipped" in admin("port", "COM57")
    assert not store.folder.exists()
    admin("development", "on")
    assert current == store.development_id()
    assert "development off" in admin("development", "off")
    assert not store.development_id()
    assert "development on" in admin("development", "on")
    assert current != store.development_id()
    assert not approval.Approvals(tmp_path / "another").development_id()
    for invalid in (
        True,
        {"development": True},
        {"development": "z" * 32},
        {"development": current, "other": 1},
    ):
        atom(store.mode_file, invalid)
        assert not store.development_id()
    store.mode_file.write_bytes(b"{")
    assert not store.development_id()


def test_development_serial(tmp_path):
    async def run():
        s, trace = bench(tmp_path)
        required = {"require": ["development_io"]}
        assert not (await s.call("A", "info", required))["ok"]
        assert not (await s.call("A", "acquire", {"device": "COM1", "development": True}))["ok"]
        s.access.development(True)
        result = await s.call("A", "info", required)
        assert result["ok"] and result["development_mode"]
        for params in (
            {"device": "com120", "baud": 19200},
            {"device": "COM120", "flow": "rtscts"},
            {"device": "COM2", "project": "sample", "batch": "old"},
        ):
            opened = await s.call("A", "acquire", params)
            assert opened["ready"] and opened["authorization_mode"] == "development"
            task = opened["task"]
            port = s.tasks[task].driver
            assert (await s.call("B", "acquire", params))["code"] == "busy"
            assert not (await s.call("B", "send", {"task": task, "data": "ECHO"}))["ok"]
            assert not (await s.call("A", "send", {"task": task, "data": ""}))["ok"]
            assert not (await s.call("A", "send", {"task": task, "data": "汉" * 33000}))["ok"]
            for fmt, data in (("hex", "00 ff"), ("base64", "AP8=")):
                assert (await s.call("A", "send", {"task": task, "data": data, "format": fmt}))[
                    "written"
                ] == 2

            async def reply(data, port=port):
                port.rx(b"RE", s.clock())
                port.rx(b"ADY", s.clock())
                return len(data), None

            port.response = reply
            r = await s.call(
                "A",
                "exchange",
                {
                    "task": task,
                    "data": "PING",
                    "ending": "\r\n",
                    "match": {"kind": "contains", "value": "READY"},
                },
            )
            assert r["ok"] and r["written"] == 6
            assert port.sent == [b"\x00\xff", b"\x00\xff", b"PING\r\n"]
            assert (await s.call("A", "release", {"task": task}))["ok"]
            assert not port.live
        assert trace == [("COM120", 19200), ("COM120", 115200), ("COM2", 115200)]
        assert not s.access.folder.exists()

    asyncio.run(run())


def test_development_read_only_and_disable(tmp_path):
    async def run():
        s, _ = bench(tmp_path)
        direct = {"device": "COM9"}
        initial = await s.call("A", "acquire", direct)
        assert initial["authorization_mode"] == "passive"
        s.access.development(True)
        assert not (await s.call("A", "send", {"task": initial["task"], "data": "probe"}))["ok"]
        await s.call("A", "release", {"task": initial["task"]})
        assert not (await s.call("A", "acquire", direct | {"read_only": True, "dtr": True}))["ok"]
        r = await s.call("A", "acquire", direct | {"read_only": True})
        assert r["authorization_mode"] == "passive"
        assert not (await s.call("A", "send", {"task": r["task"], "data": "probe"}))["ok"]
        await s.call("A", "release", {"task": r["task"]})
        r = await s.call("A", "acquire", direct)
        port = s.tasks[r["task"]].driver
        s.access.development(False)
        s.access.development(True)
        assert not (await s.call("A", "send", {"task": r["task"], "data": "OLD"}))["ok"]
        assert not port.sent and not port.live
        s.access.development(False)
        assert (await s.call("A", "acquire", direct))["authorization_mode"] == "passive"

    asyncio.run(run())


def test_development_pyserial_loop(tmp_path):
    """验证真实 pySerial 收发层，驱动工厂只创建内存回环，不连接系统端口。"""

    async def run():
        s = Service(Store(tmp_path, reserve=0), driver=lambda: SerialPort(memory_port))
        s.access.development(True)
        for _ in range(3):
            opened = await s.call("A", "acquire", {"device": A.name})
            assert opened["authorization_mode"] == "development"
            key = opened["task"]
            try:
                answer = await s.call(
                    "A",
                    "exchange",
                    {
                        "task": key,
                        "data": "00ff7e",
                        "format": "hex",
                        "match": {"kind": "length", "value": 3},
                        "total_ms": 3000,
                    },
                )
                assert answer["ok"] and answer["hex"] == "00ff7e"
            finally:
                assert (await s.call("A", "release", {"task": key}))["ok"]
        assert not s.access.folder.exists()

    asyncio.run(run())


def test_disable_before_driver_write(tmp_path):
    async def run():
        s, _ = bench(tmp_path)
        s.access.development(True)
        task = (await s.call("A", "acquire", {"device": "COM10"}))["task"]
        port = s.tasks[task].driver
        original = port.transmit

        async def disable(*args):
            s.access.development(False)
            return await original(*args)

        port.transmit = disable
        result = await s.call("A", "send", {"task": task, "data": "probe"})
        assert not result["ok"] and not port.sent and not port.live

    asyncio.run(run())


def test_development_stable_identity(tmp_path):
    async def run():
        s, trace = bench(tmp_path)
        s.access.development(True)
        devices = [A, replace(A, name="COM17")]
        s.discover = lambda: devices
        alias = {"device": "fixture"}
        bind = {"device": A.name, "alias": "fixture"}
        assert (await s.call("A", "bind", bind))["code"] == "ambiguous_device"
        devices.pop()
        assert (await s.call("A", "bind", bind))["ok"]
        devices[0] = replace(A, name="COM18")
        r = await s.call("A", "acquire", alias)
        assert r["connection_mode"] == "stable" and r["authorization_mode"] == "development"
        assert (await s.call("A", "send", {"task": r["task"], "data": "PING"}))["ok"]
        assert (await s.call("A", "release", {"task": r["task"]}))["ok"]
        assert trace == [("COM18", 115200)]
        s.access.development(False)
        assert (await s.call("A", "acquire", alias))["code"] == "approval_required"

    asyncio.run(run())
