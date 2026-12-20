"""独立单元验证，驱动、管道系统调用、凭据及安装命令均由可观察替身接收。"""

import asyncio
import json
import os
import sys
import threading
from contextlib import asynccontextmanager
from types import SimpleNamespace as Box
from unittest.mock import Mock

import pytest
import pywintypes
import serial
from test_physical import A, B, forbid_real_devices, profile  # noqa: F401
from test_rules import SESSION, Harness, Port

from serial_mcp import approval, entry, pipe, transport
from serial_mcp.runtime import Refusal
from serial_mcp.storage import Store, atom


def test_wire_02_06_11(monkeypatch):
    """pySerial 入口只接受注入的系统句柄替身。读阻塞、取消失败和拒写均有界。"""
    opt = approval.settings_for({})
    port = Mock(is_open=True, in_waiting=2)
    done = threading.Event()
    port.read.side_effect = [b"AB", OSError()]

    def factory(**params):
        assert params["port"] is None and params["baudrate"] == 115200
        return port

    d = transport.SerialPort(factory)
    transport.SerialPort(factory).close()
    d.open(A, opt)
    assert port.port == A.name and not port.rts and not port.dtr
    d.started.set()
    out = []
    d.loop = Box(call_soon_threadsafe=lambda f: f(), call_soon=lambda f: f())
    d.on_bytes = lambda b, at: out.append(b)
    d.on_loss = lambda *args: out.append(args[0])
    d._reader()
    assert out == [b"AB", "driver_error"]
    d.fault = None

    async def run():
        for err, expected in [
            (serial.SerialTimeoutException(), "write_timeout"),
            (OSError(), "write_unknown"),
            (2, None),
        ]:
            port.write.side_effect = [err]
            n, reason = await d.transmit(b"ok", lambda: None, lambda: 200)
            assert reason == expected and n == (2 if expected is None else None)
        assert (await d.transmit(b"x", lambda: None, lambda: 0)) == (0, "write_timeout")
        left = [1]
        assert (await d.transmit(b"x", lambda: left.clear(), lambda: len(left))) == (0, "write_timeout")
        entered = threading.Event()

        def stall(raw):
            entered.set()
            done.wait(2)
            return 1

        port.write.side_effect = stall
        try:
            wait = asyncio.create_task(
                d.transmit(b"x", lambda: None, lambda: 0 if entered.is_set() else 200)
            )
            assert await asyncio.to_thread(entered.wait, 1)
            assert await wait == (None, "write_unknown")
            assert port.cancel_write.called
            with pytest.raises(OSError, match="writer_pending"):
                d.close()
        finally:
            done.set()
        await d.tx_pending
        d.close()
        assert port.close.called
        # 接收线程只在内存句柄上启动，明确等到阻塞后再取消。
        d2 = transport.SerialPort(factory)
        port.read.side_effect = lambda _: done.wait(2) and b""
        done.clear()
        port.cancel_read.side_effect = done.set
        d2.open(A, opt)
        d2.listen(asyncio.get_running_loop(), lambda *_: None, lambda *_: None)
        d2.close()
        assert not d2.thread.is_alive()

    asyncio.run(run())


