"""用临时交付副本和受控子进程验证安装与切换分支，独立安装另测。"""

import importlib.metadata
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from zipfile import ZipFile

import pytest
import pywintypes
import win32pipe

from serial_mcp import __version__ as V
from serial_mcp import release
from serial_mcp.runtime import Refusal
from serial_mcp.storage import atom
from tools import manage, package


@pytest.fixture
def kit(tmp_path, monkeypatch):
    out = tmp_path / "kit"
    out.mkdir()
    wheel = out / f"serial_mcp-{V}-py3-none-any.whl"
    with ZipFile(wheel, "w") as f:
        for path in Path("src/serial_mcp").glob("*.py"):
            f.write(path, "serial_mcp/" + path.name)
    (out / "requirements.txt").write_text("fixture", encoding="utf8")
    with monkeypatch.context() as m:
        run = Mock()
        m.setattr(subprocess, "run", run)
        package.package(out, "commit-A")
        assert run.call_count == 3
    return out / "package.json"


def test_package_06_07_09(kit, monkeypatch):
    """校验以独立基线、协议和依赖锁为输入，不能由待测清单给自己背书。"""
    lock = Path("uv.lock").read_bytes()
    meta = json.loads(kit.read_bytes())

    def check(src="commit-A", raw=lock, v=V, p=2):
        return release.check_delivery(kit.parent, src, raw, v, adapter_protocol=p)

    assert check() == meta["checksum"] == check(p=2)
    for args, code in [
        (("B",), "source_conflict"),
        (("commit-A", b"bad"), "baseline"),
        (("commit-A", lock, V, 3), "compatibility"),
    ]:
        with pytest.raises(Refusal, match=code):
            check(*args)
    for changes, code in [
        ({"dependencies": ""}, "metadata"),
        ({"migration": None}, "metadata"),
        ({"components": dict(meta["components"], client="0.0.1")}, "components"),
        ({"source": "commit-B"}, "source_conflict"),
        ({"checksum": ""}, "checksum"),
        ({"tools": []}, "tools"),
        ({"dependencies": "bad"}, "dependencies"),
        ({"files": {"../outside.py": ""}}, "invalid_source"),
        ({"files": {}}, "source_set"),
        ({"files": dict(meta["files"], transport_py="")}, "invalid_source"),
        ({"files": {**meta["files"], "pipe.py": "wrong"}}, "file_mismatch"),
    ]:
        atom(kit, {**meta, **changes})
        with pytest.raises(Refusal, match=code):
            check()
    atom(kit, meta)
    (kit.parent / "bindings.json").touch()
    with pytest.raises(Refusal, match="unexpected_files"):
        check()
    monkeypatch.setattr(subprocess, "run", Mock())
    with ZipFile(next(kit.parent.glob("*.whl")), "a") as f:
        f.writestr("Tests/hostsim.py", "")
    with pytest.raises(ValueError, match="fixture"):
        package.package(kit.parent, "commit-A")


