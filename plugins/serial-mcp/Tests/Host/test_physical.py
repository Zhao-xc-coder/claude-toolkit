"""设备清单、Windows 外设和保管库均替换为受控输入。真实 pySerial 仅打开 loop:// 内存回环。"""

import asyncio
import threading
from dataclasses import asdict, replace
from types import SimpleNamespace

import pytest
import serial
from serial.tools import list_ports

from serial_mcp.approval import Approvals, check_profile, settings_for, wire_for
from serial_mcp.runtime import Device, Refusal
from serial_mcp.service import Service
from serial_mcp.storage import Store
from serial_mcp.transport import SerialPort, describe, driver_fault, inventory

A = Device("COM915", 0x0483, 0x374E, "UNIT-A", 2, "box-A", r"USB\VID_0483&PID_374E&MI_02\A", "1-1")
B = Device("COM916", 0x0483, 0x374E, "UNIT-B", 2, "box-B", r"USB\VID_0483&PID_374E&MI_02\B", "1-2")
LINE = {"kind": "line", "value": "READ"}
RAW = bytes.fromhex("00 55 aa 00 ff 7e 00")


@pytest.fixture(autouse=True)
def forbid_real_devices(monkeypatch):
    """@brief 测试误入真实系统入口必须直接失败。"""

    def fail(*args, **kwargs):
        pytest.fail("physical access forbidden")

    monkeypatch.setattr(serial, "Serial", fail)
    monkeypatch.setattr(list_ports, "comports", fail)
    monkeypatch.setattr("serial_mcp.transport.windows_ids", fail)
    monkeypatch.setattr("serial_mcp.login.credential", fail)


def profile(**changes):
    """@brief 独立的本机授权模板，不提供真实设备标识。"""
    return {
        "alias": "bench",
        "project": "host",
        "stage": "dev",
        "role": "test",
        "identity": asdict(A),
        "level": 1,
        "observe": True,
        "resume": True,
        "actions": [
            {"text": "READ", "ending": "\r\n", "risk": 1},
            {"text": "中文", "ending": "\n", "encoding": "gbk", "risk": 1},
            {"hex": "0055aa00ff7e00", "raw_approved": True, "risk": 1},
        ],
    } | changes


def memory_port(**options):
    """@brief pySerial 官方纯内存回环，不能将任何收到的设备名传给系统。"""
    assert options.pop("port") is None
    loop = serial.serial_for_url("loop://", do_not_open=True, **options)
    original = loop.open

    def open_loop():
        assert loop.port in ("COM915", "COM916", "COM917")
        loop.port = "loop://"
        original()

    loop.open = open_loop
    return loop


class Bench:
    """隔离的清单及受信审批，业务仍经过真实服务和读线程。"""

    def __init__(self, path, factory=memory_port, **changes):
        self.devices = [A, B]
        self.s = Service(
            Store(path, reserve=0),
            driver=lambda: SerialPort(factory),
            discover=lambda: list(self.devices),
        )
        self.profile = profile(**changes)
        self.s.access.confirm(self.profile, 900)
        self.key = None

    async def call(self, tool, who="A", **kw):
        if tool not in (
            "info",
            "list",
            "tasks",
            "bind",
            "acquire",
            "storage_status",
            "storage_cleanup",
            "_exit",
            "_renew",
        ):
            kw.setdefault("task", self.key)
        return await self.s.call(who, tool, kw)

    async def start(self):
        assert (await self.call("bind", alias="bench", device=A.name))["ok"]
        result = await self.call("acquire", device="bench")
        assert result["ok"], result
        self.key = result["task"]
        return self.s.tasks[self.key]

    async def stop(self):
        for t in list(self.s.tasks.values()):
            self.s.disconnect(t)


