"""独立安装环境的 Windows IPC。仅结束本用例自己创建的模拟子进程。"""

import asyncio
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path

import pytest
from hostsim import Client

from serial_mcp import contract, pipe

pytestmark = pytest.mark.skipif(os.getenv("RUN_WINDOWS_IPC") != "1", reason="仅限隔离 Windows 安装")


@contextmanager
def start(home, exe=sys.executable, idle=15000):
    """在唯一临时根内启动一个已知的模拟服务。"""
    home.mkdir(parents=True, exist_ok=True)
    ready = home / "ready"
    ready.unlink(missing_ok=True)
    child = subprocess.Popen([exe, "-m", "run_process", str(home), str(idle)])
    try:
        for _ in range(300):
            if ready.exists():
                break
            assert child.poll() is None
            time.sleep(0.05)
        assert ready.exists()
        yield child
    finally:
        if child.poll() is None:
            child.terminate()
        child.wait(timeout=10)


def test_worker_01_01_04(tmp_path):
    """不同进程的执行者竞争同一接口，另一路序号独立，关闭所有入口后接收持续。"""
    with start(tmp_path, idle=1100) as worker:
        with (
            Client(tmp_path) as a,
            Client(tmp_path) as b,
            Client(tmp_path) as c,
            ThreadPoolExecutor(3) as pool,
        ):
            clients = (a, b, c)
            assert len(set(pool.map(lambda x: x.call("info")["instance"], clients))) == 1
            instance = a.call("info")["instance"]
            answers = list(
                pool.map(
                    lambda pair: pair[0].call("acquire", device=pair[1]),
                    zip(clients, ["SIM-A", "SIM-A", "SIM-B"]),
                )
            )
            assert sorted(r["code"] for r in answers) == ["busy", "ok", "ok"]
            n = int(not answers[0]["ok"])
            owner, other = clients[n], clients[1 - n]
            first = answers[n]["task"]
            second = answers[2]["task"]
            action = ["PING", "FAIL"][n]
            assert owner.call("send", task=first, data=action)["ok"]
            assert not other.call("send", task=first, data="FAIL")["ok"]
            assert c.call("send", task=second, data="SILENT")["ok"]
            assert owner.call("release", task=first)["ok"]
            new = other.call("acquire", device="SIM-A")["task"]
            assert first != new
            assert not owner.call("release", task=first)["ok"]
            assert not owner.call("send", task=first, data="FAIL")["ok"]
            assert other.call("send", task=new, data="PING")["ok"]
            assert other.call("release", task=new)["ok"]
            assert (tmp_path / "writes").read_text().splitlines() == [
                "SIM-A/" + action,
                "SIM-B/SILENT",
                "SIM-A/PING",
            ]
            assert c.call("capture", task=second, duration_ms=4000)["ready"]
            assert c.call("release", task=second)["retained"]
        time.sleep(2.3)
        with Client(tmp_path) as d:
            assert d.call("info")["instance"] == instance
            assert d.call("observe", task=second, start=0)["ok"]
            assert d.call("read", task=second)["text"].startswith("N1\nN2\n")
        assert worker.wait(timeout=8) == 0
    with start(tmp_path), Client(tmp_path) as fresh:
        assert fresh.call("info")["instance"] != instance
        assert not fresh.call("tasks")["tasks"]


def test_worker_01_09_04_06(tmp_path):
    """保留客户端，强制中断模拟进程，再创建同任务号同代次的新后台。"""
    with Client(tmp_path) as old:
        with start(tmp_path) as child:
            first = old.call("info")["instance"]
            prior = old.call("acquire", device="SIM-A")
            task = prior["task"]
            assert old.call("capture", task=task, duration_ms=15000)["ok"]
            assert old.call("send", task=task, data="SILENT")["written"] == 6
            last = old.call("status", task=task)["last_saved"]
            assert last
            child.terminate()
            child.wait(timeout=8)
        with start(tmp_path), Client(tmp_path) as owner:
            assert old.call("info")["instance"] != first
            details = owner.call("storage_status", run=task)["details"]
            # 新增 .log 后按格式检查，目录登记顺序不能用来推断哪个文件含结构化序号。
            assert len(details) == 2
            assert all(
                row["possible_gap"] and row["effect"] == "unknown" and "interrupted" in row["reasons"]
                for row in details
            )
            by_type = {Path(row["path"]).suffix: row for row in details}
            assert by_type[".jsonl"]["last_saved"] == last
            assert by_type[".log"]["last_saved"] is None
            assert Path(by_type[".log"]["path"]).read_bytes().endswith(b"TX  SILENT")
            assert not owner.call("tasks")["tasks"]
            now = owner.call("acquire", device="SIM-A")
            assert (
                now["task"] == task
                and now["generation"] == prior["generation"]
                and now["epoch"] != prior["epoch"]
            )
            for op, args in [
                ("resume", {"epoch": prior["epoch"], "device": "SIM-A"}),
                ("send", {"data": "SILENT"}),
                ("release", {}),
            ]:
                assert not old.call(op, task=task, **args)["ok"]
            assert owner.call("status", task=task)["control"]
            assert (tmp_path / "writes").read_bytes() == b"SIM-A/SILENT\n"
            assert owner.call("release", task=task)["ok"]