def test_installer_06_01_05(kit, tmp_path, monkeypatch):
    """预览、离线缺包、残留、复装和固定入口不触碰外部配置。"""
    home = tmp_path / "home"

    def cli(*args):
        monkeypatch.setattr(sys, "argv", ["manage", *map(str, args), "--home", str(home)])
        manage.main()

    with pytest.raises(SystemExit):
        manage.folder(home, "../bad")
    cli("plan", kit)
    assert not home.exists()
    (kit.parent / "wheelhouse").mkdir()
    calls = []

    def capture(command, **kw):
        assert not kw["shell"] and kw["check"]
        calls.append(command)
        if "venv" in command:
            Path(command[-1]).mkdir()

    monkeypatch.setattr(subprocess, "run", Mock(side_effect=subprocess.CalledProcessError(1, "uv")))
    with pytest.raises(subprocess.CalledProcessError):
        cli("install", kit, "--offline")
    assert not manage.folder(home, V).exists()
    monkeypatch.setattr(subprocess, "run", capture)
    for _ in range(2):
        cli("install", kit, "--offline")
    assert len(calls) == 7 and "--no-index" in calls[0] and "--offline" in calls[1]
    alt = tmp_path / "isolated"
    (kit.parent / "wheelhouse").rmdir()
    manage.prepare(alt, kit, True, False)
    assert "--no-index" not in calls[7]
    atom(home / "current.json", {"version": V})
    atom(home / "previous.json", {"version": "0.0.1"})
    cli("show")
    cli("activate", V)
    cli("rollback")
    assert "0.0.1" in calls[-1][0]
    spy = Mock(return_value=0)
    monkeypatch.setattr(subprocess, "call", spy)
    for action in [("run",), ("admin", "list", "--flag")]:
        with pytest.raises(SystemExit) as err:
            cli(*action)
        assert not err.value.code
    assert spy.call_args.args[0][-3:] == ["serial_mcp.approval", "list", "--flag"]
    (kit.parent / "requirements.txt").write_bytes(b"tamper")
    with pytest.raises(SystemExit, match="校验失败"):
        cli("install", kit)


def test_release_06_05_06(kit, tmp_path, monkeypatch):
    """拒切活动实例、未知索引和进入切换窗口的申请。失败时旧指针不变。"""
    config = tmp_path / "conf"
    config.mkdir()
    monkeypatch.setenv("SERIAL_MCP_HOME", str(config))
    candidate = manage.folder(tmp_path, V)
    candidate.mkdir(parents=True)
    monkeypatch.setattr(sys, "prefix", str(candidate))
    monkeypatch.setattr(importlib.metadata, "version", lambda name: V)
    (candidate / "package.json").write_bytes(kit.read_bytes())
    copy = kit.with_name("copy.json")
    copy.write_bytes(kit.read_bytes())
    release.main(["verify", str(copy)])
    for args in [[], ["invalid", "no"]]:
        with pytest.raises(SystemExit):
            release.main(args)
    monkeypatch.setattr(win32pipe, "WaitNamedPipe", Mock())
    with pytest.raises(RuntimeError, match="service_active"):
        release.switch_version(tmp_path)
    monkeypatch.setattr(
        win32pipe, "WaitNamedPipe", Mock(side_effect=pywintypes.error(2, "pipe", "gone"))
    )
    idx = config / "storage-index.json"
    atom(idx, {"format": 999})
    with pytest.raises(Refusal, match="index_version"):
        release.switch_version(tmp_path)
    assert not (tmp_path / "current.json").exists()
    idx.unlink()
    release.main(["activate", str(tmp_path)])
    atom(idx, {"format": 1})
    release.switch_version(tmp_path)
    assert manage.current(tmp_path) == V
    service = SimpleNamespace(enabled=True, tasks={})

    def race(_):
        assert not service.enabled
        service.tasks["other"] = True
        return {"format": 1}

    with pytest.raises(Refusal, match="migration"):
        release.activate(service, tmp_path, V, bool, race, bool)
    assert service.enabled and service.tasks and manage.current(tmp_path) == V


def test_release_06_06_restore(tmp_path):
    """覆盖有无旧入口时的复核失败，以及成功切换后可回退。"""
    manage.folder(tmp_path, V).mkdir(parents=True)
    service = SimpleNamespace(tasks={}, enabled=True)
    ptr = tmp_path / "current.json"
    for old in (None, "0.0.1"):
        if old:
            atom(ptr, {"version": old})
        with pytest.raises(Refusal, match="verification"):
            release.activate(service, tmp_path, V, bool, lambda _: {"format": 1}, lambda _: False)
        assert service.enabled
        assert manage.current(tmp_path) == old if old else not ptr.exists()
    release.activate(service, tmp_path, V, bool, lambda _: {"format": 1}, bool)
    assert manage.current(tmp_path, "previous") == "0.0.1"
