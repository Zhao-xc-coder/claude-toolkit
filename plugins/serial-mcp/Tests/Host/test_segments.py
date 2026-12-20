"""日志及证据测试。只在 tmp_path 下生成公开可控字节，不触及用户日志。"""

import asyncio
import gzip
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_windows import ClockPort

from serial_mcp.archive import extract, restore, view
from serial_mcp.storage import Journal, QueuedJournal, Refusal, Store, atom
from serial_mcp.stream import Ring


def test_coordinates_02_09_12_04_02(tmp_path):
    """有序原始字节跨越多个压缩段，独立验证分页、遮蔽和缺失，不从其他任务取同位置。"""

    async def run():
        h = ClockPort(tmp_path)
        t = await h.open()
        t.rx = Ring(8)
        h.s.store.segment = 200
        await h.call("observe", "slow", start=0)
        assert (await h.call("capture", duration_ms=5000))["ready"]
        journal = t.capture
        fast = []
        for i in range(0, 12, 3):
            h.feed(i, bytes(range(i, i + 3)))
            fast.append((await h.call("read", limit=3))["hex"])
        assert "".join(fast) == bytes(range(12)).hex()
        slow = await h.call("read", "slow", limit=3)
        assert slow["missing"] == [0, 3] and slow["next"] == 3
        slow = await h.call("read", "slow", limit=3)
        assert slow["missing"] == [3, 4] and slow["hex"] == "0405"
        assert (await h.call("cancel", capture=True))["issue"] is None
        for f in list(journal.files):
            journal.compress(f)
        back = await h.call("read", "slow", start=0, limit=12, backfill=True)
        assert back["hex"] == bytes(range(12)).hex() and back["complete"]
        assert [p["source"] for p in back["parts"]] == ["archive", "memory"]
        journal.files[1].rename(tmp_path / "unavailable")
        back = await h.call("read", "slow", start=0, limit=12, backfill=True)
        assert back["gaps"] == [[0, 3]] and back["next"] == 12
        await h.call("release")
        # 固定原位置 4～11，6、7 不可披露，9、10 原件另组丢失。
        h = ClockPort(tmp_path / "export")
        t = await h.open()
        t.rx = Ring(4)
        h.s.store.segment = 100
        await h.call("capture", duration_ms=5000)
        journal = t.capture
        h.feed(1, bytes(range(6)))
        h.s.redact(t, 2)
        for j in (8, 9, 11):
            h.feed(j, bytes(range(j, {8: 9, 9: 11, 11: 16}[j])))
        await h.call("cancel", capture=True)
        await h.call("observe", "B", start=4, end=12)
        assert not (await h.call("export", "B", epoch=t.epoch, start=0, end=16, backfill=True))["ok"]
        for f in list(journal.files):
            journal.compress(f)

        async def export():
            r = await h.call("export", "B", epoch=t.epoch, start=4, end=12, backfill=True)
            return json.loads(Path(r["file"]).read_text(encoding="utf8"))

        row = await export()
        assert not row["complete"] and not row["missing"] and row["masked"] == [[6, 8]]
        assert [x["hex"] for x in row["parts"]] == ["0405", "08090a0b"] and row["hex"] == ""
        assert (await h.call("read", "B", limit=2, backfill=True))["next"] == 6
        assert (await h.call("read", "B", limit=2, backfill=True))["masked"] == [[6, 8]]
        for f in journal.files:
            if b"090a" in gzip.decompress(f.read_bytes()):
                f.write_bytes(b"damaged")
        lost = await export()
        assert lost["missing"] == [9, 11] and lost["masked"] == [[6, 8]] and not lost["complete"]

    asyncio.run(run())


def test_hidden_02_12_04_02(tmp_path):
    """第 23 字节单独遮蔽。冲突的副本不能补缺，重叠、错轮和方向错误均不得通过。"""
    ring = Ring(25)
    ring.append(bytes(range(23)))
    ring.hide(1)
    ring.append(b"x")
    visible = view(ring, 22, 25)
    assert visible["masked"] == [[23, 24]] and not visible["gaps"] and not visible["hex"]
    ring.hide(1)
    ring.hide(2)
    assert ring.hidden(25, 28) == [(25, 28)]
    store = Store(tmp_path, reserve=0)
    item = {"seq": 1, "start": 22, "end": 25, "kind": "rx", "epoch": "r", "task": "id", "hex": "616263"}
    for i, change in enumerate(
        [{}, {"hex": "615863"}, {"epoch": "other"}, {"kind": "tx"}, {"kind": "masked", "start": 24}]
    ):
        journal = Journal(store, "id", "formal")
        journal.append(item | change)
        journal.seal()
    data, quality = restore(store, "id", "r", 22, 25)
    assert quality == bytes([1, 3, 2]) and data[0] == 97
    with pytest.raises(Refusal):
        extract([json.dumps(item)] * 2, "id", "r", 22, 25)
    with pytest.raises(Refusal):
        extract([json.dumps(item | {"hex": "aa"})], "id", "r", 22, 25)