def test_metadata_01_02():
    """@brief USB 接口 0x02 只取自实例，历史 COM、位置、描述均不作唯一主键。"""
    rows = [
        SimpleNamespace(
            device="com915", vid=A.vid, pid=A.pid, serial_number=A.serial, location=A.location
        ),
        SimpleNamespace(device="LPT1"),
    ]
    assert inventory(lambda: rows, lambda: {A.name: (A.instance, A.container)}) == [A]
    unknown = inventory(lambda: rows, dict)[0]
    assert describe(unknown, [unknown])["missing"] == ["interface"]
    assert describe(A, [A, A])["identity"] == "ambiguous_device"
    assert inventory(list, lambda: pytest.fail()) == []
    with pytest.raises(Refusal, match="identity_conflict"):
        inventory(lambda: rows, lambda: {A.name: (A.instance.replace("0483", "0484"), "")})
    rows[0].serial_number = "6&ABC&0"
    single = inventory(lambda: rows, lambda: {A.name: (A.instance.replace("&MI_02", ""), "")})[0]
    assert single.interface == 0 and not single.serial

    def unavailable():
        raise OSError()

    with pytest.raises(Refusal, match="enumeration_failed"):
        inventory(unavailable)
    for number, code in [
        (2, "device_absent"),
        (5, "busy_or_access_denied"),
        (32, "port_busy"),
        (1167, "disconnected"),
        (123, "driver_error"),
    ]:
        assert driver_fault(serial.SerialException(f"[WinError {number}] driver")) == (code, number)


def test_renumber_01_02_04(tmp_path):
    """@brief 打开前后都核对身份。改号后按原接口重开，冲突停在开口前。"""

    async def run():
        h = Bench(tmp_path)
        assert (await h.call("info", require=["physical", "pyserial"]))["ok"]
        assert not (await h.call("info", require=["simulated"]))["ok"]
        assert len((await h.call("list", vid=A.vid, pid=A.pid))["devices"]) == 2
        passive = await h.call("acquire", device=A.name)
        assert passive["authorization_mode"] == "passive"
        assert (await h.call("release", task=passive["task"]))["ok"]
        assert (await h.call("acquire", device="unbound"))["code"] == "binding_required"
        assert (await h.call("bind", alias="missing", device=A.name))["code"] == "approval_required"
        assert (await h.call("bind", alias="bench", device=B.name))["code"] == "approval_scope"
        assert (await h.call("bind", alias="bench", device=A.name))["ok"]
        h.devices = [replace(A, name=B.name), replace(B, name=A.name)]
        assert (await h.call("list", alias="bench"))["devices"][0]["name"] == B.name
        assert (await h.call("acquire", device="bench", baud=9600))["code"] == "settings_denied"
        one, two = await asyncio.gather(
            h.call("acquire", device="bench"), h.call("acquire", "B", device="bench")
        )
        assert sorted([one["code"], two["code"]]) == ["busy", "ok"]
        ctrl = one if one["ok"] else two
        assert ctrl["device"] == B.name
        h.key = ctrl["task"]
        assert (await h.call("bind", alias="bench", device=B.name))["code"] == "busy"
        assert (await h.call("release", "A" if one["ok"] else "B"))["ok"]
        for rows, reason in [
            ([], "device_absent"),
            ([A, A], "ambiguous_device"),
            ([replace(A, instance="wrong")], "identity_conflict"),
        ]:
            h.devices = rows
            assert (await h.call("acquire", device="bench"))["code"] == reason
        h.devices = [A]
        snapshots = iter([[A], [replace(A, name=B.name)]])
        h.s.discover = lambda: next(snapshots)
        assert (await h.call("acquire", device="bench"))["code"] == "device_changed"
        assert not h.s.owners and not h.s.tasks and not h.s.opening

    asyncio.run(run())


