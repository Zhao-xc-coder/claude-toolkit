"""开发自测补充轮次。两个独立 MCP stdio 进程与一个 Python 入口共用模拟后台。"""

import asyncio
import base64
import os
import sys

import pytest
from hostsim import Client
from mcp import ClientSession, StdioServerParameters, stdio_client


@pytest.fixture(autouse=True)
def host_environment(monkeypatch):
    """@brief 无论哪个客户端先启动，都只使用隔离的测试管道和短暂空闲期。"""
    monkeypatch.setenv(
        "PYTHONPATH", os.pathsep.join([os.path.dirname(__file__), os.environ.get("PYTHONPATH", "")])
    )
    monkeypatch.setenv("SERIAL_MCP_IDLE_MS", "1100")


pytestmark = pytest.mark.skipif(os.getenv("RUN_WINDOWS_IPC") != "1", reason="需要用户级管道")


def test_two_frontends_01_01_04_05_06_02(tmp_path):
    """共同启动、互斥、观测、无写等待取消、跨入口保留监听，均按各入口独立状态取证。"""
    env = {
        "SERIAL_MCP_HOME": str(tmp_path),
        "SERIAL_MCP_IDLE_MS": "1100",
        "PYTHONPATH": os.pathsep.join([os.path.dirname(__file__), os.environ.get("PYTHONPATH", "")]),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUTF8": "1",
    }
    params = StdioServerParameters(command=sys.executable, args=["-m", "hostsim"], env=env)

    async def call(session, tool, **kw):
        reply = await asyncio.wait_for(session.call_tool("serial_" + tool, kw), 8)
        result = reply.structured_content
        assert reply.is_error == (not result["ok"])
        return result

    async def run():
        async with (
            stdio_client(params) as p1,
            stdio_client(params) as p2,
            ClientSession(*p1) as a,
            ClientSession(*p2) as b,
        ):
            await asyncio.gather(a.initialize(), b.initialize())
            with Client(tmp_path) as runner:
                one, two, three = await asyncio.gather(
                    call(a, "info"), call(b, "info"), asyncio.to_thread(runner.call, "info")
                )
                assert one["instance"] == two["instance"] == three["instance"]
                assert one["backend"] == "simulation" and not one["physical"]
                pair = await asyncio.gather(*[call(s, "acquire", device="SIM-A") for s in (a, b)])
                assert sorted(item["code"] for item in pair) == ["busy", "ok"]
                winner = 0 if pair[0]["ok"] else 1
                ctrl, observer = (a, b) if winner == 0 else (b, a)
                task = pair[winner]["task"]
                assert (await call(observer, "observe", task=task))["cursor"] == 0
                assert runner.call("observe", task=task)["cursor"] == 0
                for tool, kw in [
                    ("send", {"data": "PING"}),
                    ("release", {}),
                    ("cancel", {"operation": "first"}),
                ]:
                    assert (await call(observer, tool, task=task, **kw))["code"] == "control_denied"
                mark = await call(ctrl, "mark", task=task)
                send = await call(ctrl, "send", task=task, data="PING")
                assert send["written"] == 4 and send["effect"] == "local_write_only"
                target = {"kind": "line", "value": "PONG"}
                read = await call(
                    ctrl, "wait", task=task, match=target, start=mark["start"], epoch=mark["epoch"]
                )
                assert read["ok"] and read["written"] == 0 and read["hex"] == "504f4e470d0a"
                assert (await call(observer, "read", task=task, limit=2))["text"] == "PO"
                assert runner.call("read", task=task)["text"] == "PONG\r\n"
                assert (await call(observer, "read", task=task))["text"] == "NG\r\n"
                listen = await call(ctrl, "capture", task=task, duration_ms=30000)
                assert listen["ready"]
                timed = await call(ctrl, "wait", task=task, match=target, total_ms=50, first_ms=1000)
                assert timed["code"] == "total_timeout" and timed["written"] == 0
                pending = asyncio.create_task(
                    call(
                        ctrl,
                        "wait",
                        task=task,
                        match=target,
                        operation="first",
                        first_ms=3500,
                        total_ms=4000,
                    )
                )
                for _ in range(30):
                    await asyncio.sleep(0.03)
                    action = await call(ctrl, "cancel", task=task, operation="first")
                    if action["ok"]:
                        break
                    assert action["code"] == "unknown_operation"
                assert action["ok"] and (await pending)["code"] == "cancelled"
                assert runner.call("status", task=task)["capture_until"] == listen["until"]
                ping = await call(ctrl, "exchange", task=task, data="PING", match=target)
                assert ping["ok"] and ping["start"] == 6 and ping["end"] == 12
                assert runner.call("read", task=task)["text"] == "PONG\r\n"
                assert (await call(ctrl, "cancel", task=task, capture=True))["last_saved"] is not None
                assert not (await call(ctrl, "release", task=task))["retained"]
                assert not runner.call("tasks")["tasks"]

    asyncio.run(run())


def test_binary_clients_02_02(tmp_path):
    """两种表示和 Python bytes 在同一设备轮流独占，非法输入不增加接收量。"""
    env = {
        "SERIAL_MCP_HOME": str(tmp_path),
        "SERIAL_MCP_IDLE_MS": "1100",
        "PYTHONPATH": os.pathsep.join([os.path.dirname(__file__), os.environ.get("PYTHONPATH", "")]),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUTF8": "1",
    }
    params = StdioServerParameters(command=sys.executable, args=["-m", "hostsim"], env=env)

    async def run():
        raw = bytes.fromhex("0055aa00ff7e00")
        rule = {"kind": "length", "value": 7}
        async with stdio_client(params) as pipes, ClientSession(*pipes) as front:
            await front.initialize()

            async def call(name, **kw):
                reply = await front.call_tool("serial_" + name, kw)
                return reply.structured_content

            t = (await call("acquire", device="SIM-A"))["task"]
            for mode, value in [("hex", raw.hex()), ("base64", base64.b64encode(raw).decode("ascii"))]:
                received = await call("exchange", task=t, format=mode, data=value, match=rule)
                assert received["written"] == 7 and bytes.fromhex(received["hex"]) == raw
            for mode, value in [("hex", "abc"), ("base64", "%")]:
                assert not (await call("send", task=t, format=mode, data=value))["ok"]
            assert not (
                await call(
                    "exchange",
                    task=t,
                    format="hex",
                    data=raw.hex(),
                    match={"kind": "length", "value": 0},
                )
            )["ok"]
            assert (await call("status", task=t))["tail"] == 14
            assert (await call("release", task=t))["ok"]
            with Client(tmp_path) as runner:
                task = runner.call("acquire", device="SIM-A")["task"]
                for fmt in (
                    {"data": raw},
                    {"format": "hex", "data": raw.hex()},
                    {"format": "base64", "data": base64.b64encode(raw).decode("ascii")},
                ):
                    response = runner.call("exchange", task=task, match=rule, **fmt)
                    assert response["written"] == 7 and bytes.fromhex(response["hex"]) == raw
                assert runner.call("release", task=task)["ok"]

    asyncio.run(run())