def test_versions_06_04(tmp_path):
    """使用两套实际解释器测相反方向的 stdio、适配层及不兼容的内部消息。"""
    from mcp import ClientSession, StdioServerParameters, stdio_client

    old = os.environ["QA_OLD_PYTHON"]

    async def run(home, exe, has_new):
        env = {
            "SERIAL_MCP_HOME": str(home),
            "PYTHONPATH": os.environ["PYTHONPATH"],
            "PYTHONUTF8": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        params = StdioServerParameters(command=exe, args=["-m", "hostsim"], env=env)
        with Client(home) as owner:
            info = owner.call("info")
            assert info["product"].endswith("dev7" if has_new else "dev6")
            for stage in ("dev", "verify"):
                assert contract.compatible(info, ["binary"])
                assert contract.compatible(info, ["text_log"]) == has_new
            async with stdio_client(params) as p, ClientSession(*p) as client:
                await client.initialize()
                for name, want in [("binary", True), ("text_log", has_new)]:
                    r = (await client.call_tool("serial_info", {"require": [name]})).structured_content
                    assert r["ok"] == want and r["instance"] == info["instance"]
                    if not want:
                        assert r["code"] == "missing_capability"
            assert not owner.call("tasks")["tasks"]
            task = owner.call("acquire", device="SIM-B")["task"]
            assert owner.call("capture", task=task, duration_ms=45000)["ok"]
            # 用相反版本的真实 Codex stdio 入口在在途任务上复核能力。只查模拟后台。
            probe = Path(__file__).with_name("codex_discovery.py")
            proc = await asyncio.to_thread(
                subprocess.run,
                [
                    exe,
                    str(probe),
                    os.environ["QA_MANAGER"],
                    "--peer",
                    str(home),
                    info["instance"],
                    "new" if has_new else "old",
                ],
                capture_output=True,
                check=False,
                timeout=45,
            )
            assert proc.returncode == 0 and b"same live worker" in proc.stdout, proc.stderr[-500:]
            with closing(pipe.connect_once(pipe.endpoint(home))) as h:
                pipe.packet(h, {"name": "info", "session": "f" * 32, "protocol": 0, "args": {}})
                assert pipe.read_packet(h)["code"] == "incompatible"
            assert owner.call("info")["instance"] == info["instance"]
            await asyncio.sleep(1.3)
            assert owner.call("read", task=task)["text"].startswith("N1\n")
            assert owner.call("cancel", task=task, capture=True)["ok"]
            assert owner.call("release", task=task)["ok"]

    for server, client, new in [(old, sys.executable, False), (sys.executable, old, True)]:
        home = tmp_path / ("new" if new else "old")
        with start(home, server, idle=60000):
            asyncio.run(run(home, client, new))


def test_versions_06_06(tmp_path):
    """只中断受控迁移子进程，旧安装读者拒绝未来格式。"""
    from serial_mcp.storage import Journal, Store, atom

    old = os.environ["QA_OLD_PYTHON"]
    (tmp_path / "versions" / "V").mkdir(parents=True)
    atom(tmp_path / "current.json", {"version": "before"})
    marker = tmp_path / "migrating"
    program = """
import sys,time
from pathlib import Path
from types import SimpleNamespace
from serial_mcp.release import activate
home=Path(sys.argv[1])
def hold(folder):
    (home/"migrating").touch()
    time.sleep(30)
activate(SimpleNamespace(enabled=True,tasks={}),home,"V",bool,hold,bool)
"""
    child = subprocess.Popen([sys.executable, "-I", "-c", program, str(tmp_path)])
    try:
        for _ in range(300):
            if marker.exists():
                break
            assert child.poll() is None
            time.sleep(0.05)
        assert marker.exists()
    finally:
        if child.poll() is None:
            child.terminate()
        child.wait(timeout=8)
    assert json.loads((tmp_path / "current.json").read_bytes())["version"] == "before"
    store = Store(tmp_path, reserve=0)
    j = Journal(store, "R", "formal")
    j.append({"seq": 1, "task": "R"})
    j.seal()
    sample = j.files[0].read_bytes()
    code = "from serial_mcp.storage import Store; import sys,pathlib; s=Store(pathlib.Path(sys.argv[1])); assert s.status()['known_bytes']>0"
    subprocess.run([old, "-I", "-c", code, str(tmp_path)], check=True)
    atom(store.index, {"format": 999})
    failed = subprocess.run([old, "-I", "-c", code, str(tmp_path)], capture_output=True, check=False)
    assert failed.returncode and b"index_version" in failed.stderr
    assert j.files[0].read_bytes() == sample and json.loads(store.index.read_bytes())["format"] == 999


def test_versions_06_01_05_06_07(tmp_path):
    """只在全新临时根复装、拒绝在线切换、回退及离线缺包。禁止操作已有安装。"""
    import shutil

    from serial_mcp import __version__, release
    from serial_mcp.runtime import Refusal
    from serial_mcp.storage import atom

    old = Path(os.environ["QA_OLD_KIT"])
    kit = Path(os.environ["QA_NEW_KIT"])
    source = os.environ["QA_COMMIT"]
    lock = Path(os.environ["QA_LOCK"]).read_bytes()
    manager = Path(os.environ["QA_MANAGER"])
    home = tmp_path / "installation"
    configuration = tmp_path / "profile"
    env = os.environ | {"SERIAL_MCP_HOME": str(configuration)}
    assert not home.exists()

    def manage(cmd, *args, success=True, variables=None):
        p = subprocess.run(
            [sys.executable, "-I", str(manager), cmd, *args, "--home", str(home), "--offline"],
            env=variables or env,
            capture_output=True,
            check=False,
            timeout=90,
        )
        assert (p.returncode == 0) == success, (cmd, p.stderr[-1800:])
        return p.stderr

    def version():
        return json.loads((home / "current.json").read_bytes())["version"]

    assert release.check_delivery(kit, source, lock, __version__)
    local = tmp_path / "copy"
    shutil.copytree(kit, local)
    meta = json.loads((kit / "package.json").read_bytes())
    for key in ("source", "dependencies", "migration"):
        atom(local / "package.json", meta | {key: ""})
        with pytest.raises(Refusal):
            release.check_delivery(local, source, lock, __version__)
    atom(local / "package.json", meta)
    (local / "bindings.json").touch()
    with pytest.raises(Refusal, match="unexpected_files"):
        release.check_delivery(local, source, lock, __version__)
    manage("install", str(old / "package.json"))
    manage("activate", "0.1.0.dev6")
    assert version() == "0.1.0.dev6"
    # 空缓存和空 wheelhouse 仅影响这一次子进程，旧配置与入口保持原状。
    (local / "wheelhouse").mkdir()
    err = manage(
        "install",
        str(local / "package.json"),
        success=False,
        variables=env | {"UV_CACHE_DIR": str(tmp_path / "empty")},
    )
    assert b"offline" in err.lower() or b"no solution" in err.lower()
    assert not (home / "versions" / __version__).exists() and version() == "0.1.0.dev6"
    oldexe = home / "versions" / "0.1.0.dev6" / "Scripts" / "python.exe"
    with start(configuration, oldexe, idle=60000), Client(configuration) as c:
        serial = c.call("info")["instance"]
        task = c.call("acquire", device="SIM-B", duration_ms=120000)["task"]
        assert c.call("capture", task=task, duration_ms=120000)["ready"]
        manage("install", str(kit / "package.json"))
        assert b"service_active" in manage("activate", __version__, success=False)
        assert version() == "0.1.0.dev6" and c.call("info")["instance"] == serial
        time.sleep(1.2)
        rows = c.call("read", task=task)["text"].splitlines()
        assert rows == [f"N{i + 1}" for i in range(len(rows))] and rows

        def refused():
            assert b"service_active" in manage("activate", __version__, success=False)
            assert version() == "0.1.0.dev6" and c.call("info")["instance"] == serial

        assert c.call("cancel", task=task, capture=True)["ok"]
        refused()
        assert c.call("mark", task=task, pause_ms=60000)["ok"]
        refused()
        assert c.call("release", task=task)["ok"]
        refused()
        only = c.call("acquire", device="SIM-A")["task"]
        assert c.call("capture", task=only, duration_ms=60000)["ready"]
        assert c.call("release", task=only)["retained"]
        refused()
        assert c.call("cancel", task=only, capture=True)["ok"]
    previous = (configuration / "storage-index.json").read_bytes()
    manage("activate", __version__)
    assert version() == __version__ and (configuration / "storage-index.json").read_bytes() == previous
    newexe = home / "versions" / __version__ / "Scripts" / "python.exe"
    with start(configuration, newexe), Client(configuration) as c:
        assert c.call("info")["product"] == __version__ and not c.call("tasks")["tasks"]
        assert c.call("storage_status")["known_bytes"] > 0
    manage("rollback")
    assert version() == "0.1.0.dev6"
    with start(configuration, oldexe), Client(configuration) as c:
        assert c.call("info")["product"] == "0.1.0.dev6" and c.call("storage_status")["known_bytes"] > 0
