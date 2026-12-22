"""A-11 目录、实时文本与回收增补。仅访问临时目录和内存回环。"""

import asyncio
import gzip
import json
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest
from test_batch import bench
from test_physical import A, forbid_real_devices, memory_port  # noqa: F401

from serial_mcp import approval, storage
from serial_mcp.runtime import Refusal
from serial_mcp.service import Service
from serial_mcp.storage import Journal, Store
from serial_mcp.textlog import Lines, TextLog
from serial_mcp.transport import SerialPort

AT = "2026-12-23T00:01:45.123456+08:00"
STAMP = datetime.fromisoformat(AT).astimezone().isoformat(" ", timespec="milliseconds")[:23]
PREFIX = rb"\[\d{4}-\d{2}-\d{2} \d\d:\d\d:\d\d\.\d{3}\] "


def test_global_path_04_06_12(tmp_path, monkeypatch):
    """升级保留旧索引，用户设置跨进程生效，显式隔离的数据根互不干扰。"""
    profile = tmp_path / "user"
    local = profile / "AppData" / "Local"
    home = local / "serial-mcp" / "local"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("SERIAL_MCP_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: profile)
    old = Store(home, reserve=0)
    before = Journal(old, "old", "formal")
    before.append({"seq": 1})
    before.seal()
    new = Store(home, configured=True, reserve=0)
    assert new.root == profile / "SerialMCP" / "logs"
    assert new.status()["known_bytes"] == before.files[0].stat().st_size
    assert before.files[0].is_file() and len(new.status()["roots"]) == 2
    target = tmp_path / "可见 日志"
    monkeypatch.setattr(sys, "argv", ["admin", "log-root", str(target)])
    approval.main()
    new.refresh_root()
    assert new.root == target == Store(home, configured=True).root
    assert Store(tmp_path / "isolated", configured=True).root == tmp_path / "isolated" / "logs"
    assert not list(target.iterdir())
    monkeypatch.setattr(sys, "argv", ["admin", "log-root", "default"])
    approval.main()
    new.refresh_root()
    assert new.root == profile / "SerialMCP" / "logs"
    with pytest.raises(Refusal):
        storage.physical_root("relative")


def test_lines_04_07():
    rx = f"[{STAMP}] RX  "
    tx = f"[{STAMP}] TX  "
    for data in ("中文 用户  \r\n\r\n\tline\n\n\rprompt> ", "abc\n", "X", "\r\n\r\n"):
        lines = Lines()
        whole = lines.render("RX", data.encode(), AT)
        split = Lines()
        pieces = b"".join(split.render("RX", bytes([b]), AT) for b in data.encode())
        assert pieces == whole
        assert whole.decode() == "".join(rx + part for part in data.splitlines(keepends=True))
    view = Lines()
    assert view.render("TX", b"help\r\n", AT).decode() == tx + "help\r\n"
    assert view.render("RX", b"prompt> ", AT).decode() == rx + "prompt> "
    assert view.render("TX", b"diag", AT).decode() == "\r\n" + tx + "diag"
    assert view.render("RX", b"\0\xff\x01A", AT).decode() == "\r\n" + rx + "[HEX 00 FF 01]A"
    assert view.render("RX", b"\xe4", AT) == b""
    assert view.render("RX", b"", AT, final=True) == b"[HEX E4]"
    view = Lines(True)
    assert view.render("RX", b"\x00\r\n", AT).decode() == rx + "[HEX] 00 0D 0A"
    assert view.render("RX", b"\xffA", AT) == b" FF 41"
    assert view.render("RX", b"", AT, final=True) == b""


def test_textwriter_legacy_roots_04_06_12(tmp_path, monkeypatch):
    """模拟虚拟目录地址变化，仅同一文件可转登记，重名替换件不迁移。"""
    home = tmp_path / "AppData" / "serial-mcp" / "local"
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "AppData"))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    store = Store(home, reserve=0)
    old = store.root
    path = old / "run-x.jsonl"
    path.write_bytes(b"legacy")
    store.register(path, "x", ["formal"])
    actual = tmp_path / "package" / "logs"
    actual.mkdir(parents=True)
    target = actual / path.name
    target.write_bytes(b"other")
    original = Path.resolve

    def redirect(p, strict=False):
        return actual if p == old else original(p, strict=strict)

    monkeypatch.setattr(Path, "resolve", redirect)
    store._resolve_history()
    assert str(path) in store.files and str(target) not in store.files
    path.replace(target)
    restored = Store(home, configured=True, reserve=0)
    restored.refresh_root()
    assert restored.root == tmp_path / "SerialMCP" / "logs"
    assert restored.files[str(target)]["run"] == "x" and str(path) not in restored.files
    assert restored.status()["known_bytes"] == 6
    restored.switch(restored.root)
    assert len(restored.data["roots"]) == 2
    restored.data["roots"].append(str(tmp_path / "unavailable"))
    restored._resolve_history()
    assert restored.status()["total_bytes"] is None