def test_duplex_02_01_02_06(tmp_path):
    """@brief 真实 pySerial 从写入端到读线程验证字节、位置及释放。"""

    async def run():
        h = Bench(tmp_path)
        t = await h.start()
        try:
            assert t.driver.ready() and t.driver.port.baudrate == 115200
            assert (await h.call("observe", "B"))["ok"]
            assert (await h.call("send", "B", data="READ\r\n"))["code"] == "control_denied"
            assert (await h.call("capture", duration_ms=5000, mode="formal"))["ready"]
            mark = await h.call("mark")
            assert (await h.call("send", data="READ", ending="\r\n"))["written"] == 6
            response = await h.call("wait", start=mark["start"], epoch=mark["epoch"], match=LINE)
            assert response["hex"] == "524541440d0a" and response["written"] == 0
            assert (await h.call("wait", match=LINE, first_ms=15))["code"] == "first_timeout"
            for fmt, value in [("hex", RAW.hex()), ("base64", "AFWqAP9+AA==")]:
                x = await h.call(
                    "exchange", data=value, format=fmt, match={"kind": "length", "value": 7}
                )
                assert x["ok"] and bytes.fromhex(x["hex"]) == RAW and x["written"] == 7
            y = await h.call(
                "exchange",
                data="中文",
                ending="\n",
                encoding="gbk",
                match={"kind": "line", "value": "中文"},
            )
            assert y["hex"] == "d6d0cec40a"
            assert (await h.call("read", "B", limit=6))["text"] == "READ\r\n"
            assert (await h.call("read"))["next"] == 25
            assert (await h.call("export", start=0, end=6, epoch=t.epoch))["complete"]
            record = await h.call("cancel", capture=True)
            assert record["issue"] is None and record["run_bytes"] > 0
            assert (await h.call("release"))["ok"]
            assert not t.driver.port.is_open and not t.driver.thread.is_alive()
        finally:
            await h.stop()

    asyncio.run(run())


def test_approval_03_04_05_06(tmp_path):
    """@brief 不允许把 COM、会话号或自填角色当授权。变更后旧队列拒绝。"""

    async def run():
        h = Bench(tmp_path, observe=False, resume=False)
        t = await h.start()
        assert (await h.call("tasks", "B"))["tasks"] == []
        assert (await h.call("status", "B"))["code"] == "unknown_task"
        for data in ["RE", "AD\r\n", "READ\n", "READ\r\nREAD\r\n", "READ\x00"]:
            assert (await h.call("send", data=data))["code"] == "action_denied"
        assert t.tx == 0 and t.rx.tail == 0
        pending = asyncio.create_task(h.call("wait", match=LINE, operation="blocked"))
        await asyncio.sleep(0.03)
        queued = asyncio.create_task(h.call("send", data="READ\r\n"))
        await asyncio.sleep(0.02)
        h.s.access.confirm(h.profile, 300)
        h.s.sweep()
        assert not (await pending)["ok"] and not (await queued)["ok"]
        assert t.tx == 0 and not h.s.tasks

    asyncio.run(run())


def test_interrupt_02_08_11(tmp_path):
    """@brief 断线前后不得拼包，超时后不接受无关联的迟到结果。"""

    async def run():
        h = Bench(tmp_path)
        old = await h.start()
        pending = asyncio.create_task(h.call("wait", match=LINE))
        await asyncio.sleep(0.02)
        h.s.receive(old, b"RE")
        h.s.disconnect(old, "driver_error", 1167)
        assert (await pending)["code"] == "disconnected"
        assert (await h.call("tasks"))["ended"][-1]["system_error"] == 1167
        t = await h.start()
        assert t.epoch != old.epoch
        assert (await h.call("wait", start=0, match=LINE))["code"] == "epoch_required"
        assert (await h.call("wait", start=0, epoch=old.epoch, match=LINE))["code"] == "stale_epoch"
        result = await h.call(
            "exchange", data="READ\r\n", match={"kind": "line", "value": "OTHER"}, first_ms=50
        )
        assert result["code"] == "first_timeout" and result["effect"] == "unknown"
        assert (await h.call("send", data="READ\r\n"))["code"] == "resync_required"
        assert t.tx == 6
        await h.stop()

    asyncio.run(run())


