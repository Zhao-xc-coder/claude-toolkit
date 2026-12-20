"""流程模拟与离线追溯。夹具属于开发测试，不能充当项目现场的适配模块。"""

import asyncio
import json
import shutil
from hashlib import sha256

import pytest
from lcm_fixture import ShellSession, diag_pair, identify, startup_gate, switches
from test_windows import ClockPort

from serial_mcp.review import ManualStep, Reference, resolve_range, result
from serial_mcp.runtime import Refusal


def test_build_05_02_03():
    """候选时刻只作为固定反例，未修改项目判据。"""
    good = [(3, "LCM BOOT"), (4, "login:"), (8, "LCM BOOT"), (9, "login:")]
    assert startup_gate(good) == "通过"
    for k in ["download", "verify", "reset", "clock", "continuous", "ready"]:
        assert startup_gate(good, **{k: 2 if k == "ready" else False}) == "受阻"
    for label in ["logout", "cooldown", "ERR SESSION_EXPIRED", "login:"]:
        assert startup_gate(good[:2] + [(8, label), (9, "login:")]) == "受阻"
    assert startup_gate(good + [(10, "LCM BOOT")]) == "受阻"
    for at in [21, 22, 23]:
        history = good[:-1] + [(at, "login:")]
        assert startup_gate(history) == ("通过" if at == 21 else "超时")
        assert history[-1][0] == at
    base = {"commit": "C", "worktree": "patch-1", "preset": "debug"}
    images = [b"A", b"B"]
    manifests = [
        base | {"build": tag, "hash": sha256(i).hexdigest()} for tag, i in zip(("B41", "B42"), images)
    ]
    login = "OK\r\nlcm> "
    commands = ["help", "version", "diag", "logout"]
    version = "board=AFP-LCM-V10 fw=B42 hw=V1.0\r\nOK\r\nlcm> "

    def check(m=manifests[1], image=images[1], ack=login, cmd=commands, data=version):
        return identify(m, image, ack, cmd, data)

    assert check() == "通过" and check(manifests[0]) == "受阻"
    for ack in ["lcm> ", "lcm> OK\r\n"]:
        assert check(ack=ack) == "受阻"
    for cmd in [commands[:-1], commands + ["reset"]]:
        assert check(cmd=cmd) == "受阻"
    for invalid in [None, base, manifests[1] | {"preset": None}]:
        assert check(invalid) == "受阻"
    for field in ("B42", "AFP-LCM-V10", "V1.0"):
        assert check(data=version.replace(field, "wrong")) == "失败"
    for value in ("fw=development", "", "fw=B42 fw=B41"):
        assert check(data=version.replace("fw=B42", value)) == "受阻"
    assert check(data="# fw=B42\r\n" + version.replace("B42", "B41")) == "失败"


def test_session_01_08_02_08_05_02_05(tmp_path):
    """VCP 保持在线，应用重启和登录到期都要丢弃旧匹配。"""

    async def run():
        h = ClockPort(tmp_path)
        t = await h.open()
        shell = ShellSession()
        shell.active = True
        shell.pair = [1]

        def feed(d, **kw):
            h.feed(h.now + 1, d)
            return shell.accept(d, **kw)

        assert not feed(b"O")
        assert not feed(b"K\r\n", confirmed_reset=True)
        assert shell.sequence == 1 and not shell.active and not shell.pair
        assert (await h.call("read"))["text"] == "OK\r\n"
        assert not feed(b"login:") and shell.sequence == 1 and not t.driver.writes
        for attempt in range(2):
            origin = await h.call("mark")
            assert startup_gate([(8, "LCM BOOT"), (9, "login:")]) == "通过"
            feed(b"LCM BOOT\r\nlogin:", confirmed_reset=True)
            assert origin["epoch"] == t.epoch
            shell.active = True
            shell.pair = [{"boot": shell.sequence}]
            await h.call("mark", pause_ms=10000)
            for chunk in [b"ERR SESSION_", b"EXPIRED\r\n"] if attempt == 0 else [b"log", b"in:"]:
                feed(chunk)
            assert not shell.active and not shell.pair and t.lease.state == "active"
            assert (await h.call("resume", device="SIM-A", epoch=t.epoch, feedback=True))["ok"]
            assert not t.driver.writes
        first = {
            "boot": shell.sequence,
            "epoch": t.epoch,
            "login": 3,
            "op": "a",
            "start": 10,
            "end": 35,
            "data": "heartbeat=100\r\nOK\r\nlcm> ",
            "valid": True,
            "times": (1, 11),
        }
        second = first | {
            "op": "b",
            "start": 35,
            "end": 60,
            "data": "heartbeat=110\r\nOK\r\nlcm> ",
            "times": (1001, 1011),
        }
        assert diag_pair(first | {"login": 2}, second) is None
        shell.active = True
        assert diag_pair(first, second) == (10, True)
        assert not shell.finish(True, lambda: b"OK\r\nlogin:", lambda: True, True)["attention"]
        assert (await h.call("release"))["ok"]

    asyncio.run(run())


