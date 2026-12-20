"""仅使用 pytest 的临时文件。人工保留和项目证据不能被普通清理。"""

import gzip
import json
from pathlib import Path

import pytest
from test_service import invoke, start

from serial_mcp.service import Service
from serial_mcp.storage import Journal, Refusal, Store


def sample(store, name, size, reasons=()):
    """构造独立计量输入。"""
    p = store.root / ("run-" + name)
    p.write_bytes(b"X" * size)
    store.register(p, "run", reasons)
    return p


def test_directories_04_06_12(tmp_path):
    """对照根目录、大小、离线与重复引用。"""
    s = Store(tmp_path, retention=0, reserve=0)
    a = s.root
    sample(s, "active", 60, ["active"])
    sample(s, "old", 40)
    s.switch(tmp_path / "next")
    p = sample(s, "pin", 30, ["pin", "critical"])
    s.register(p, "run", ["pin", "critical"])
    view = s.status()
    assert view["total_bytes"] == 130 and view["eligible_bytes"] == 40 and view["protected_bytes"] == 90
    away = a.rename(tmp_path / "away")
    assert s.status()["total_bytes"] is None
    assert s.status()["known_bytes"] == 30
    away.rename(a)
    assert Store(tmp_path).status()["known_bytes"] == 130
    assert Store(tmp_path / "empty").status()["total_bytes"] == 0


def test_rotate_04_07(tmp_path, monkeypatch):
    """精确计量到边界，压缩错误不得销毁原件。"""
    tick = [0]
    s = Store(tmp_path, clock=lambda: tick[0], period=2, segment=20, reserve=0)
    j = Journal(s, "test", "formal")
    for n in [1, 2, 3]:
        j.append({"seq": n})
    assert [p.stat().st_size for p in j.files] == [20, 10]
    tick[0] = 2
    j.append({"seq": 4})
    j.seal()
    assert len(j.files) == 3
    p = j.compress(j.files[0])
    assert gzip.decompress(p.read_bytes()) == b'{"seq":1}\n{"seq":2}\n'
    original = j.files[1]
    monkeypatch.setattr(gzip, "compress", lambda *a: (_ for _ in ()).throw(OSError()))
    with pytest.raises(OSError):
        j.compress(original)
    assert original.read_bytes() == b'{"seq":3}\n'
    assert not s.status()["eligible_bytes"]


def test_protect_04_08_13(tmp_path):
    """预览失效、多重引用及受管集合。"""
    s = Store(tmp_path, retention=0, reserve=0)
    a = sample(s, "a", 100)
    b = sample(s, "b", 200)
    for r in ["active", "formal", "issue", "pin", "critical", "fault", "interrupted"]:
        sample(s, r, 10, [r])
    preview = s.cleanup("A")
    assert (preview["count"], preview["bytes"]) == (2, 300)
    with pytest.raises(Refusal):
        s.cleanup("A", preview["preview_id"])
    s.allow_cleanup = True
    s.files[str(b)]["reasons"] = ["pin", "critical"]
    with pytest.raises(Refusal):
        s.cleanup("A", preview["preview_id"])
    s.files[str(b)]["reasons"].remove("pin")
    second = s.cleanup("A")
    assert second["bytes"] == 100
    a.rename(tmp_path / "outside")
    a.write_bytes(b"Z" * 100)
    with pytest.raises(Refusal):
        s.cleanup("A", second["preview_id"])
    assert a.exists() and b.exists() and (tmp_path / "outside").exists()
    sample(s, "safe", 100)
    final = s.cleanup("A")
    assert s.cleanup("A", final["preview_id"])["removed_bytes"] == 100
    assert s.status()["protected_bytes"] == 370