def test_textwriter_incomplete_04_07_09(tmp_path):
    """断电前缀、跨段 UTF-8 字符与时间轮转。"""
    tick = [0]
    store = Store(tmp_path, period=1, clock=lambda: tick[0], reserve=0)
    j = Journal(store, "trial", "formal", log_format="auto")
    assert j.text
    j.text._emit("RX", b"", AT)
    j.text._emit("RX", b"A\xe4", AT)
    tick[0] = 2
    j.text._emit("RX", b"\xb8\xad", AT)
    assert len(j.log_files) == 1 and j.log_files[0].read_bytes().endswith("A中".encode())
    j.text._emit("RX", b"other", AT)
    assert len(j.log_files) == 2
    j.append({"seq": 1, "kind": "tx_attempt", "hex": "4142", "at": AT})
    j.finish()
    assert j.error == "incomplete_capture"
    assert b"TX" not in j.log_files[-1].read_bytes()
    assert "interrupted" in store.files[str(j.log_files[-1])]["reasons"]


def test_textwriter_orders_04_07_09(tmp_path, monkeypatch):
    """单元验证写结果、延迟到达的 RX、截断字节、无数据及异常。"""
    store = Store(tmp_path, reserve=0, retention=0)

    def event(kind, data=b"", written=None):
        return {"kind": kind, "hex": data.hex(), "at": AT, "written": written}

    for n in (0, 2, None):
        w = TextLog(store, "run", "continuous", "lab", "auto")
        w.append(event("audit"))
        w.append(event("tx_result", written=2))
        w.append(event("tx_attempt", b"ABCD"))
        w.append(event("rx", b"X"))
        w.append(event("tx_result", written=n))
        w.append(event("rx", b"\xd0"))
        if n is None:
            with pytest.raises(Refusal, match="write_unknown"):
                w.close(False)
        else:
            w.close(False)
        raw = w.files[-1].read_bytes()
        assert (b"TX  AB" in raw) == (n == 2) and b"CD" not in raw
        assert raw.endswith(b"RX  X[HEX D0]")
    empty = TextLog(store, "empty", "continuous", "lab", "auto")
    empty.close(False)
    assert not empty.files[-1].read_bytes()
    bad = TextLog(store, "bad", "continuous", "lab", "auto")
    bad.append(event("rx", b"\xd0"))
    with monkeypatch.context() as m:
        m.setattr(store, "charge", lambda *_: (_ for _ in ()).throw(OSError()))
        with pytest.raises(OSError):
            bad.close(False)
    assert "interrupted" in store.files[str(bad.files[-1])]["reasons"]
    # 一次主动写无法确认时，仍然保留并标记在途接收。
    interrupted = TextLog(store, "stopped", "continuous", "lab", "auto")
    interrupted.append(event("tx_attempt", b"ABCD"))
    interrupted.append(event("rx", b"visible"))
    with pytest.raises(Refusal, match="write_unknown"):
        interrupted.close(False)
    assert interrupted.files[-1].read_bytes().endswith(b"RX  visible")


