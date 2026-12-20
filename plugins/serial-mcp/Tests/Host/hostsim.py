"""仅限开发自测。该入口和所有模拟设备均排除在生产 Wheel 之外。"""

import asyncio
import os
import sys
from pathlib import Path

from serial_mcp import entry, pipe, service
from serial_mcp.runtime import Device, milliseconds

# 这是隔离模拟器仅有的动作。没有将字符串转交给外部程序或真实设备的路径。
VECTOR = bytes.fromhex("00 55 AA 00 FF 7E 00")
FIXTURES = {
    b"PING": b"PONG\r\n",
    b"PING\r\n": b"PONG\r\n",
    b"SILENT": b"",
    b"SPLIT": b"OK\r\nNEXT",
    b"PART": b"HE",
    b"FAIL": b"ERR ARGS\r\n",
    VECTOR: VECTOR,
}


class Simulated:
    """独立的内存端点。可在单测替换驱动以注入短写与迟到事件。"""

    def __init__(self):
        """@brief 测试只记录动作次数，不记录敏感输入。"""
        self.writes = 0

    def open(self, device, settings):
        """@brief 打开内存端点，不枚举也不触碰系统设备。"""
        self.opened = True

    def ready(self):
        """@brief 模拟驱动的就绪屏障，后续测试可独立注入失败。"""
        return self.opened

    def close(self):
        """@brief 关闭本轮内存端点。"""
        self.opened = False

    def write(self, data, receive):
        """@brief 在返回本地写入事实前允许先收到应答。"""
        self.writes += 1
        reply = FIXTURES[data]
        if reply:
            receive(reply)
        return len(data)


class Service(service.Service):
    """注入固定清单，保证开发测试从不调用系统枚举。"""

    def __init__(self, store, clock=milliseconds, driver=Simulated, ttl=60000, grace=120000):
        """@brief 用完全独立的测试设备与动作权限建立服务。"""
        devices = [Device("SIM-" + n, 1, 2, n, 0, "box" + n) for n in "AB"]
        super().__init__(store, clock, driver, ttl, grace, devices=devices, test_actions=FIXTURES)


class Client(pipe.Client):
    """只允许测试子进程连接测试服务。"""

    worker_module = "hostsim"


if __name__ == "__main__":
    if len(sys.argv) > 1:
        asyncio.run(
            pipe.serve(
                Path(sys.argv[1]), max(1000, int(os.environ.get("SERIAL_MCP_IDLE_MS", "1100"))), Service
            )
        )
    else:
        asyncio.run(entry.serve(Client))