def test_lookup_04_01_02(tmp_path):
    """移动本地证据包，同号不同版本及两个操作依据都不得互串。"""
    folder = tmp_path / "origin"
    folder.mkdir()
    row = {
        "project": "LCM",
        "stage": "dev",
        "run": "R",
        "case": "05-04",
        "revision": "v0.2",
        "build": "B42",
        "epoch": "boot2",
        "direction": "rx",
    }
    files = []
    for i, payload in enumerate((b"LCM BOOT", b"heartbeat=100", b"heartbeat=110")):
        for direction, raw in (("rx", payload), ("tx", b"diag")):
            ref = row | {"direction": direction, "row": str(i)}
            if i == 0 and direction == "tx":
                continue
            files.append([ref, 0, raw.hex()])
            files.append([ref | {"revision": "v0.1", "build": "B41"}, 0, "00"])
    meta = {
        "ref": row,
        "commit": "c1",
        "diff": "h1",
        "zone": "+08:00",
        "config": "115200-8N1",
        "device": "SIM",
        "external": "store/E9",
        "retrieve": "archive E9",
    }
    for path, obj in [
        ("index", {"module": "05/manifest"}),
        ("05/manifest", meta | {"events": "events"}),
        ("05/events", files),
    ]:
        dest = folder / path
        dest.parent.mkdir(exist_ok=True)
        dest.write_text(json.dumps(obj), encoding="utf8")
    archive = folder / "05/store/E9"
    archive.parent.mkdir()
    archive.write_bytes(b"ext")
    new = tmp_path / "offline"
    shutil.copytree(folder, new)

    def load(path):
        return json.loads(path.read_bytes())

    module = new / load(new / "index")["module"]
    info = load(module)
    assert info == meta | {"events": "events"}
    events = [
        (Reference(**r), n, bytes.fromhex(data)) for r, n, data in load(module.parent / info["events"])
    ]
    external = module.parent / info["external"]
    assert external.is_file()
    external.unlink()
    assert not external.exists() and info["retrieve"] == "archive E9"
    for i, data in enumerate((b"LCM BOOT", b"heartbeat=100", b"heartbeat=110")):
        assert resolve_range(events, Reference(**row, row=str(i)), 0, len(data)) == data
        if i:
            assert (
                resolve_range(events, Reference(**(row | {"direction": "tx"}), row=str(i)), 0, 4)
                == b"diag"
            )


def test_review_04_01_04(tmp_path):
    """仅已评审版本生成开发行。能力不足时保留不依赖硬件的范围，独立验证区只读。"""
    dest = tmp_path / "dev.jsonl"

    def append(run, revision, observations, available):
        if revision != "v0.2":
            raise Refusal("unreviewed")
        rows = []
        for req, want, actual in zip(
            ("host", "serial", "human", "meter"), (1, 5, True, 9), observations, strict=True
        ):
            status = result(
                started=req in available,
                complete=actual is not None,
                deviation=req in available and actual is not None and want != actual,
            )
            rows.append(
                {
                    "run": run,
                    "stage": "dev",
                    "subject": req,
                    "expected": want,
                    "actual": actual,
                    "revision": revision,
                    "state": status,
                    "restored": True,
                }
            )
        with dest.open("a", encoding="utf8") as f:
            f.write(json.dumps(rows) + "\n")

    with pytest.raises(Refusal):
        append("D", "draft", (), set())
    assert not dest.exists()
    available = {"host", "serial", "human"}
    append("1", "v0.2", (1, 4, None, None), available)
    first = dest.read_bytes()
    append("2", "v0.2", (1, 5, True, None), available)
    rows = [json.loads(r) for r in dest.read_bytes().splitlines()]
    assert dest.read_bytes().startswith(first)
    assert [[r["state"] for r in run] for run in rows] == [
        ["通过", "失败", "受阻", "未执行"],
        ["通过", "通过", "通过", "未执行"],
    ]
    assert all(r["stage"] == "dev" for run in rows for r in run)


def test_review_05_07_09():
    """仅为人机测试的合成输入。需要另记操作人反馈及确认。"""
    done = []
    for target, bits in [(0, "0000"), (15, "1111"), (5, "1010")]:
        step = ManualStep(target, 10, 100)
        if target == 5:
            for at, epoch, actual, out in [
                (50, 5, None, "受阻"),
                (50, 5, 4, "失败"),
                (50, 15, 5, "受阻"),
                (100, 5, 5, "受阻"),
            ]:
                pending = ManualStep(5, 10, 100)
                assert pending.assess(at, epoch, 11, actual, 5) == out
                with pytest.raises(Refusal):
                    pending.assess(101, epoch, 12, 5, 5)
                assert done == [0, 15]
        assert step.assess(80, target, 12, switches(bits), target) == "通过"
        done.append(target)
    assert done == [0, 15, 5]
    for reason in ["expired", "disconnected", "contended", "unknown"]:
        trace = ["both-off", "led1", "pause", reason]
        assert ManualStep(1, 1, 50).assess(51, 1, 2, (1, 0), (1, 0)) == "受阻"
        trace.extend(["recheck", "reauth"])
        for lights in [(1, 0), (0, 0)]:
            state = ManualStep(2, 4, 100).assess(65, 2, 5, lights, (0, 0))
            if state == "通过":
                trace.extend(["restored", "logout", "release"])
            else:
                trace.append("attention")
        assert trace.count("led1") == 1 and trace[-4:] == ["attention", "restored", "logout", "release"]
