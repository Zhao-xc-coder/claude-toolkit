"""在服务、驱动和协议三层注入可复查的断点，不依赖硬件。"""

import asyncio
from types import SimpleNamespace

import pytest
from lcm_fixture import ShellSession
from test_contract import NAMES
from test_service import invoke, start

from serial_mcp.access import SensitiveWindow
from serial_mcp.contract import discovery_diff, info, negotiate
from serial_mcp.runtime import Refusal
from serial_mcp.service import Service, Simulated
from serial_mcp.storage import Store


def test_idle_01_11(tmp_path, monkeypatch):
    """控制、观察与独立采集分别挡住过期定时，检查冷启动二次探测及等待界限。"""
    from serial_mcp import pipe

    s = Service(Store(tmp_path))
    assert not s.idle_due(s.activity + 999, 1000) and s.idle_due(s.activity + 1000, 1000)
    asyncio.run(s.call("A", "info", {}))
    assert not s.idle_due(s.activity + 1001, 1000)
    t = start(s)
    assert not s.idle_due(s.activity + 31000, 1000)
    invoke(s, t, "capture", duration_ms=90000)
    invoke(s, t, "release")
    assert not s.idle_due(s.activity + 31000, 1000)
    invoke(s, t, "cancel", capture=True)
    asyncio.run(s.call("A", "_exit", {}))
    assert not s.tasks and s.idle_due(s.activity + 1000, 1000)
    seconds = [0]
    attempts = []
    starts = []

    def probe(addr):
        attempts.append(seconds[0])
        if len(attempts) == 2:
            return "existing"
        raise pipe.pywintypes.error(2, "test", "missing")

    monkeypatch.setattr(pipe, "connect_once", probe)
    monkeypatch.setattr(
        pipe,
        "subprocess",
        SimpleNamespace(
            CREATE_NO_WINDOW=1, DEVNULL=-1, Popen=lambda *a, **kw: starts.append(1) or "child"
        ),
    )
    monkeypatch.setattr(
        pipe,
        "time",
        SimpleNamespace(
            monotonic=lambda: seconds[0], sleep=lambda n: seconds.__setitem__(0, seconds[0] + n)
        ),
    )
    assert pipe.connect(tmp_path) == "existing" and not starts
    with pytest.raises(Refusal, match="startup_timeout"):
        pipe.connect(tmp_path)
    assert starts == [1] and 6 <= seconds[0] < 6.05


@pytest.mark.parametrize("where", ["allocated", "opened", "pre_ready"])
def test_rollback_01_12(tmp_path, where):
    """打开的不同阶段失败时恰好补偿一次，别名可以重新申请。"""
    closed = []

    class Driver(Simulated):
        def open(self, device, settings):
            if where == "allocated":
                raise OSError()
            super().open(device, settings)
            if where == "opened":
                raise OSError()

        def ready(self):
            return False

        def close(self):
            closed.append(getattr(self, "opened", False))

    s = Service(Store(tmp_path), driver=Driver)
    assert asyncio.run(s.call("A", "bind", {"device": "SIM-A", "alias": "demo"}))["ok"]
    res = asyncio.run(s.call("A", "acquire", {"device": "SIM-A"}))
    assert not res["ok"] and not s.tasks and not s.owners
    assert closed == [where != "allocated"]
    s.factory = Simulated
    assert start(s, "B", "demo")


def test_disconnect_02_08(tmp_path):
    """旧轮末尾、旧回调和新轮开头不能拼成成功行。"""

    async def run():
        s = Service(Store(tmp_path))

        async def acquire():
            return (await s.call("A", "acquire", {"device": "SIM-A"}))["task"]

        key = await acquire()
        task = s.tasks[key]
        await s.call("A", "capture", {"task": key, "duration_ms": 30000})
        s.receive(task, b"O")
        result = asyncio.create_task(
            s.call("A", "wait", {"task": key, "start": 0, "match": {"kind": "line", "value": "OK"}})
        )
        await asyncio.sleep(0.005)
        s.disconnect(task)
        assert (await result)["code"] == "disconnected"
        assert s.completed[-1]["issue"] == "interrupted"
        new = await acquire()
        assert s.tasks[new].epoch != task.epoch
        s.receive(task, b"O")
        s.receive(s.tasks[new], b"K\r\n")
        assert (await s.call("A", "read", {"task": new, "epoch": task.epoch}))["code"] == "stale_epoch"
        assert (await s.call("A", "read", {"task": new}))["text"] == "K\r\n"

    asyncio.run(run())
    shell = ShellSession()
    shell.active = True
    shell.pair.append(1)
    shell.accept(b"O")
    assert not shell.accept(b"K\r\n", confirmed_reset=True)
    assert shell.sequence == 1 and not shell.active and not shell.pair
    shell.accept(b"login:")
    assert shell.sequence == 1 and not shell.active


def test_restart_01_09(tmp_path):
    """保留上一轮未封存索引，不允许把旧命令重放到替换后的后台。"""
    s = Service(Store(tmp_path))
    k = start(s)
    task = s.tasks[k]
    invoke(s, k, "capture", duration_ms=2000)
    invoke(s, k, "send", data="PING")
    invoke(s, k, "_exit")
    assert not invoke(s, k, "send", data="PING")["ok"]
    s.receive(task, b"continued")
    assert task.driver.writes == 1
    other = Service(Store(tmp_path))
    assert other.instance != s.instance
    assert all("interrupted" in v["reasons"] for v in other.store.files.values())
    assert not invoke(other, k, "resume", epoch=task.epoch, device="SIM-A")["ok"]
    n = start(other, "B")
    assert other.tasks[n].driver.writes == 0 and other.tasks[n].epoch != task.epoch