def test_service_01_04_07_02_11(tmp_path):
    """同一操作的驱动分段与异常短写分别核验。取消范围不能扩展到独立监听。"""

    async def run():
        for i, mode in enumerate(
            ["before", "partial", "full", "normal", "fault", "short", "timeout", "lost", "release"]
        ):
            h = Harness(tmp_path / str(i))
            t = await h.open()
            received = []
            entered = asyncio.Event()
            allow = asyncio.Event()

            async def respond(data, mode=mode, received=received, entered=entered, allow=allow, t=t):
                if mode == "fault":
                    raise OSError()
                if mode == "lost":
                    return None, "write_unknown"
                if mode == "timeout":
                    return None, "write_timeout"
                received.append(data[:2])
                if mode == "short":
                    return 2, None
                if mode != "partial":
                    received.append(data[2:])
                entered.set()
                await allow.wait()
                if mode == "normal":
                    t.driver.rx(b"OK\n", 1)
                return sum(map(len, received)), None

            t.driver.response = respond
            if mode == "before":
                await t.queue.acquire()
            action = asyncio.create_task(
                h.call(
                    "exchange", operation="one", data="READ\r\n", match={"kind": "line", "value": "OK"}
                )
            )
            await asyncio.sleep(0)
            if mode == "before":
                await h.call("cancel", operation="one")
                t.queue.release()
            if mode in ("partial", "full", "release", "normal"):
                await asyncio.wait_for(entered.wait(), 1)
                if mode == "release":
                    assert (await h.call("release"))["retained"]
                elif mode != "normal":
                    if mode == "full":
                        allow.set()
                        await asyncio.sleep(0.001)
                    assert (await h.call("cancel", operation="one"))["ok"]
                allow.set()
            out = await action
            assert (
                out["code"]
                == {
                    "before": "cancelled",
                    "partial": "cancelled",
                    "full": "cancelled",
                    "normal": "ok",
                    "short": "short_write",
                    "fault": "write_unknown",
                    "timeout": "write_timeout",
                    "lost": "write_unknown",
                    "release": "control_lost",
                }[mode]
            )
            assert out["written"] == {
                "before": 0,
                "partial": 2,
                "full": 6,
                "short": 2,
                "normal": 6,
                "release": 6,
            }.get(mode)
            assert len(t.driver.sent) == int(mode != "before")
            if mode == "normal":
                assert b"".join(received) == b"READ\r\n" and out["text"] == "OK\n"
                t.driver.lost("disconnected", 2)
                assert h.s.ended[-1]["history"][-1]["code"] == "ok"
            elif t.id in h.s.tasks:
                await h.call("release")
        h = Harness(tmp_path / "cancel")
        t = await h.open()
        capture = await h.call("capture", duration_ms=5000)
        op = asyncio.create_task(
            h.call("wait", match={"kind": "line", "value": "OK"}, operation="wait")
        )
        await asyncio.sleep(0)
        assert (await h.call("cancel", operation="wait"))["ok"]
        assert (await op)["code"] == "cancelled" and t.until == capture["until"]
        t.driver.rx(b"next", 1)
        assert (await h.call("cancel", capture=True))["last_saved"]
        assert t.driver.live and not (await h.call("release"))["retained"]
        assert not t.driver.live and not t.driver.sent

    asyncio.run(run())


def test_service_01_02_04_09_02_08(tmp_path, monkeypatch):
    """开口各失败位置、释放补偿、服务状态筛选和停机后现场核实。"""

    async def run():
        h = Harness(tmp_path)
        s = h.s
        assert (await s.call("A", "info", {"require": ["physical"]}))["physical"]
        assert len((await s.call("A", "list", {}))["devices"]) == 2
        assert (await s.call("A", "bind", {"alias": "bench", "device": A.name}))["ok"]

        async def acquire():
            return await s.call("A", "acquire", {"device": "bench"})

        for phase in ("open", "listen", "changed", "not_ready", "close"):
            d = Port()
            s.factory = lambda d=d: d

            def failed(*args):
                raise OSError()

            if phase in ("open", "listen"):
                setattr(d, phase, failed)
            if phase == "changed":
                d.listen = lambda *args: h.devices.clear()
            if phase == "not_ready":
                d.ready = lambda: False
            if phase == "close":
                d.listen = failed
                d.close = failed
            assert not (await acquire())["ok"]
            if phase == "close":
                assert s.owners
                d.close = lambda: None
                s.sweep()
            h.devices = [A, B]
            assert not s.owners and not s.opening and not s.tasks
        s.factory = Port
        t = await h.open()
        assert (await h.call("mark", pause_ms=30))["human_until"] == 30
        assert not (await h.call("send", data="READ\r\n"))["ok"]
        assert (await h.call("resume", feedback=True, device=A.name, epoch=t.epoch))["ok"]
        await h.call("observe", "B")
        t.driver.rx(b"\xff", 0)
        assert (await h.call("read", "B"))["text"] is None
        assert (await h.call("export", "B", epoch=t.epoch, start=0, end=1))["complete"]
        await h.s.call("A", "_exit", {})
        assert (await h.call("resume", "B", epoch=t.epoch, device=A.name))["control"]
        assert not (await h.call("send", data="READ\r\n"))["ok"]
        t.driver.close = Mock(side_effect=[OSError(), OSError(), None])
        assert (await h.call("release", "B"))["code"] == "close_failed"
        h.s.sweep()
        assert not s.tasks
        assert not (await s.call("B", "tasks", {}))["tasks"]

    asyncio.run(run())