def test_grant_format_03_04_10(tmp_path):
    """@brief 高级权限须有独立证明，未确认原始调试动作默认拒绝。"""
    for action in [
        {"text": "a\nb", "risk": 1},
        {"hex": "aa", "risk": 1},
        {"text": "A", "risk": 2},
        {"text": "B", "risk": 3},
        {"text": "C", "risk": 4},
    ]:
        with pytest.raises(Refusal):
            check_profile(profile(level=4, actions=[action]))
    with pytest.raises(Refusal):
        settings_for({"flow": 1})
    with pytest.raises(Refusal):
        wire_for({"text": "x", "ending": "\n\n"})
    folder = Approvals(tmp_path)
    for name in ["..", "NUL", "D:/device", ""]:
        with pytest.raises(Refusal):
            folder.path(name)
    folder.confirm(profile(), 30)
    assert folder.read("bench")["level"] == 1
    with pytest.raises(Refusal):
        folder.read("BENCH")
    folder.path("bench").write_text("{}", encoding="utf8")
    with pytest.raises(Refusal):
        folder.read("bench")


@pytest.mark.parametrize(
    "behavior",
    ["ok", "rejected", "short", "silent", "fault", "late", "revoked", "wrong", "echo", "password_echo"],
)
def test_login_03_01_02_03(tmp_path, behavior):
    """@brief 模拟保管库通过闭包取值。遮蔽实写前回显、失败与迟到尾段。"""
    import secrets

    alias = "private"
    creds = {key: secrets.token_hex(12) for key in ("account", "password")}
    config = {
        "alias": alias,
        "mode": "application",
        "account": "user?",
        "password": "key?",
        "success": "ready>",
        "reject": "REFUSED",
        "ending": "\r\n",
    }
    calls = []

    def fetch(name, phase):
        calls.append(phase)
        assert name == alias
        if behavior == "fault":
            raise ValueError(creds["account"])
        return creds[phase]

    async def run():
        h = Bench(tmp_path, login=config, session=True, trusted_station=True)
        h.s.vault = fetch
        h.s.store.segment = 300
        t = await h.start()
        try:
            assert (await h.call("capture", mode="formal", duration_ms=5000))["ok"]
            assert (await h.call("observe", "B", start=0))["ok"]
            h.s.receive(t, b"user?" if behavior != "wrong" else b"key?")
            counter = []

            def answer(raw):
                counter.append(len(raw))
                # 写调用未返回时回显。逐字节走真实读线程，分发前必须隔离。
                if behavior == "echo" or (behavior == "password_echo" and len(counter) == 2):
                    for part in raw:
                        t.driver.port._echo(bytes([part]))
                if behavior == "short":
                    return 2
                if behavior in ("silent", "late"):
                    return len(raw)
                if behavior == "revoked":
                    h.s.access.path("bench").unlink()
                t.driver.port._echo(
                    b"key?"
                    if len(counter) == 1
                    else (b"REFUSED\r\nuser?" if behavior == "rejected" else b"ready>")
                )
                return len(raw)

            t.driver.port._echo = t.driver.port.write
            t.driver.port.write = answer
            params = {
                "credential": alias,
                "start": 0,
                "epoch": t.epoch,
                "total_ms": 1400,
                "first_ms": 220,
            }
            got = await h.call("send", **params)
            assert got["ok"] == (behavior == "ok")
            if behavior == "ok":
                assert calls == ["account", "password"]
                h.s.receive(t, b"normal")
            elif behavior == "wrong":
                assert not calls and not counter
            else:
                assert t.masked
                if behavior == "echo":
                    assert calls == ["account"] and got["code"] == "authentication_rejected"
                if behavior in ("silent", "late"):
                    assert got["code"] == "first_timeout" and calls == ["account"]
                if behavior == "late":
                    h.s.receive(t, b"key?")
                    assert calls == ["account"]
                h.s.receive(t, creds["account"].encode())
            again = await h.call("send", **params)
            assert not again["ok"] and len(calls) <= 2
            visible = [got, again, await h.call("tasks"), h.s.audit]
            if h.key in h.s.tasks:
                for actor in ("A", "B"):
                    visible.append(await h.call("read", actor))
                visible.append(await h.call("export", start=0, end=t.rx.tail, epoch=t.epoch))
                visible.append(await h.call("cancel", capture=True))
            assert bytes(t.rx.data) in (b"user?", b"key?", b"user?normal")
            combined = repr(visible).encode() + b"".join(
                p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()
            )
            for value in creds.values():
                marker = value.encode()
                assert marker not in combined and marker.hex().encode() not in combined
        finally:
            await h.stop()

    asyncio.run(run())


