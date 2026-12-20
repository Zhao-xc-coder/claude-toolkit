"""仅在 Windows 用户级进程中验证管道和 SDK，不读取真实设备。"""

import asyncio
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from hostsim import Client
from test_contract import NAMES


@pytest.fixture(autouse=True)
def host_environment(monkeypatch):
    """@brief 无论哪个客户端先启动，都只使用隔离的测试管道和短暂空闲期。"""
    monkeypatch.setenv(
        "PYTHONPATH", os.pathsep.join([os.path.dirname(__file__), os.environ.get("PYTHONPATH", "")])
    )
    monkeypatch.setenv("SERIAL_MCP_IDLE_MS", "1100")


pytestmark = pytest.mark.skipif(os.getenv("RUN_WINDOWS_IPC") != "1", reason="需要用户级管道")


def test_shared_process_01_01(tmp_path, monkeypatch):
    """并发入口只创建一个有效后台，监听存在时不能空闲退出。"""
    monkeypatch.setenv("SERIAL_MCP_IDLE_MS", "1100")
    with (
        Client(tmp_path) as a,
        Client(tmp_path) as b,
        Client(tmp_path) as c,
        ThreadPoolExecutor(3) as pool,
    ):
        instances = list(pool.map(lambda x: x.call("info")["instance"], [a, b, c]))
        assert len(set(instances)) == 1
        task = a.call("acquire", device="SIM-A")["task"]
        assert b.call("acquire", device="SIM-A")["code"] == "busy"
        assert b.call("observe", task=task)["ok"]
        assert b.call("send", task=task, data="PING")["code"] == "control_denied"
        assert a.call("exchange", task=task, data="PING", match={"kind": "line", "value": "PONG"})["ok"]
        assert b.call("read", task=task)["text"] == "PONG\r\n"
        assert a.call("capture", task=task, duration_ms=1800)["ready"]
        assert a.call("release", task=task)["retained"]
    time.sleep(1.25)
    with Client(tmp_path) as client:
        assert client.call("info")["instance"] == instances[0]
        assert client.call("status", task=task)["capture_until"]
    time.sleep(2.1)
    with Client(tmp_path) as fresh:
        assert fresh.call("info")["instance"] != instances[0]


def test_sdk_stdio_06_01(tmp_path, monkeypatch):
    """通过独立 SDK 子进程发现工具并与 Python 入口交叉查询。"""
    from mcp import ClientSession, StdioServerParameters, stdio_client

    monkeypatch.setenv("SERIAL_MCP_IDLE_MS", "1500")

    async def run():
        """从独立清单核对名称和结构化结果。"""
        env = {
            "SERIAL_MCP_HOME": str(tmp_path),
            "SERIAL_MCP_IDLE_MS": "1500",
            "PYTHONPATH": os.pathsep.join(
                [os.path.dirname(__file__), os.environ.get("PYTHONPATH", "")]
            ),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUTF8": "1",
        }
        config = StdioServerParameters(command=sys.executable, args=["-m", "hostsim"], env=env)
        async with stdio_client(config) as streams, ClientSession(*streams) as session:
            await session.initialize()
            tools = (await session.list_tools()).tools
            assert sorted(t.name for t in tools) == sorted("serial_" + n for n in NAMES)

            async def call(name, **kw):
                """取结构化响应并检查失败分支。"""
                r = await session.call_tool("serial_" + name, kw)
                assert not r.is_error, r
                return r.structured_content

            info = await call("info")
            with Client(tmp_path) as python:
                assert python.call("info")["instance"] == info["instance"]
            assert len((await call("list"))["devices"]) == 2
            task = (await call("acquire", device="SIM-B"))["task"]
            assert (
                await call("exchange", task=task, data="PING", match={"kind": "line", "value": "PONG"})
            )["hex"] == "504f4e470d0a"
            assert not (await call("release", task=task))["retained"]

    asyncio.run(run())