def test_login_03_01_02_03(tmp_path):
    """受信验证窗口先关闭再取值。覆盖超窗、撤权以及保管库异常。"""

    async def run():
        for i, issue in enumerate(("ok", "oversize", "vault", "revoked", "timeout", "cancel")):
            h = Harness(tmp_path / str(i), **SESSION)
            t = await h.open()
            t.driver.rx(b"user?", 0)

            def vault(alias, kind, t=t, issue=issue):
                assert t.masked and alias == "isolated"
                if issue == "vault":
                    raise OSError("private")
                return "synthetic"

            h.s.vault = vault

            async def answer(raw, t=t, h=h, issue=issue):
                if issue == "oversize":
                    t.driver.rx(b"x" * 4097, 1)
                if issue == "revoked":
                    h.s.access.path("bench").unlink()
                if issue == "timeout":
                    h.ms = 6000
                if issue == "cancel":
                    await h.call("cancel", operation="login")
                t.driver.rx(b"key?" if len(t.driver.sent) == 1 else b"ready>", 1)
                return len(raw), None

            t.driver.response = answer
            r = await h.call("send", epoch=t.epoch, start=0, credential="isolated", operation="login")
            assert r["ok"] == (issue == "ok")
            assert "synthetic" not in repr((h.s.audit, r, t.recent))
            assert not t.pending

    asyncio.run(run())


def test_approval_03_01_04_10(tmp_path, monkeypatch):
    """以独立控制台替身和内存凭据表验证管理入口，绝不取用用户凭据。"""
    from contextlib import nullcontext

    import win32cred

    monkeypatch.setenv("SERIAL_MCP_HOME", str(tmp_path))
    fake = {}
    monkeypatch.setattr(win32cred, "CredWrite", lambda row, flags: fake.update(row))
    monkeypatch.setattr(win32cred, "CredRead", lambda *args: fake)
    monkeypatch.setattr(approval.getpass, "getpass", lambda prompt: "synthetic")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)

    def admin(cmd, value, confirmation=""):
        monkeypatch.setattr(sys, "argv", ["admin", cmd, str(value)])
        monkeypatch.setattr("builtins.input", lambda msg: confirmation)
        approval.main()

    admin("credential", "isolated")
    assert (
        approval.credential("isolated", "account")
        == approval.credential("isolated", "password")
        == "synthetic"
    )
    file = tmp_path / "profile"
    atom(file, profile())
    with pytest.raises(Refusal):
        admin("approve", file, "wrong")
    admin("approve", file, "bench")
    admin("show", "bench")
    admin("revoke", "bench")
    admin("log-root", tmp_path, str(tmp_path))
    c = Mock()
    c.call.return_value = {
        "ok": True,
        "directory": str(tmp_path),
        "count": 1,
        "preview_id": "X" * 32,
        "unavailable": [],
    }
    monkeypatch.setattr(pipe, "Client", lambda: nullcontext(c))
    admin("auto-cleanup", "lab", "lab")
    admin("stop-cleanup", "lab")
    admin("cleanup", "all", "X" * 32)
    assert not (tmp_path / ("confirmed-" + "X" * 32 + ".json")).exists()


def test_contract_06_01_02_08(monkeypatch):
    """以 SDK 回调核对公开名称及错误封装，入口由内存通道替代。"""
    from contextlib import nullcontext

    received = {}

    class Server:
        def __init__(self, name, **args):
            received.update(args)

        def create_initialization_options(self):
            return "config"

        async def run(self, *args):
            assert args == (1, 2, "config")

    @asynccontextmanager
    async def streams():
        yield (1, 2)

    monkeypatch.setattr(entry, "stdio_server", streams)
    monkeypatch.setattr(entry, "Server", Server)
    c = Mock()
    c.call.return_value = {"ok": True, "text": "probe"}

    async def run():
        await entry.serve(lambda: nullcontext(c))
        found = await received["on_list_tools"](None, None)
        assert len(found.tools) == 19
        for name in ("serial_info", "bad"):
            reply = await received["on_call_tool"](None, Box(name=name, arguments={}))
            assert reply.is_error == (name == "bad")

    asyncio.run(run())