@pytest.mark.parametrize("failure", ["partial", "timeout", "error", "cancel", "expired"])
def test_write_02_10_11(tmp_path, failure):
    """@brief 可中断阻塞写，取消不能带来自动重发。"""

    async def run():
        h = Bench(tmp_path)
        t = await h.start()
        called = []
        entered = threading.Event()
        done = threading.Event()

        def write(raw):
            called.append(raw)
            entered.set()
            if failure == "partial":
                return 2
            if failure == "timeout":
                raise serial.SerialTimeoutException()
            if failure == "error":
                raise OSError()
            done.wait(0.6)
            return 2

        t.driver.port.write = write
        t.driver.port.cancel_write = done.set
        op = asyncio.create_task(h.call("send", data="READ\r\n", operation="current", write_ms=180))
        assert await asyncio.to_thread(entered.wait, 1)
        if failure == "cancel":
            assert (await h.call("cancel", operation="current"))["ok"]
        result = await op
        assert (
            result["code"]
            == {
                "partial": "short_write",
                "timeout": "write_timeout",
                "error": "write_unknown",
                "cancel": "cancelled",
                "expired": "write_timeout",
            }[failure]
        )
        assert result["written"] == (None if failure in ("timeout", "error") else 2)
        assert called == [b"READ\r\n"] and t.unsynced
        await h.stop()

    asyncio.run(run())


def test_human_01_08(tmp_path):
    """@brief 人工只反馈，恢复后需要重新查询。保留、监听、归还分别建立边界。"""

    async def run():
        h = Bench(tmp_path)
        t = await h.start()
        mark = await h.call("mark", pause_ms=1000)
        assert mark["human_until"] and (await h.call("send", data="READ\r\n"))["code"] == "paused"
        event = {"device": A.name, "epoch": t.epoch, "feedback": True}
        assert (await h.call("resume", **event))["recheck_from"] == 0
        assert not (await h.call("resume", **event))["ok"]
        assert (await h.call("capture", duration_ms=90))["ok"]
        assert (await h.call("release"))["retained"]
        assert (await h.call("acquire", "B", device="bench"))["code"] == "busy"
        await asyncio.sleep(0.11)
        h.s.sweep()
        assert not t.driver.port.is_open and not h.s.tasks
        newer = await h.start()
        assert newer.epoch != t.epoch and (await h.call("release"))["ok"]

    asyncio.run(run())


def test_archive_04_06_07_12(tmp_path):
    """@brief 覆盖故障前窗、按项目过滤与压缩原文读回。"""
    import gzip

    async def run():
        h = Bench(tmp_path)
        t = await h.start()
        try:
            h.s.receive(t, b"before")
            f = await h.call("capture", mode="fault", duration_ms=900)
            assert f["pretrigger_short"] and f["ready"]
            h.s.receive(t, b"after")
            saved = await h.call("cancel", capture=True)
            assert saved["issue"] is None
            assert b"before".hex() in open_text(saved["files"][0])
            assert (await h.call("storage_status", project="else"))["known_bytes"] == 0
            assert (await h.call("storage_status", project="host", run=t.id))["protected_bytes"] > 0
            assert (await h.call("capture", mode="continuous", duration_ms=2000))["ready"]
            h.s.receive(t, b"retained")
            result = await h.call("cancel", capture=True)
            assert result["files"][0].endswith(".gz")
            with gzip.open(result["files"][0]) as file:
                assert b"retained".hex().encode() in file.read()
        finally:
            await h.stop()

    def open_text(name):
        from pathlib import Path

        return Path(name).read_text(encoding="utf8")

    asyncio.run(run())
