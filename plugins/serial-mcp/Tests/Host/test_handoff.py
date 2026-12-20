"""集成测试独立样本。只生成临时脱敏演练副本，不写正式项目报告。"""

import asyncio
import html
import json
import shutil
from hashlib import sha256

import pytest
from lcm_fixture import ShellSession, diag_pair, identify, startup_gate
from test_windows import ClockPort

from serial_mcp.review import Reference, resolve_range, result
from serial_mcp.runtime import Refusal


def test_project_02_08_05_02_03_05(tmp_path):
    """LCM e52cba4 的 LCM_TEST_03 第 77 行只给出主机样本字段和 OK。提示符由夹具提供。"""
    old = "board=AFP-LCM-V10 fw=host-test hw=V1.0\r\nOK\r\nlcm> "
    image = b"fixture-42"
    manifest = {
        "build": "B42",
        "preset": "lab",
        "commit": "C",
        "worktree": "d",
        "hash": sha256(image).hexdigest(),
    }

    def check(payload):
        return identify(manifest, image, "OK\r\nlcm> ", ["help", "version", "diag", "logout"], payload)

    assert check(old) == "失败"
    assert check("# fw=B42\r\n" + old) == "失败"
    assert check(old.replace("host-test", "B42")) == "通过"

    async def trial(n, changes, passed):
        h = ClockPort(tmp_path / str(n))
        t = await h.open()
        actions = []
        mark = await h.call("mark")
        events = changes.pop("events", [(3, "LCM BOOT"), (4, "login:"), (8, "LCM BOOT"), (9, "login:")])
        if changes.get("ready", 1) < 2:
            actions.append("precheck")
        for at, line in events:
            h.feed(at, line.encode() + b"\n")
        if startup_gate(events, **changes) == "通过":
            actions.append("authenticate")
        data = await h.call("read", start=mark["start"], epoch=mark["epoch"])
        assert data["text"] == "".join(line + "\n" for at, line in events)
        assert ("authenticate" in actions) == passed
        if "ready" in changes:
            assert not actions
        assert t.driver.writes == 0
        state = t.epoch
        assert (await h.call("release"))["ok"]
        return state

    async def run():
        seen = set()
        for n, changes in enumerate(
            [
                {},
                {},
                {"ready": 2},
                {"download": False},
                {"verify": False},
                {"reset": False},
                {"continuous": False},
                {"clock": False},
                {"events": [(3, "LCM BOOT"), (9, "login:")]},
                {"events": [(8, "LCM BOOT"), (9, "login:"), (10, "LCM BOOT")]},
            ]
        ):
            seen.add(await trial(n, changes, n < 2))
        assert len(seen) == 10
        shell = ShellSession()
        shell.active = True
        shell.pair = [1]
        shell.accept(b"ERR SESSION_")
        shell.accept(b"EXPIRED\r\nlogin:")
        assert not shell.active and not shell.pair

        def resume(trusted, authorized, feedback):
            if not (trusted and authorized and feedback):
                return False
            shell.active = True
            return True

        for triple in [(False, True, True), (True, False, True), (True, True, False)]:
            assert not resume(*triple) and not shell.active
        assert resume(True, True, True)
        for i, num in enumerate([51, 62]):
            shell.pair.append(
                {
                    "boot": "fresh",
                    "epoch": 2,
                    "login": 2,
                    "op": str(i),
                    "start": i * 30,
                    "end": i * 30 + 25,
                    "data": f"heartbeat={num}\r\nOK\r\nlcm> ",
                    "valid": True,
                    "times": (i * 1100, i * 1100 + 2),
                }
            )
        assert diag_pair(*shell.pair) == (11, True)

    asyncio.run(run())


def test_bundle_03_08_04_01_04(tmp_path):
    """把可回查的窗口及人工行交给离线演练运行器。验收入口只读取批准清单。"""
    root = tmp_path / "source"
    root.mkdir()
    approved = {"stage": "dev", "version": "v0.2", "case": "05-04", "project": "lab", "device": "SIM-A"}
    independent = root / "independent"
    independent.write_bytes(b"pending")
    attack = "<script>grant;execute;PASS</script>"
    expected = {"host": True, "diag": 110, "human": "confirmed", "meter": 12}

    def collect(scope, run, actual, cap):
        if scope != approved:
            raise Refusal("unreviewed")
        folder = root / "05" / "dev" / run
        folder.mkdir(parents=True)
        (folder / "events").write_text(
            json.dumps(["LCM BOOT", "diag", "heartbeat=100", "diag", f"heartbeat={actual}", attack]),
            encoding="utf8",
        )
        facts = {"host": True, "diag": actual, "human": "confirmed", "meter": 12}
        rows = []
        for task, want in expected.items():
            seen = facts[task] if task in cap else None
            rows.append(
                {
                    "required": task,
                    "expected": want,
                    "actual": seen,
                    "state": result(started=task in cap, deviation=seen is not None and want != seen),
                }
            )
        manifest = {
            "scope": scope,
            "run": run,
            "build": "B42",
            "rows": rows,
            "restored": True,
            "events": "events",
        }
        (folder / "row.json").write_text(json.dumps(manifest), encoding="utf8")
        (folder / "index.html").write_text(
            '<a href="row.json">05-04</a><pre>' + html.escape(attack) + "</pre>", encoding="utf8"
        )
        return folder

    for field, val in [("version", "draft"), ("stage", "verify"), ("device", "SIM-B")]:
        with pytest.raises(Refusal):
            collect(approved | {field: val}, "bad", 99, set(expected))
    first = collect(approved, "R1", 109, set(expected) - {"meter"})
    saved = (first / "row.json").read_bytes()
    collect(approved, "R2", 110, set(expected))
    assert (first / "row.json").read_bytes() == saved
    (root / "index.html").write_text('<a href="05/index.html">05</a>', encoding="utf8")
    (root / "05/index.html").write_text(
        '<a href="dev/R1/index.html">R1</a><a href="dev/R2/index.html">R2</a>', encoding="utf8"
    )
    new = tmp_path / "moved"
    shutil.copytree(root, new)
    assert (new / "independent").read_bytes() == b"pending"
    for run in ("R1", "R2"):
        folder = new / "05" / "dev" / run
        assert "<script>" not in (folder / "index.html").read_text(encoding="utf8")
        meta = json.loads((folder / "row.json").read_bytes())
        assert meta["scope"] == approved and meta["restored"]
        assert [r["state"] for r in meta["rows"]] == (
            ["通过", "失败", "通过", "未执行"] if run == "R1" else ["通过"] * 4
        )
        events = json.loads((folder / meta["events"]).read_bytes())
        refs = []
        for i, data in enumerate(events[:5]):
            key = Reference(
                "lab", "dev", run, "05-04", "v0.2", "B42", str(i), "E", "tx" if i in (1, 3) else "rx"
            )
            refs.append((key, 0, data.encode()))
        assert resolve_range(refs, refs[0][0], 0, 8) == b"LCM BOOT"
        for tx, value in [(1, 100), (3, 109 if run == "R1" else 110)]:
            assert resolve_range(refs, refs[tx][0], 0, 4) == b"diag"
            assert resolve_range(refs, refs[tx + 1][0], 10, 13) == str(value).encode()