def test_pipe_01_01_04_03_07(tmp_path, monkeypatch):
    """管道、线程交接、丢包和异用户拒绝。只替换系统调用，不使用实际串口。"""
    import win32file
    import win32pipe

    me = os.getpid()
    monkeypatch.setenv("SERIAL_MCP_HOME", str(tmp_path))
    assert pipe.base_dir() == tmp_path
    addr = pipe.endpoint(tmp_path)
    handle = Mock()
    for k, v in [
        ("CreateNamedPipe", handle),
        ("GetNamedPipeServerProcessId", me),
        ("GetNamedPipeClientProcessId", me),
        ("SetNamedPipeHandleState", None),
    ]:
        monkeypatch.setattr(win32pipe, k, Mock(return_value=v))
    monkeypatch.setattr(win32file, "FlushFileBuffers", Mock())
    monkeypatch.setattr(win32file, "CreateFile", Mock(return_value=handle))
    assert pipe.server_handle(addr, True) == handle == pipe.server_handle(addr, False)
    assert pipe.connect(tmp_path) == handle
    with monkeypatch.context() as m:
        m.setattr(pipe, "sid", Mock(side_effect=["other", "self"]))
        with pytest.raises(Refusal):
            pipe.connect_once(addr)
        assert handle.Close.called
    writes = []
    monkeypatch.setattr(win32file, "WriteFile", lambda handle, data: writes.append(json.loads(data)))
    packet = {"session": "A" * 32, "protocol": 2, "name": "info", "args": {}}
    monkeypatch.setattr(win32file, "ReadFile", lambda *_: (0, json.dumps(packet).encode()))
    monkeypatch.setattr(
        pipe.asyncio, "run_coroutine_threadsafe", lambda obj, loop: Box(result=lambda: obj)
    )
    service = Box(call=lambda *a: {"ok": True})
    pipe.handle_request(handle, None, service)
    assert writes[-1]["ok"]
    packet["protocol"] = 0
    pipe.handle_request(handle, None, service)
    assert writes[-1]["code"] == "incompatible"
    packet.clear()
    packet["protocol"] = 2
    pipe.handle_request(handle, None, service)
    assert writes[-1]["code"] == "transport_error"
    packet.update(ok=True)
    with pipe.Client(tmp_path) as c:
        assert c.call("send", task="task", data=b"abc")["ok"]
        assert writes[-1]["args"]["format"] == "hex"
        assert c.call("info")["ok"]
    c.close()
    c.stop.wait = Mock(side_effect=[False, True])
    c._heartbeat()
    c.stop.wait = Mock(return_value=False)
    c._send = Mock(side_effect=OSError())
    c._heartbeat()


def test_startup_01_01_09(tmp_path, monkeypatch):
    """首次启动慢时只能有一个启动者。期限耗尽显式拒绝。"""
    missing = pywintypes.error(2, "connect", "missing")
    busy = pywintypes.error(231, "connect", "busy")
    denied = pywintypes.error(5, "connect", "denied")
    popen = Mock()
    monkeypatch.setattr(pipe.subprocess, "Popen", popen)
    for seq, expected in [([missing, missing, missing, busy, 1], 1), ([busy, 2], 2)]:
        monkeypatch.setattr(pipe, "connect_once", Mock(side_effect=seq))
        assert pipe.connect(tmp_path) == expected
    assert popen.call_count == 1
    for seq in [[denied], [missing, denied]]:
        monkeypatch.setattr(pipe, "connect_once", Mock(side_effect=seq))
        with pytest.raises(pywintypes.error):
            pipe.connect(tmp_path)
    monkeypatch.setattr(pipe, "connect_once", Mock(side_effect=missing))
    with monkeypatch.context() as m:
        m.setattr(pipe, "time", Box(sleep=lambda _: None, monotonic=Mock(side_effect=[0, 1, 7])))
        with pytest.raises(Refusal, match="startup_timeout"):
            pipe.connect(tmp_path)
    assert popen.call_count == 2
    with monkeypatch.context() as m:
        m.setattr(pipe, "server_handle", Mock(return_value=Mock()))
        m.setattr(pipe.threading.Thread, "start", lambda _: None)
        atom(tmp_path / "log-root.json", {"directory": str(tmp_path / "new")})
        asyncio.run(pipe.serve(tmp_path, 0))
        assert (tmp_path / "new").is_dir()
        m.setattr(pipe, "server_handle", Mock(side_effect=[denied, missing]))
        asyncio.run(pipe.serve(tmp_path, 0))
        with pytest.raises(pywintypes.error):
            asyncio.run(pipe.serve(tmp_path, 0))


