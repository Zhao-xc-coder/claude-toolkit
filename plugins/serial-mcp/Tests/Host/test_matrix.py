"""DEV-20261220-01 边界数据。只使用受控时钟、临时文件和内存后端。"""

import asyncio
from dataclasses import replace
from hashlib import sha256

import pytest
from hostsim import Service
from lcm_fixture import version

from serial_mcp.review import Reference, resolve_range, result
from serial_mcp.runtime import Refusal
from serial_mcp.storage import Store
from serial_mcp.stream import Budget

LIMITS = {"total_ms": 80, "first_ms": 40, "gap_ms": 10}


def test_clock_02_10(tmp_path):
    """@brief 截止点及相邻毫秒、连续进展及延迟回调。事件到达时间和处理时间分别注入。"""
    for phase, length in [("write", 20), ("first", 40), ("gap", 10)]:
        for offset in [-1, 0, 1]:
            clock = Budget(0, LIMITS | {"write_ms": 20})
            clock.enter(phase, 0)
            assert clock.expired(length + offset) == (() if offset < 0 else (phase + "_timeout",))
        clock.enter(phase, 80 - length)
        assert clock.expired(81) == ("total_timeout", phase + "_timeout")
    clock.enter("gap", 69)
    assert clock.expired(81) == ("gap_timeout",)

    async def run():
        ms = [0]
        s = Service(Store(tmp_path), clock=lambda: ms[0])
        key = (await s.call("a", "acquire", {"device": "SIM-A"}))["task"]
        t = s.tasks[key]

        def wait(rule, **kw):
            return s.call("a", "wait", LIMITS | {"task": key, "match": rule} | kw)

        for offset in [79, 80, 81]:
            then = ms[0]
            op = asyncio.create_task(wait({"kind": "length", "value": 16}))
            await asyncio.sleep(0)
            for moment in range(5, 80, 5):
                s.receive(t, b"x", then + moment)
            s.receive(t, b"!", then + offset)
            ms[0] += 81
            reply = await op
            assert reply["code"] == ("ok" if offset == 79 else "total_timeout")
        for prefix in [b"", b"echo\n", b"# trace\n", b"D"]:
            op = asyncio.create_task(
                wait({"kind": "line", "value": "D:OK", "prefix": "D:", "ignore": "#"})
            )
            await asyncio.sleep(0)
            if prefix:
                s.receive(t, prefix, ms[0] + 39)
            s.receive(t, b":OK\n", ms[0] + 40)
            ms[0] += 41
            assert (await op)["code"] == "first_timeout"
        start = t.rx.tail
        s.receive(t, b"ERR ARGS\n")
        err = {"kind": "line", "value": "ERR ARGS"}
        assert (await wait(err, start=start))["ok"]
        later = asyncio.create_task(wait(err))
        await asyncio.sleep(0)
        ms[0] += 40
        t.wake.set()
        assert (await later)["code"] == "first_timeout"
        assert (await wait({"kind": "length", "value": 1}, start=start))["hex"] == "45"
        assert t.driver.writes == 0
        await s.call("a", "release", {"task": key})

    asyncio.run(run())


def test_cross_02_12_04_11():
    """@brief 排除旧字节、别的轮次和错误方向。分段可续，缺原件不能凭相邻值推断。"""
    key = Reference("example", "dev", "run", "case", "rev", "build", "row", "epoch", "RX")
    before = [
        (key, 19, b"old"),
        (replace(key, epoch="old"), 22, b"bad"),
        (replace(key, direction="TX"), 22, b"bad"),
    ]
    records = before + [(key, 22, b"ab"), (key, 24, b"c")]
    assert resolve_range(records, key, 22, 25) == b"abc"
    assert resolve_range(records, key, 22, 24) + resolve_range(records, key, 24, 25) == b"abc"
    with pytest.raises(Refusal):
        resolve_range(before + [(key, 22, b"a"), (key, 24, b"c")], key, 22, 25)


def test_result_04_03():
    """@brief 核时依赖可信时钟。已经发生的可靠偏差与未完成数据行分别保存。"""
    for reliable, deadline, outcome in [(True, 15, "失败"), (False, 15, "受阻"), (True, 25, "通过")]:
        assert result(complete=reliable, deviation=reliable and 20 >= deadline) == outcome
    rows = ["失败", "未执行", "通过"]
    gaps = [i for i, row in enumerate(rows, 1) if row in ("受阻", "未执行")]
    assert result(complete=not gaps, deviation="失败" in rows) == "失败" and gaps == [2]


def test_volume_04_12(tmp_path):
    """@brief 两根、按项目及运行区分、重复引用、单根离线与已知空范围。"""
    store = Store(tmp_path, clock=lambda: 15, retention=0, reserve=0)
    first = store.root
    for project, size, reasons in [("a", 60, ["active"]), ("a", 40, []), ("b", 30, ["pin"])]:
        if project == "b":
            store.switch(tmp_path / "other")
        path = store.root / f"run-{size}"
        path.write_bytes(b"Z" * size)
        store.register(path, project, reasons, project)
        store.register(path, project, reasons, project)
    assert [store.status(project=k)["total_bytes"] for k in ["a", "b", None, "empty"]] == [
        100,
        30,
        130,
        0,
    ]
    assert store.status()["eligible_bytes"] == 40
    assert store.status(run="a", root=str(first), after=15, before=16)["protected_bytes"] == 60
    assert store.status(before=15)["total_bytes"] == 0
    store.root.rename(tmp_path / "away")
    assert store.status()["total_bytes"] is None
    assert store.status()["known_bytes"] == 100
    assert store.status(root=str(first), project="empty")["total_bytes"] == 0


def test_manifest_05_03():
    """@brief 项目侧合成清单把新构建与重下载区分开。仅以该请求的完整响应作比较。"""

    def build(label, image):
        return {
            "id": label,
            "commit": "same",
            "preset": "debug",
            "dirty": True,
            "image": sha256(image).hexdigest(),
        }

    def verify(manifest, image, login, help_set, reply):
        if not manifest or build(manifest["id"], image) != manifest or login != "OK\r\nlcm> ":
            return "受阻"
        if help_set != {"diag", "help", "version", "logout"}:
            return "失败"
        return version(reply, manifest["id"])

    actions = {"diag", "help", "version", "logout"}
    current = build("B42", b"new")
    older = build("B41", b"old")
    response = "board=AFP-LCM-V10 fw=B42 hw=V1.0\r\nOK\r\nlcm> "
    args = [current, b"new", "OK\r\nlcm> ", actions, response]
    assert verify(*args) == "通过"
    assert build("B42", b"new") == current and current["commit"] == older["commit"]
    for index, value, expected in [
        (0, older, "受阻"),
        (0, None, "受阻"),
        (2, "lcm> ", "受阻"),
        (2, "lcm> OK", "受阻"),
        (3, actions - {"diag"}, "失败"),
        (3, actions | {"write"}, "失败"),
        (4, response.replace("B42", "B41"), "失败"),
    ]:
        modified = args.copy()
        modified[index] = value
        assert verify(*modified) == expected