def test_delete_failure_04_08(tmp_path, monkeypatch):
    """删除端错误必须按实际结果汇报。"""
    s = Store(tmp_path, retention=0, allow_cleanup=True)
    p = sample(s, "ordinary", 100)
    plan = s.cleanup("A")

    def refuse(path):
        raise PermissionError()

    monkeypatch.setattr(Path, "unlink", refuse)
    got = s.cleanup("A", plan["preview_id"])
    assert got["removed_bytes"] == 0 and got["failed"] == [str(p)] and p.exists()


def test_preflight_04_09(tmp_path):
    """精确到门槛，另测卷余量与日志写盘中断。"""
    tick = [0]
    s = Store(tmp_path, quota=100, retention=30, reserve=0, clock=lambda: tick[0])
    for n, level in [(79, 0), (80, 1), (81, 1), (89, 1), (90, 2), (91, 2), (99, 2), (100, 3), (101, 3)]:
        sample(s, "load", n)
        assert s.status()["level"] == level
    tick[0] = 30
    assert s.status()["eligible_bytes"] == 101
    with pytest.raises(Refusal, match="budget"):
        s.preflight()
    s.quota = 10000
    j = Journal(s, "r", "continuous")
    j.append({"seq": 1})
    s.reserve = 10**18
    j.append({"seq": 2})
    assert j.error and j.last == 1
    with pytest.raises(Refusal, match="low_space"):
        s.preflight()


def test_capture_and_export_04_02(tmp_path):
    """导出按原始区间核对，不改变读者游标。"""
    s = Service(Store(tmp_path, reserve=0))
    t = start(s)
    assert invoke(s, t, "capture", duration_ms=60000)["ready"]
    s.receive(s.tasks[t], bytes(range(16)))
    assert invoke(s, t, "observe", "B", start=4, end=12)["ok"]
    args = {"epoch": s.tasks[t].epoch}
    assert not invoke(s, t, "export", "B", start=0, end=16, **args)["ok"]
    result = invoke(s, t, "export", "B", start=4, end=12, **args)
    assert bytes.fromhex(json.loads(Path(result["file"]).read_text())["hex"]) == bytes(range(4, 12))
    assert invoke(s, t, "read", "B")["start"] == 4
    assert not invoke(s, t, "cancel", "B", capture=True)["ok"]
    assert invoke(s, t, "release")["retained"]
    summary = invoke(s, t, "cancel", capture=True)
    assert summary["run_bytes"] and not s.tasks
    assert b'"kind":"rx"' in Path(summary["files"][0]).read_bytes()


def test_offline_root_04_09_12(tmp_path):
    """当前根不可用或写入被打断，保留未知量和保护原因。"""
    s = Store(tmp_path, retention=0, reserve=0)
    folder = s.root.rename(tmp_path / "unavailable")
    assert s.status()["free_bytes"] is None and s.status()["unavailable"] == [str(s.root)]
    with pytest.raises(Refusal):
        s.preflight()
    folder.rename(s.root)
    j = Journal(s, "sample", "continuous")
    j.append({"seq": 1})
    j.path.write_bytes(b"changed")
    j.append({"seq": 2})
    assert j.error and j.last == 1
    j.seal()
    assert s.cleanup("admin")["count"] == 0
    assert "interrupted" in s.status()["details"][0]["reasons"]


def test_reader_bytes_01_13(tmp_path):
    """授权区间的读者不越界，不消耗另一读者位置。"""
    s = Service(Store(tmp_path))
    t = start(s)
    s.receive(s.tasks[t], bytes(range(10)))
    for a in ("B", "C"):
        assert invoke(s, t, "observe", a, start=4, end=8)["ok"]
    assert invoke(s, t, "read", "B", limit=1)["hex"] == "04"
    assert invoke(s, t, "read", "B", limit=3)["hex"] == "050607"
    assert invoke(s, t, "read", "C", limit=9)["hex"] == "04050607"
    for args in [{"start": 3}, {"start": 9}, {"limit": -1}]:
        assert not invoke(s, t, "read", "B", **args)["ok"]
    end = invoke(s, t, "read", "B")
    assert end["hex"] == "" and end["next"] == 8