def test_rotation_04_07(tmp_path, monkeypatch):
    """恰好达到、下一事件超限、超大载荷、时间与大小同时触发，压缩失败保留原文。"""
    now = [0]
    store = Store(tmp_path, clock=lambda: now[0], period=10, reserve=0)
    j = Journal(store, "a", "continuous")
    j.append({"seq": 1})
    store.segment = j.count * 2
    j.append({"seq": 2})
    assert len(j.files) == 1 and j.count == store.segment
    j.append({"seq": 3})
    assert len(j.files) == 2
    now[0] = 10
    j.append({"seq": 4, "hex": "00" * 1000})
    assert len(j.files) == 3 and j.count > store.segment
    now[0] = 20
    j.append({"seq": 5})
    assert len(j.files) == 4
    j.seal()
    assert [json.loads(line)["seq"] for p in j.files for line in p.read_bytes().splitlines()] == [
        1,
        2,
        3,
        4,
        5,
    ]
    p = j.files[0]
    raw = p.read_bytes()
    target = j.compress(p)
    assert gzip.decompress(target.read_bytes()) == raw
    src = j.files[1]
    with monkeypatch.context() as m:
        m.setattr(gzip, "compress", lambda raw: b"broken")
        with pytest.raises(OSError):
            j.compress(src)
    assert src.exists() and not src.with_suffix(".jsonl.gz").exists()
    assert "compression_failed" in store.files[str(src)]["reasons"]
    q = QueuedJournal(store, "b", "fault", "lab")
    q.append({"seq": 1})
    import time

    deadline = time.monotonic() + 2
    while not q.writer.path and time.monotonic() < deadline:
        time.sleep(0.01)
    now[0] = 40
    while q.writer.path and time.monotonic() < deadline:
        time.sleep(0.01)
    assert q.writer.path is None and len(q.files) == 1
    q.append({"seq": 2})
    q.seal()
    assert not q.error and len(q.files) == 2


def test_preview_04_08(tmp_path, monkeypatch):
    """手动授权仅对完整预览生效。项目间独立保护，删除失败与物理空闲量单列。"""
    s = Store(tmp_path, retention=5, reserve=0, clock=lambda: 100)

    def sample(name, size, reasons):
        path = s.root / ("run-" + name)
        path.write_bytes(b"x" * size)
        s.register(path, "r", reasons, "lab")
        s.files[str(path)]["time"] = 0
        return path

    a = sample("a", 100, [])
    b = sample("b", 200, [])
    for key in ("active", "formal", "critical", "defect", "pin", "fault", "interrupted"):
        sample(key, 7, [key])
    young = sample("young", 2, [])
    s.files[str(young)]["time"] = 99
    outside = tmp_path / "permanent"
    outside.write_bytes(b"archive")

    def preview():
        return s.cleanup("A", project="lab")

    def apply(ticket, allow=True):
        key = ticket["preview_id"]
        if allow:
            import time

            atom(
                s.home / ("confirmed-" + key + ".json"), {"preview_id": key, "until": time.time() + 20}
            )
        return s.cleanup("A", preview_id=key, project="lab")

    ticket = preview()
    assert (ticket["count"], ticket["bytes"]) == (2, 300)
    with pytest.raises(Refusal, match="cleanup_denied"):
        apply(ticket, False)
    s.protect(b, "reference/other")
    with pytest.raises(Refusal, match="preview_changed"):
        apply(ticket)
    s.protect(b, "defect/open")
    s.protect(b, "reference/other", False)
    assert preview()["bytes"] == 100
    s.protect(b, "defect/open", False)
    assert preview()["bytes"] == 300
    ticket = preview()
    s.files[str(b)]["project"] = "other"
    with pytest.raises(Refusal, match="preview_changed"):
        apply(ticket)
    ticket = preview()
    with monkeypatch.context() as m:

        def fail(*args):
            raise PermissionError()

        unlink = Path.unlink
        m.setattr(Path, "unlink", lambda p: fail() if p == a else unlink(p))
        result = apply(ticket)
        assert result["removed_bytes"] == 0 and result["failed"] == [str(a)]
    result = apply(preview())
    assert result["removed_bytes"] == 100 and "volume_free_delta" in result
    assert b.is_file() and not a.exists() and outside.read_bytes() == b"archive"