def test_abrupt_exit_04_09(tmp_path):
    """真实子进程写完无换行提示即退出，不走 Python 的正常关闭流程。"""
    child = """
import os,sys
from pathlib import Path
from serial_mcp.storage import Journal,Store
j=Journal(Store(Path(sys.argv[1]), reserve=0), "trial","continuous",log_format="auto")
j.append({"seq":1,"task":"trial","kind":"rx","hex":b"device> ".hex(),"at":sys.argv[2]})
assert not j.error
os._exit(0)
"""
    subprocess.run([sys.executable, "-B", "-c", child, str(tmp_path), AT], check=True, timeout=15)
    store = Store(tmp_path, reserve=0)
    rows = store.status()["details"]
    assert len(rows) == 2 and all("interrupted" in r["reasons"] for r in rows)
    assert next(store.root.glob("*.log")).read_bytes().endswith(b"RX  device> ")


def test_setting_during_capture_04_06_12(tmp_path):
    """使用配置入口更换目录，进行中的采集继续写原目录。"""

    async def run():
        store = Store(tmp_path, reserve=0, configured=True)
        s = Service(store, driver=lambda: SerialPort(memory_port))
        s.access.development(True)
        key = (await s.call("A", "acquire", {"device": A.name}))["task"]
        first = await s.call("A", "capture", {"task": key, "duration_ms": 3000})
        storage.atom(tmp_path / "log-root.json", {"directory": str(tmp_path / "new")})
        assert (await s.call("A", "info", {}))["log_root"] == first["directory"]
        await s.call("A", "cancel", {"task": key, "capture": True})
        assert (await s.call("A", "info", {}))["log_root"] == str(tmp_path / "new")
        second = await s.call("A", "capture", {"task": key, "duration_ms": 3000})
        assert Path(second["log_file"]).parent == tmp_path / "new"
        s.disconnect(s.tasks[key])
        assert s.completed[-1]["issue"] == "interrupted"
        assert Path(first["log_file"]).exists()

    asyncio.run(run())


def test_live_04_06_07_12(tmp_path):
    """使用 pySerial 独立回环，采集中立即读取，再核验结构化字节与解压。"""

    async def run():
        service = Service(Store(tmp_path, reserve=0), driver=lambda: SerialPort(memory_port))
        service.access.development(True)
        meta = await service.call(
            "A", "info", {"require": ["development_io", "text_log", "resolved_log_root"]}
        )
        assert meta["ok"]
        key = (await service.call("A", "acquire", {"device": A.name}))["task"]

        async def call(tool, **args):
            r = await service.call("A", tool, {"task": key, **args})
            assert r["ok"], r.get("code")
            return r

        paths = set()
        try:
            for i in range(3):
                start = await call("capture", duration_ms=8000)
                path = Path(start["log_file"])
                assert path.is_file() and path not in paths and path.suffix == ".log"
                assert meta["log_root"] == start["directory"] == str(path.parent)
                assert (await call("status"))["log_file"] == str(path)
                paths.add(path)
                msg = f"sample-{i} 中文\r\n\r\nprompt> "
                wire = msg.encode()
                result = await call(
                    "exchange", data=msg, match={"kind": "length", "value": len(wire)}, total_ms=3000
                )
                assert result["hex"] == wire.hex()
                for _ in range(200):
                    raw = path.read_bytes()
                    if raw.count(b"prompt> ") == 2:
                        break
                    await asyncio.sleep(0.01)
                assert re.findall(PREFIX + b"(TX|RX)  ", raw) == [b"TX"] * 3 + [b"RX"] * 3
                assert re.sub(PREFIX + b"(TX|RX)  ", b"", raw) == wire + b"\r\n" + wire
                saved = await call("cancel", capture=True)
                assert saved["log_files"] == [str(path)] and not saved["issue"]
                assert all(f.endswith(".jsonl.gz") for f in saved["files"])
                assert saved["run_bytes"] == sum(
                    Path(f).stat().st_size for f in saved["files"] + saved["log_files"]
                )
                with gzip.open(saved["files"][0], "rt", encoding="utf8") as f:
                    rows = [json.loads(line) for line in f]
                assert b"".join(bytes.fromhex(r["hex"]) for r in rows if r["kind"] == "rx") == wire
                assert path.read_bytes() == raw
            assert (await call("release"))["recovery"] == "no_pending_control"
        finally:
            for t in list(service.tasks.values()):
                service.disconnect(t)

    asyncio.run(run())


