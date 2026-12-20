"""仅供临时进程试验。端点固定为内存对象，独立时钟每秒发出递增样本。"""

import asyncio
import sys
from pathlib import Path

from hostsim import Service, Simulated

from serial_mcp import pipe, service
from serial_mcp.runtime import milliseconds


class Worker(Service):
    def __init__(self, store):
        class Tracker(Simulated):
            def open(self, device, settings):
                super().open(device, settings)
                self.key = device.name
                self.start = milliseconds()
                self.count = 0

            def write(self, data, receive):
                assert data in (b"PING", b"FAIL", b"SILENT")
                with (store.home / "writes").open("ab") as f:
                    f.write(self.key.encode() + b"/" + data + b"\n")
                return super().write(data, receive)

        super().__init__(store, driver=Tracker)
        # 只替换本进程下一次的定位号。实例、授权、轮次继续使用独立随机源。
        real = service.identity

        def once():
            service.identity = real
            return "a" * 32

        service.identity = once
        (store.home / "ready").touch()

    def sweep(self):
        super().sweep()
        for task in list(self.tasks.values()):
            d = task.driver
            elapsed = milliseconds() - d.start
            if elapsed >= (d.count + 1) * 1000:
                d.count += 1
                self.receive(task, f"N{d.count}\n".encode())


if __name__ == "__main__":
    asyncio.run(pipe.serve(Path(sys.argv[1]), int(sys.argv[2]), Worker))