def test_auth_03_03():
    """顺序错误、目标不可信、重启及拒绝登录均停止取用，不能连试。"""
    fetches = []

    def fetch(alias, phase):
        fetches.append((alias, phase))
        return b"synthetic"

    for valid, phase in [(False, "account"), (True, "password")]:
        w = SensitiveWindow(1, "demo")
        with pytest.raises(Refusal):
            w.submit(1, phase, valid, fetch, len)
        assert not fetches
    for problem in ["echo", "reset", "rejected"]:
        fetches.clear()
        w = SensitiveWindow(1, "demo")
        w.submit(1, "account", True, fetch, len)
        if problem == "rejected":
            w.submit(1, "password", True, fetch, len)
            with pytest.raises(Refusal):
                w.finish(False)
        else:
            with pytest.raises(Refusal):
                w.submit(2 if problem == "reset" else 1, "password", False, fetch, len)
        for phase in ("password", "account"):
            with pytest.raises(Refusal):
                w.submit(1, phase, True, fetch, len)
        assert len(fetches) == (2 if problem == "rejected" else 1)
        assert w.receive(b"late") is None


def test_expiry_05_05():
    """租约有效不表示登录有效，注销、释放和台架复原分开判定。"""
    shell = ShellSession()
    shell.active = True
    shell.pair.append(1)
    assert not shell.accept(b"ERR SESSION_EXPIRED\r\nlogin:")
    assert not shell.active and not shell.pair

    def fail():
        raise OSError()

    ok = b"OK\r\nlogin:"
    for data, valid, released, restore in [
        (b"login:", True, True, True),
        (b"OK\r\n", True, True, True),
        (None, True, True, True),
        (ok, True, False, True),
        (ok, False, True, True),
        (ok, True, True, False),
    ]:
        shell.active = True
        sent = []

        def send(sent=sent, data=data):
            sent.append(1)
            return data if data else fail()

        state = shell.finish(
            valid, send, lambda released=released: True if released else fail(), restore, "first"
        )
        assert state["first"] == "first" and state["attention"] and len(sent) == int(valid)
        assert state["released"] == released and state["restored"] == restore
        assert state["logout"] == (valid and data == ok)


def test_matrix_06_03_08():
    """按集合差集和重复项检查工具替换，历史格式不兼容仅阻断相关功能。"""
    names = ["serial_" + n for n in NAMES]
    for version in (1, 2):
        assert negotiate(info("x") | {"protocol": version}, ["capture"], protocol=version) == "ok"
    for args in (names, names[::-1]):
        assert not any(discovery_diff(names, args).values())
    assert discovery_diff(names, names[:-1] + names[:1]) == {
        "missing": [names[-1]],
        "duplicate": [names[0]],
        "unexpected": [],
    }
    assert discovery_diff(names, names + ["rs485"])["unexpected"] == ["rs485"]
    peer = info("x") | {"evidence": 0, "extra": True}
    assert negotiate(peer, ["capture"]) == "ok"
    assert negotiate(peer, ["range_v2"]) == "missing_capability"
    assert negotiate(peer, [], evidence=1) == "use_compatible_reader" and peer["evidence"] == 0
    assert negotiate(peer | {"capabilities": None}, []) == "invalid_capabilities"
    assert negotiate(peer | {"api": 0}, []) == "incompatible_api"
    assert negotiate(peer, [], protocol=2) == "incompatible_transport"


def test_synthetic_03_01_02(tmp_path):
    """仅在模拟回调内生成一次性标记，逐切点回显不能流入观察、导出与采集。"""
    from secrets import token_hex

    s = Service(Store(tmp_path))
    k = start(s)
    task = s.tasks[k]
    invoke(s, k, "observe", "B")
    invoke(s, k, "capture", duration_ms=60000)
    secret = token_hex(18).encode()
    for cut in range(len(secret) + 3):
        window = SensitiveWindow("sim", "demo")

        def echo(raw, cut=cut, window=window):
            pieces = (
                [raw[:cut], raw[cut:]] if cut <= len(raw) else [raw[i : i + 1] for i in range(len(raw))]
            )
            for piece in pieces if cut <= len(raw) + 1 else []:
                public = window.receive(piece)
                if public:
                    s.receive(task, public)
            return len(raw)

        def fetch(alias, phase):
            assert alias == "demo"
            return secret

        for phase in ("account", "password"):
            window.submit("sim", phase, True, fetch, echo)
        window.finish(True)
        s.receive(task, window.receive(b"."))
    for actor in ("A", "B"):
        assert invoke(s, k, "read", actor)["text"] == "." * (len(secret) + 3)
    export = invoke(s, k, "export", epoch=task.epoch, start=0, end=task.rx.tail)
    assert export["complete"]
    invoke(s, k, "cancel", capture=True)
    for file in tmp_path.rglob("*"):
        if file.is_file():
            data = file.read_bytes()
            assert secret not in data and secret.hex().encode() not in data
    assert secret not in repr(s.audit).encode()
