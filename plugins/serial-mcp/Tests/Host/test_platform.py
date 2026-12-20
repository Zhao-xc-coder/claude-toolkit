"""不触及硬件的 Windows API 边界、驱动并发和日志队列测试。"""

import asyncio
import ctypes
import gzip
import json
import threading
from types import SimpleNamespace
from uuid import UUID

import pytest
from serial.tools import list_ports_windows as api
from test_physical import A, Bench, forbid_real_devices, profile  # noqa: F401

from serial_mcp.approval import check_profile
from serial_mcp.runtime import Refusal
from serial_mcp.storage import QueuedJournal, Store
from serial_mcp.transport import windows_ids


def test_native_01_02(monkeypatch):
    """@brief 只用内存中的模拟设备表验证 SetupAPI 的指针、类型、实例与容器转换。"""
    closed = []
    cid = UUID("12345678-1122-3344-5566-778899aabbcc")

    def classes(family, guids, count, output):
        output._obj.value = int(family == "Ports")
        return True

    def value(key, name, unused1, unused2, out, size):
        assert size._obj.value >= 16 and key == 20 and name == "PortName"
        out._obj.value = A.name
        return 0

    def instance(handle, item, text, size, needed):
        text.value = A.instance
        return True

    def prop(handle, item, key, kind, buffer, length, needed, flags):
        assert length == 16 and key._obj.pid == 2
        kind._obj.value = 13
        buffer[:] = cid.bytes_le
        return True

    for name, method in {
        "SetupDiClassGuidsFromName": classes,
        "SetupDiGetClassDevs": lambda *a: 10,
        "SetupDiEnumDeviceInfo": lambda handle, index, ptr: index == 0,
        "SetupDiOpenDevRegKey": lambda *a: 20,
        "RegQueryValueEx": value,
        "RegCloseKey": closed.append,
        "SetupDiGetDeviceInstanceId": instance,
        "SetupDiDestroyDeviceInfoList": closed.append,
    }.items():
        monkeypatch.setattr(api, name, method)
    monkeypatch.setattr(ctypes, "WinDLL", lambda dll: SimpleNamespace(SetupDiGetDevicePropertyW=prop))
    assert windows_ids() == {A.name: (A.instance, str(cid))}
    assert closed == [20, 10]
    for key, bad in [
        ("SetupDiClassGuidsFromName", False),
        ("SetupDiOpenDevRegKey", 0),
        ("RegQueryValueEx", 1),
        ("SetupDiGetDeviceInstanceId", False),
    ]:
        with monkeypatch.context() as m:
            m.setattr(api, key, lambda *args, bad=bad: bad)
            assert not windows_ids()
    monkeypatch.setattr(
        ctypes, "WinDLL", lambda dll: SimpleNamespace(SetupDiGetDevicePropertyW=lambda *args: False)
    )
    assert windows_ids() == {A.name: (A.instance, "")}
    from serial_mcp import transport

    monkeypatch.setattr(transport.list_ports, "comports", list)
    assert not transport.inventory(attributes=dict)


def test_permissions_03_04_05_06(tmp_path):
    """@brief L0 至 L4 的动作审批不能从调用中升级。"""
    user = {"level": 2, "bench": True, "restore": "both off"}
    queries = [{"text": x, "risk": 1} for x in ("help", "version", "diag")]
    led = {"text": "led 1", "risk": 2}
    for invalid in [{"bench": False}, {"restore": ""}, {"level": 1}]:
        with pytest.raises(Refusal):
            check_profile(profile(actions=[led], **(user | invalid)))
    for level, confirmed, special in [(3, False, True), (4, True, False), (4, False, True)]:
        with pytest.raises(Refusal):
            check_profile(
                profile(
                    level=level,
                    actions=[
                        {"text": "change", "risk": level, "confirmed": confirmed, "special": special}
                    ],
                )
            )

    async def run():
        for level in (0, 1, 2):
            actions = queries if level == 1 else queries + [led] if level == 2 else []
            h = Bench(tmp_path, **(user | {"actions": actions, "level": level}))
            t = await h.start()
            try:
                for command in (
                    "help",
                    "version",
                    "diag",
                    "led 1",
                    "led 2",
                    "maintenance",
                    "logout",
                    "flash",
                ):
                    ok = any(a["text"] == command for a in actions)
                    assert (await h.call("send", data=command))["ok"] == ok
                assert not (await h.call("send", credential="login", start=0, epoch=t.epoch))["ok"]
                assert t.tx == sum(len(item["text"]) for item in actions)
            finally:
                await h.stop()

    asyncio.run(run())


def test_ordered_01_04_02_06_09_04_07(tmp_path):
    """@brief 多请求在单口串行，慢读者和多段压缩文件可独立复原双向原始序列。"""
    frames = [f"Q{n:03}" for n in range(32)]

    async def run():
        h = Bench(tmp_path, actions=[{"text": item, "ending": "\n", "risk": 1} for item in frames])
        await h.start()
        try:
            h.s.store.segment = 18000
            assert (await h.call("observe", "B", start=0))["ok"]
            assert (await h.call("capture", duration_ms=30000))["ready"]
            replies = await asyncio.gather(
                *(
                    h.call(
                        "exchange",
                        data=x,
                        ending="\n",
                        match={"kind": "line", "value": x},
                        total_ms=15000,
                    )
                    for x in frames
                )
            )
            assert all(r["ok"] for r in replies)
            expected = "".join(x + "\n" for x in frames)
            assert "".join(r["text"] for r in replies) == expected
            assert (await h.call("read", "B"))["text"] == expected
            closed = await h.call("cancel", capture=True)
            assert not closed["issue"] and len(closed["files"]) >= 2
            events = []
            for name in closed["files"]:
                with gzip.open(name, "rt") as f:
                    events.extend(json.loads(line) for line in f)
            assert [x["seq"] for x in events] == list(range(events[0]["seq"], closed["last_saved"] + 1))
            for direction in ("rx", "tx_attempt"):
                assert (
                    b"".join(bytes.fromhex(x["hex"]) for x in events if x["kind"] == direction)
                    == expected.encode()
                )
        finally:
            await h.stop()

    asyncio.run(run())


def test_archive_queue_04_09(tmp_path):
    """@brief 人工阻塞写盘并触发上限，归档可证明的前缀，保留中断保护。"""
    store = Store(tmp_path, reserve=0)
    journal = QueuedJournal(store, "host", "continuous", "example", capacity=1)
    writing = threading.Event()
    release = threading.Event()
    original = journal.writer.append

    def blocked(event):
        writing.set()
        release.wait(3)
        original(event)

    journal.writer.append = blocked
    try:
        journal.append({"seq": 1})
        assert writing.wait(1)
        journal.append({"seq": 2})
        journal.append({"seq": 3})
        assert journal.error == "archive_overflow"
    finally:
        release.set()
        journal.seal()
    assert journal.last == 2 and store.status()["protected_bytes"] > 0