def test_budget_04_08_09(tmp_path, monkeypatch):
    """阈值前后各一字节及专项授权的每个维度，卷余量用替身。"""
    s = Store(tmp_path, quota=100, retention=0, reserve=50, clock=lambda: 20)
    path = s.root / "run-abc"
    for n in (79, 80, 81, 89, 90, 91, 99, 100, 101):
        path.write_bytes(b"x" * n)
        s.register(path, "test", [], "lab")
        assert s.status()["level"] == sum(n >= v for v in [80, 90, 100])
    permit = {
        "issued": 10,
        "until": 30,
        "project": "lab",
        "category": "continuous",
        "root": str(s.root),
    }
    grant = tmp_path / "auto-cleanup.json"
    for bad in [
        {"issued": 21},
        {"until": 20},
        {"root": str(tmp_path)},
        {"project": "other"},
        {"category": "formal"},
        None,
    ]:
        if bad is None:
            grant.unlink()
        else:
            atom(grant, permit | bad)
        with pytest.raises(Refusal, match="budget"):
            s.preflight(1, "lab")
        assert path.is_file()
    atom(grant, permit)
    s.protect(path, "pin/issue")
    with pytest.raises(Refusal):
        s.preflight(1, "lab")
    s.protect(path, "pin/issue", False)
    s.preflight(1, "lab")
    assert not path.exists()
    monkeypatch.setattr("serial_mcp.storage.shutil.disk_usage", lambda _: SimpleNamespace(free=51))
    s.preflight(1)
    with pytest.raises(Refusal, match="low_space"):
        s.preflight(2)
    with pytest.raises(Refusal, match="budget"):
        s.preflight(101)


def test_recovery_04_07_09(tmp_path, monkeypatch):
    """写盘失败、索引异常、进程意外中断及恢复。只修改临时测试根。"""

    async def run():
        h = ClockPort(tmp_path)
        t = await h.open()
        store = h.s.store
        assert (await h.call("capture", duration_ms=1000, mode="formal"))["ready"]
        h.feed(1, b"saved")
        last = t.capture.last
        with monkeypatch.context() as m:

            def unavailable(*args, **kwargs):
                raise PermissionError()

            m.setattr(Path, "open", unavailable)
            h.feed(2, b"memory")
        assert t.capture.last == last and t.capture.error
        assert (await h.call("wait", match={"kind": "length", "value": 1}))[
            "code"
        ] == "capture_incomplete"
        assert (await h.call("read"))["text"] == "savedmemory"
        failed = await h.call("cancel", capture=True)
        assert failed["issue"] and failed["memory"] == [0, 11]
        assert (await h.call("capture", duration_ms=600))["ready"]
        h.feed(3, b"new")
        assert not (await h.call("cancel", capture=True))["issue"]
        broken = Journal(store, "orphan", "continuous")
        broken.append({"seq": 1})
        restarted = Store(tmp_path, reserve=0)
        assert "interrupted" in restarted.files[str(broken.path)]["reasons"]
        with monkeypatch.context() as m:
            m.setattr(store, "save", unavailable)
            bad = Journal(store, "invalid", "formal")
            bad.append({"seq": 1})
            assert bad.error and bad.last is None

    asyncio.run(run())


def test_budget_04_06_09_interrupted(tmp_path):
    """截断尾部不是最后已提交位置，跨任务号和非法尾行不能重建序号。"""
    old = Store(tmp_path, reserve=0)
    log = Journal(old, "X", "continuous")
    log.append({"task": "X", "seq": 3})
    path = log.path
    with path.open("ab") as file:
        file.write(b'{"task":"X","seq":4')
    store = Store(tmp_path, reserve=0)
    info = store.status()["details"][0]
    assert info["last_saved"] == 3 and info["possible_gap"] and info["effect"] == "unknown"
    for data in (b'{"task":"Y","seq":8}\n', b"invalid\n", b""):
        path.write_bytes(data)
        assert store.status()["details"][0]["last_saved"] is None


def test_context_04_06_07_09(tmp_path, monkeypatch):
    """同轮相邻故障独立定位，在两种阶段标识下复查压缩副本故障后的保全。"""
    from test_rules import Harness

    async def run():
        for stage in ("dev", "verify"):
            h = Harness(tmp_path / stage, stage=stage)
            t = await h.open()
            for now in [0, 100000, 200000, 300000]:
                h.ms = now
                t.driver.rx(b"before", now)
            # 故障前窗不等于控制权时长，使用独立授时的夹具刷新阶段租约。
            t.lease.hard = 400000
            t.lease.expires = 350000
            for i in range(2):
                rec = await h.call("capture", duration_ms=3000, mode="fault")
                assert rec["ready"] and rec["pretrigger_ms"] == 300000 and not rec["pretrigger_short"]
                t.driver.rx(f"event{i}".encode(), h.ms)
                done = await h.call("cancel", capture=True)
                rows = [
                    json.loads(line)
                    for p in done["files"]
                    for line in Path(p).read_bytes().splitlines()
                ]
                assert rows[-1]["hex"] == f"event{i}".encode().hex()
                assert len([r for r in rows if r.get("hex") == b"before".hex()]) == 4
            assert (await h.call("capture", duration_ms=5000, mode="continuous"))["ok"]
            t.driver.rx(b"payload", h.ms)
            with monkeypatch.context() as m:
                m.setattr(gzip, "compress", lambda raw: b"broken")
                saved = await h.call("cancel", capture=True)
            assert saved["issue"] and Path(saved["files"][0]).is_file()
            assert not list(Path(saved["directory"]).glob("*.tmp"))
            await h.call("release")

    asyncio.run(run())