@pytest.mark.parametrize("count,reason", [(2, None), (None, "write_unknown"), (0, "write_timeout")])
def test_confirmed_tx_04_07_09(tmp_path, count, reason):
    async def run():
        s, _ = bench(tmp_path)
        s.access.development(True)
        task = (await s.call("A", "acquire", {"device": "COM80"}))["task"]
        t = s.tasks[task]

        async def reply(data):
            t.driver.rx(b"feedback", s.clock())
            return count, reason

        t.driver.response = reply
        r = await s.call("A", "capture", {"task": task, "duration_ms": 10000})
        sent = await s.call("A", "send", {"task": task, "data": "ABCD"})
        assert not sent["ok"]
        done = await s.call("A", "cancel", {"task": task, "capture": True})
        raw = Path(r["log_file"]).read_bytes()
        assert b"feedback" in raw and b"CD" not in raw
        assert (b"TX  AB" in raw) == bool(count)
        assert (b"TX  " in raw) == bool(count)
        assert bool(done["issue"]) == (count is None)
        await s.call("A", "release", {"task": task})

    asyncio.run(run())


def test_rotate_04_07_08_09(tmp_path):
    store = Store(tmp_path, segment=40, retention=0, reserve=0)
    log = Journal(store, "trial", "formal", log_format="auto")
    for i in range(8):
        log.append({"kind": "rx", "hex": f"fragment{i}\n".encode().hex(), "seq": i, "at": AT})
    log.finish()
    assert len(log.log_files) > 1 and not log.error
    assert re.sub(PREFIX + b"RX  ", b"", b"".join(p.read_bytes() for p in log.log_files)) == b"".join(
        b"fragment%d\n" % i for i in range(8)
    )
    status = store.status()
    assert (
        status["known_bytes"]
        == status["protected_bytes"]
        == sum(p.stat().st_size for p in log.files + log.log_files)
    )
    assert all(row["reasons"] == ["formal"] for row in status["details"])
    other = Journal(store, "second", "continuous", log_format="hex")
    other.append({"kind": "rx", "hex": "0a0d00ff", "seq": 1, "at": AT})
    assert other.log_files[0].read_bytes().endswith(b"[HEX] 0A 0D 00 FF")
    # 模拟进程消失，无机会正常封存。下一次启动将两个文件都标成中断。
    recovered = Store(tmp_path, retention=0, reserve=0)
    assert all(
        "interrupted" in recovered.files[str(p)]["reasons"] for p in other.log_files + other.files
    )
    assert recovered.status()["eligible_bytes"] == 0


def test_disable_and_reclaim_04_08_12(tmp_path):
    async def run():
        s, _ = bench(tmp_path)
        s.access.development(True)
        s.store.retention = 0
        s.store.allow_cleanup = True
        key = (await s.call("A", "acquire", {"device": "COM1"}))["task"]
        t = s.tasks[key]
        for display in ("off", "auto"):
            cap = await s.call(
                "A", "capture", {"task": key, "duration_ms": 5000, "log_format": display}
            )
            assert bool(cap["log_file"]) == (display == "auto")
            t.driver.rx(b"sample\r\n", s.clock())
            if display == "off":
                done = await s.call("A", "cancel", {"task": key, "capture": True})
                assert not done["log_files"]
            else:
                t.until = s.clock()
                s.sweep()
                assert not t.capture and s.completed[-1]["log_files"] == [cap["log_file"]]
        status = s.store.status()
        assert status["eligible_bytes"] == status["known_bytes"] > 0
        preview = s.store.cleanup("A")
        assert preview["count"] == 3
        s.store.cleanup("A", preview["preview_id"])
        assert not list(s.store.root.iterdir())
        await s.call("A", "release", {"task": key})

    asyncio.run(run())
