"""针对覆盖缺口的补充边界检查，与原用例合并统计。"""

import asyncio

import pytest
from test_service import invoke, start

from serial_mcp.runtime import Refusal
from serial_mcp.service import Service, Simulated
from serial_mcp.storage import Store
from serial_mcp.stream import check_rule, match


def test_scope_02_07(monkeypatch):
    """无关日志中出现目标同名字段，不能开始或推进目标。"""
    rule = {"kind": "line", "prefix": "HEART=", "ignore": "LOG", "value": "HEART=42"}
    check_rule(rule)
    for row in [b"HE", b"LOG HEART=42\r\n", b"XHEART=42\r\n"]:
        assert match(row, rule).progress == 0
    prefix = b"LOG HEART=42\r\n"
    assert match(prefix + b"HEART=4", rule).progress == len(prefix) + 7
    assert match(prefix + b"HEART=42\r\n", rule).start == len(prefix)
    with pytest.raises(Refusal):
        check_rule({"kind": "hex", "value": "ff", "ignore": "x"})

    def too_long(*args, **kw):
        raise TimeoutError()

    monkeypatch.setattr("serial_mcp.stream.regex.search", too_long)
    with pytest.raises(Refusal, match="search_limit"):
        match(b"HEART=42\r\n", rule)


def test_queries_06_08(tmp_path):
    """从统一入口检查工具参数、缺失字段和持久绑定。"""
    s = Service(Store(tmp_path))

    def api(tool, **kw):
        return asyncio.run(s.call("u", tool, kw))

    assert api("info", require=["physical"])["missing"] == ["physical"]
    assert api("list", vid=1, pid=2)["devices"][0]["serial"] == "A"
    assert api("list", vid="1")["code"] == "arguments"
    assert api("list", pid=65536)["code"] == "arguments"
    assert api("list", pid=3)["devices"] == []
    assert api("bind", alias="local", device="SIM-A")["ok"]
    assert api("tasks")["tasks"] == []
    assert api("storage_status")["total_bytes"] == 0
    assert api("storage_cleanup")["count"] == 0
    assert not api("acquire", device="local", flow=1)["ok"]
    assert not api("acquire", device="local", baud=-1)["ok"]
    assert not api("send", task="missing", data="X", role="maint")["ok"]
    assert api("acquire", device="local", flow=False)["ok"]
    assert start(Service(Store(tmp_path)), device="local")


def test_interrupted_04_09(tmp_path, monkeypatch):
    """时间轮转、采集自动到期与封存失败。"""
    tick = [0]
    store = Store(tmp_path, clock=lambda: tick[0], period=1, reserve=0)
    s = Service(store, clock=lambda: tick[0])
    t = start(s)
    task = s.tasks[t]
    invoke(s, t, "capture", duration_ms=3)
    tick[0] = 1
    s.sweep()
    assert task.capture.path is None
    tick[0] = 3
    s.sweep()
    assert not task.capture and s.completed[-1]["last_saved"] == 2
    assert s._close_capture(task) == {}
    invoke(s, t, "capture", duration_ms=3)

    def fail():
        raise OSError()

    monkeypatch.setattr(task.capture, "seal", fail)
    tick[0] = 4
    s.sweep()
    assert task.capture.error == "seal_failed"
    assert invoke(s, t, "cancel", capture=True)["issue"] == "seal_failed"
    invoke(s, t, "release")
    tail = task.rx.tail
    s.receive(task, b"old")
    assert task.rx.tail == tail


def test_pause_01_08(tmp_path):
    """暂停期只观察，保留原始非法解码字节。"""
    s = Service(Store(tmp_path))
    t = start(s)
    task = s.tasks[t]
    task.lease.pause(task.lease.grant, s.clock(), 500)
    assert invoke(s, t, "send", data="PING")["code"] == "paused"
    s.receive(task, b"\xff")
    raw = invoke(s, t, "read")
    assert raw["text"] is None and raw["hex"] == "ff"
    assert task.driver.writes == 0


@pytest.mark.parametrize(
    "problem,code",
    [
        ("late", "first_timeout"),
        ("lease", "control_lost"),
        ("invalid", "invalid_response"),
        ("budget", "write_timeout"),
        ("large", "search_limit"),
        ("overflow", "event_overflow"),
    ],
)
def test_fault_02_11(tmp_path, problem, code):
    """可控替身在写入和回包之间制造边界事件。"""
    tick = [0]

    class Driver(Simulated):
        def write(self, data, receive):
            self.writes += 1
            if problem == "lease":
                task.lease.end("revoked")
            elif problem == "invalid":
                receive(b"\xff")
            elif problem == "large":
                receive(b"A" * 65537)
            elif problem == "overflow":
                for _ in range(4097):
                    receive(b"X")
            elif problem == "late":

                def emit():
                    tick[0] = 10
                    receive(b"OK")

                asyncio.get_running_loop().call_soon(emit)
            return len(data)

    s = Service(Store(tmp_path), lambda: tick[0], Driver)
    t = start(s)
    task = s.tasks[t]
    if problem == "budget":

        def record(*args, **kw):
            tick[0] = 5

        s._event = record
    got = invoke(
        s,
        t,
        "exchange",
        data="PING",
        match={"kind": "contains", "value": "OK"},
        first_ms=10,
        write_ms=5,
    )
    assert got["code"] == code
    assert task.driver.writes == (0 if problem == "budget" else 1)


def test_boundary_02_10(tmp_path):
    """只进日志不延长时限，授权解除可中断单次等待。"""

    async def run():
        s = Service(Store(tmp_path))
        task = (await s.call("A", "acquire", {"device": "SIM-A"}))["task"]
        future = asyncio.create_task(
            s.call("A", "wait", {"task": task, "match": {"kind": "line", "value": "OK"}})
        )
        await asyncio.sleep(0.01)
        await s.call("A", "release", {"task": task})
        assert (await future)["code"] == "control_lost"

    asyncio.run(run())