def test_service_01_04_09_late(tmp_path):
    """启动超时不能重新占用迟到句柄。迟到关闭失败时保持隔离到关闭成功。"""

    async def run():
        for broken in (False, True):
            h = Harness(tmp_path / str(broken))
            s = h.s
            p = Port()
            stop = threading.Event()

            def late(*args, stop=stop, p=p):
                stop.wait(3)
                p.live = True

            p.open = late
            close = p.close
            p.close = Mock(side_effect=OSError() if broken else close)
            s.factory = lambda p=p: p
            s.open_timeout = 0.04
            await s.call("A", "bind", {"alias": "bench", "device": A.name})
            for code in ["open_timeout", "busy"]:
                assert (await s.call("A", "acquire", {"device": "bench"}))["code"] == code
            stop.set()
            await next(iter(s.pending_open.values()))
            await asyncio.sleep(0)
            assert p.close.called and bool(s.owners) == broken and not s.opening
            p.close = close
            s.sweep()
            assert not p.live and not s.owners

    asyncio.run(run())


def test_service_01_05_08_02_09_04_06(tmp_path):
    """任务到期、已封存段补读、撤权和过期的人机反馈。"""
    from serial_mcp.stream import Ring

    async def run():
        h = Harness(tmp_path)
        s = h.s
        t = await h.open()
        for role, total in [("test", 1), ("other", 0)]:
            assert len((await s.call("A", "list", {"role": role}))["devices"]) == total
        s.bindings["missing"] = B
        assert len((await s.call("A", "list", {"role": "test"}))["devices"]) == 1
        assert (await h.call("status"))["ok"]
        assert (await h.call("mark", pause_ms=2000))["human_until"] == 2000
        t.rx = Ring(4)
        t.driver.rx(b"old", 0)
        assert (await h.call("capture", duration_ms=1200, mode="fault"))["pretrigger_short"]
        t.driver.rx(b"next", 1)
        h.ms = 1200
        s.sweep()
        assert t.capture is None and s.completed[-1]["last_saved"]
        assert (await h.call("read", start=0, backfill=True))["hex"] == b"oldnext".hex()
        assert (await s.call("A", "storage_status", {"run": t.id}))["completed"]
        assert (await s.call("A", "storage_cleanup", {}))["ok"]
        assert s._run_size([tmp_path / "missing"]) is None
        assert not s._close_capture(t)
        h.ms = 2000
        s.sweep()
        assert t.lease.reason == "human_timeout"
        t.driver.lost("late", 1)
        t.driver.rx(b"late", 1)
        assert not s.tasks and t.rx.tail == 7
        t = await h.open()
        t.driver.rx(b"previous", h.ms)
        h.ms += 600001
        t.driver.rx(b"new", h.ms)
        assert len(t.recent) == 1
        s.sweep()
        assert not s.tasks

    asyncio.run(run())


def test_service_02_08_10_11_limits(tmp_path):
    """有效期内分别触发过量、遮蔽、乱序失权和物理接收错误。"""

    async def run():
        for mode in [
            "disconnected",
            "event_overflow",
            "search_limit",
            "redacted",
            "invalid_response",
            "control_lost",
            "capture_incomplete",
            "freeze",
            "exit",
        ]:
            h = Harness(tmp_path / mode)
            t = await h.open()
            if mode in ("capture_incomplete", "disconnected"):
                assert (await h.call("capture", duration_ms=8000))["ready"]
            action = asyncio.create_task(
                h.call(
                    "wait", start=0, epoch=t.epoch, operation="W", match={"kind": "line", "value": "OK"}
                )
            )
            await asyncio.sleep(0)
            assert "W" in t.pending
            if mode == "event_overflow":
                for _ in range(4097):
                    t.driver.rx(b"x", 0)
            elif mode == "disconnected":
                t.writing = True
                t.driver.lost("gone", 0)
                assert t.driver.interrupted
                t.writing = False
            elif mode == "capture_incomplete":
                t.capture.error = "incomplete_capture"
                assert (await h.call("send", data="READ\r\n"))["code"] == "capture_incomplete"
            elif mode in ("freeze", "exit"):
                t.writing = True
                if mode == "freeze":
                    t.lease.expires = h.ms = 3
                    h.s.sweep()
                else:
                    await h.s.call("A", "_exit", {})
                assert t.driver.interrupted
                t.writing = False
            else:
                if mode == "redacted":
                    t.rx.hide(1)
                if mode == "control_lost":
                    t.lease.freeze(0)
                t.driver.rx(
                    {"search_limit": b"X" * 65537, "invalid_response": b"\xff\n"}.get(mode, b"OK\n"), 1
                )
            t.wake.set()
            result = await asyncio.wait_for(action, 2)
            assert result["code"] == ("control_lost" if mode in ("freeze", "exit") else mode)
            assert not t.driver.sent
            if t.capture:
                await h.call("cancel", capture=True)
            h.s.disconnect(t)

    asyncio.run(run())


