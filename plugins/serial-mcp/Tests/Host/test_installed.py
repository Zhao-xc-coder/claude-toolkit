"""独立安装包中的正式入口只做发现。端到端收发后端使用测试目录内显式构造的回环工作进程。"""

import asyncio
import os
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters, stdio_client
from test_physical import RAW, A, memory_port, profile

from serial_mcp.pipe import Client, serve
from serial_mcp.service import Service
from serial_mcp.transport import SerialPort

pytestmark = pytest.mark.skipif(os.getenv("RUN_WINDOWS_IPC") != "1", reason="需要独立管道")


class LoopClient(Client):
    """测试专用的后台启动入口。"""

    worker_module = "test_installed"


def loop_service(store):
    """@brief 仅注入硬件发现与句柄工厂，收发栈、授权与 IPC 使用产品实现。"""
    service = Service(store, driver=lambda: SerialPort(memory_port), discover=lambda: [A])
    service.access.confirm(profile(), 900)
    from test_direct import direct

    for name in ("COM915", "COM916"):
        service.access.confirm(direct(name, observe=True, level=1, actions=profile()["actions"]), 900)
    return service


def test_default_06_01(tmp_path, monkeypatch):
    """@brief 核实默认后台声明，不枚举或开口。"""
    monkeypatch.setenv("SERIAL_MCP_IDLE_MS", "1100")
    with Client(tmp_path) as client:
        meta = client.call("info", require=["physical", "pyserial"])
        assert meta["ok"] and meta["physical"] and meta["backend"] == "pyserial"
        assert not client.call("info", require=["simulated"])["ok"]
        assert client.call("tasks")["tasks"] == []


def test_wheel_roundtrip_02_06_06_01(tmp_path, monkeypatch):
    """@brief 测试后台先就绪，SDK 经真实前端连接该进程。身份不符立即停止。"""
    monkeypatch.setenv("SERIAL_MCP_IDLE_MS", "8000")
    monkeypatch.setenv(
        "PYTHONPATH", os.pathsep.join([str(Path(__file__).parent), os.environ.get("PYTHONPATH", "")])
    )

    async def run():
        env = {
            "SERIAL_MCP_HOME": str(tmp_path),
            "PYTHONPATH": os.environ["PYTHONPATH"],
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUTF8": "1",
            "SERIAL_MCP_IDLE_MS": "1100",
        }
        params = StdioServerParameters(command=sys.executable, args=["-m", "serial_mcp"], env=env)
        with LoopClient(tmp_path) as runner:
            instance = runner.call("info")["instance"]
            async with stdio_client(params) as streams, ClientSession(*streams) as session:
                await session.initialize()
                assert len((await session.list_tools()).tools) == 19

                async def call(name, **kw):
                    r = await session.call_tool("serial_" + name, kw)
                    assert not r.is_error, r.structured_content["code"]
                    return r.structured_content

                assert (await call("info"))["instance"] == instance
                # 所有真实前端调用仅凭控制任务号定位预先注入的内存后端。
                assert runner.call("bind", alias="bench", device=A.name)["ok"]
                key = runner.call("acquire", device="bench")["task"]
                await call("observe", task=key, start=0)
                r = runner.call("exchange", task=key, data=RAW, match={"kind": "length", "value": 7})
                assert r["written"] == 7 and r["hex"] == RAW.hex()
                assert (await call("read", task=key))["hex"] == RAW.hex()
                assert runner.call("release", task=key)["ok"]

    asyncio.run(run())


def test_direct_06_10_01_15(tmp_path, monkeypatch):
    """只向已确认的回环工作进程发起直连，不访问系统串口。"""
    monkeypatch.setenv("SERIAL_MCP_IDLE_MS", "8000")

    async def run():
        env = {
            "SERIAL_MCP_HOME": str(tmp_path),
            "PYTHONPATH": os.environ["PYTHONPATH"],
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUTF8": "1",
        }
        params = StdioServerParameters(command=sys.executable, args=["-m", "serial_mcp"], env=env)
        with LoopClient(tmp_path) as python:
            info = python.call("info", require=["direct_com"])
            assert info["ok"]
            async with stdio_client(params) as streams, ClientSession(*streams) as session:
                await session.initialize()
                assert len((await session.list_tools()).tools) == 19

                async def call(name, **kw):
                    return (await session.call_tool("serial_" + name, kw)).structured_content

                assert (await call("info", require=["direct_com"]))["instance"] == info["instance"]
                assert (await call("info", require=["batch_actions", "passive_com"]))["ok"]
                # COM915 和 COM916 的批准仅存在测试根，未绑定任何别名。
                scope = {"project": "host", "batch": "run1"}
                a = await call("acquire", device="COM915", **scope)
                assert a["ready"] and a["connection_mode"] == "direct"
                assert python.call("acquire", device="com915")["code"] == "busy"
                assert python.call("observe", task=a["task"])["ok"]
                r = await call(
                    "exchange",
                    task=a["task"],
                    data="READ",
                    ending="\r\n",
                    match={"kind": "line", "value": "READ"},
                )
                assert (
                    r["text"] == "READ\r\n" and python.call("read", task=a["task"])["hex"] == r["hex"]
                )
                assert (await call("release", task=a["task"]))["ok"]
                b = python.call("acquire", device="com916", **scope)
                assert b["ready"] and b["connection_mode"] == "direct"
                assert (await call("observe", task=b["task"]))["ok"]
                r = python.call(
                    "exchange", task=b["task"], data=RAW, match={"kind": "length", "value": 7}
                )
                assert r["hex"] == RAW.hex() == (await call("read", task=b["task"]))["hex"]
                assert (
                    python.call("release", task=b["task"])["ok"] and not (await call("tasks"))["tasks"]
                )
                # TC-SM-06-11。单次合成批准，两个正式入口交替，逐轮记录端点原始样本。
                identifiers = set()
                epochs = set()

                async def via_python(name, **kw):
                    return await asyncio.to_thread(python.call, name, **kw)

                for cycle in range(100):
                    invoke = call if cycle % 2 == 0 else via_python
                    item = await invoke("acquire", device="COM915", **scope)
                    assert item["ready"] and item["authorization_mode"] == "batch"
                    identifiers.add(item["task"])
                    epochs.add(item["epoch"])
                    assert (await invoke("mark", task=item["task"]))["start"] == 0
                    if cycle % 4 < 2:
                        request = {
                            "data": "READ",
                            "ending": "\r\n",
                            "match": {"kind": "line", "value": "READ"},
                        }
                        expected = b"READ\r\n"
                    else:
                        request = {
                            "data": RAW.hex(),
                            "format": "hex",
                            "match": {"kind": "length", "value": len(RAW)},
                        }
                        expected = RAW
                    answer = await invoke("exchange", task=item["task"], **request)
                    assert answer["ok"] and answer["hex"] == expected.hex()
                    release = await invoke("release", task=item["task"])
                    assert (
                        release["ok"]
                        and not release["retained"]
                        and release["recovery"] == "no_pending_control"
                    )
                assert len(identifiers) == len(epochs) == 100
                assert not (await call("tasks"))["tasks"]
                assert not python.call("tasks")["tasks"]

    asyncio.run(run())


if __name__ == "__main__":
    asyncio.run(
        serve(
            Path(sys.argv[1]),
            max(1500, int(os.environ.get("SERIAL_MCP_IDLE_MS", "1500"))),
            loop_service,
        )
    )