def test_pipe_01_01_05_accept(monkeypatch, tmp_path):
    """并发连接在 accept 前已就绪、连接器退出和客户端握手失败。"""
    from unittest.mock import Mock

    import win32pipe

    missing = pywintypes.error(2, "pipe", "missing")
    monkeypatch.setattr(
        win32pipe,
        "ConnectNamedPipe",
        Mock(side_effect=[pywintypes.error(535, "pipe", "already"), missing]),
    )
    monkeypatch.setattr(pipe, "server_handle", Mock())
    monkeypatch.setattr(pipe.threading.Thread, "start", Mock())
    with pytest.raises(pywintypes.error):
        pipe.accept("mock", None, None, None)
    with pipe.Client(tmp_path) as client:
        assert not client.worker
    with monkeypatch.context() as m:
        m.setattr(pipe, "read_packet", Mock(side_effect=OSError()))
        m.setattr(pipe, "packet", Mock(side_effect=OSError()))
        pipe.handle_request(Mock(), None, None)
    svc = Mock()
    svc.idle_due.side_effect = [False, True]
    asyncio.run(pipe.serve(tmp_path, 100, lambda store: svc))
    assert svc.sweep.call_count == 2


def test_archive_04_07_09_02_12(tmp_path, monkeypatch):
    """队列过载、写入失败、中断保护和压缩的线程内边界。"""
    from serial_mcp.storage import Journal, QueuedJournal
    from serial_mcp.stream import Ring, scoped_hit

    store = Store(tmp_path, reserve=0)
    monkeypatch.setattr(threading.Thread, "start", lambda _: None)
    q = QueuedJournal(store, "R", "continuous", "P", capacity=1)
    q.append({"seq": 1})
    q.append({"seq": 2})
    q.append({"seq": 3})
    assert q.error == "archive_overflow"
    q.stop.set()
    q._work()
    assert q.last == 1 and "interrupted" in store.files[str(q.files[0])]["reasons"]
    q.worker = Mock()
    q.seal()
    assert q.error == "archive_pending"
    q.writer.append({"seq": 4})
    q.writer.seal()
    assert q.last == 1
    for err in ("disk", "archive"):
        q = QueuedJournal(store, "R", "continuous", "P")
        q.append({"seq": 1})
        q.stop.set()
        with monkeypatch.context() as m:
            if err == "disk":
                m.setattr(store, "charge", Mock(side_effect=OSError()))
            else:
                m.setattr(Journal, "append", Mock(side_effect=OSError()))
            q._work()
        assert q.error == ("archive_failed" if err == "archive" else "incomplete_capture")
    q = QueuedJournal(store, "S", "continuous", "P")
    store.period = 0
    q.append({"seq": 1})
    q.append({"seq": 2})
    q.stop.set()
    q._work()
    assert not q.error and len(q.files) == 2 and all(p.suffix == ".gz" for p in q.files)
    r = Ring(10)
    r.append(b"ab")
    r.hide(1)
    r.append(b"cd")
    assert r.data == b"abcd"
    rule = {"kind": "line", "value": "OK", "ignore": "#"}
    for data, end in [(b"#OK\nOK\n", 7), (b"#OK\nBAD\n", -1)]:
        assert scoped_hit(data, rule, "ascii").end == end
    assert scoped_hit(b"OUT...\n", dict(rule, prefix="OUT"), "ascii").progress == 7


def test_service_01_05_private(tmp_path):
    """无权账号不能用任务号查询，允许恢复也仅在冻结时可见。"""

    async def run():
        h = Harness(tmp_path, observe=False, resume=True)
        t = await h.open()
        assert not (await h.call("status", "C"))["ok"]
        assert not (await h.s.call("C", "tasks", {}))["tasks"]
        t.lease.freeze(0)
        assert not (await h.call("status", "C"))["control"]
        h.s.disconnect(t)

    asyncio.run(run())
