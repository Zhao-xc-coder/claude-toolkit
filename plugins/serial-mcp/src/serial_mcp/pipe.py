"""Windows 用户级本机管道，仅传输有长度上限的 JSON。每次调用独立连接，允许并发取消。"""

import asyncio
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from contextlib import closing
from pathlib import Path

import pywintypes
import win32api
import win32con
import win32event
import win32file
import win32pipe
import win32security as security

from .runtime import Refusal, ensure, identity, milliseconds
from .service import Service
from .storage import Store, safe_dir

LIMIT = 512 * 1024


def sid(process):
    """@brief 以进程令牌的用户 SID 进行双向身份核对。"""
    with closing(security.OpenProcessToken(process, win32con.TOKEN_QUERY)) as token:
        return security.GetTokenInformation(token, security.TokenUser)[0]


def endpoint(home):
    """@brief 每个用户与隔离安装域使用独立端点。"""
    # 工具参数不能指定另一用户、远程路径或后台地址。
    user = security.ConvertSidToStringSid(sid(win32api.GetCurrentProcess()))
    key = hashlib.sha256((user + os.path.normcase(str(home.resolve()))).encode()).hexdigest()[:32]
    return r"\\.\pipe\serial-mcp-" + key


def check_peer(pid):
    """@brief 防止其他本机用户借预占同名管道接收控制请求。"""
    with closing(win32api.OpenProcess(0x1000, False, pid)) as handle:
        ensure(sid(handle) == sid(win32api.GetCurrentProcess()), "peer_denied")


def packet(handle, body):
    """@brief 定长上限约束单条消息，传入不可执行的 JSON。"""
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    ensure(len(data) <= LIMIT, "packet_size")
    win32file.WriteFile(handle, data)


def read_packet(handle):
    """@brief 校验消息边界及 JSON 容器，不反序列化可执行对象。"""
    more, data = win32file.ReadFile(handle, LIMIT)
    ensure(not more and len(data) <= LIMIT, "packet_size")
    obj = json.loads(data)
    ensure(isinstance(obj, dict), "packet")
    return obj


def server_handle(address, first):
    """@brief 首个监听者独占创建权。只授权当前用户，拒绝远程客户端。"""
    # 令牌同用户不代表同一任务，任务仍按独立入口持有。
    user = sid(win32api.GetCurrentProcess())
    acl = security.ACL()
    acl.AddAccessAllowedAce(security.ACL_REVISION, win32con.GENERIC_ALL, user)
    attr = security.SECURITY_ATTRIBUTES()
    desc = security.SECURITY_DESCRIPTOR()
    desc.SetSecurityDescriptorDacl(1, acl, 0)
    attr.SECURITY_DESCRIPTOR = desc
    flags = win32pipe.PIPE_ACCESS_DUPLEX
    if first:
        flags |= win32pipe.FILE_FLAG_FIRST_PIPE_INSTANCE
    return win32pipe.CreateNamedPipe(
        address,
        flags,
        win32pipe.PIPE_TYPE_MESSAGE
        | win32pipe.PIPE_READMODE_MESSAGE
        | win32pipe.PIPE_REJECT_REMOTE_CLIENTS,
        32,
        LIMIT,
        LIMIT,
        1000,
        attr,
    )


def handle_request(pipe, loop, service):
    """@brief 在独立线程等待管道，不让慢客户端占据任务循环。"""
    with closing(pipe):
        try:
            check_peer(win32pipe.GetNamedPipeClientProcessId(pipe))
            req = read_packet(pipe)
            ensure(req.get("protocol") == 2, "incompatible")
            actor = req["session"]
            ensure(isinstance(actor, str) and len(actor) == 32, "session")
            ensure(isinstance(req["args"], dict) and isinstance(req["name"], str), "arguments")
            future = asyncio.run_coroutine_threadsafe(
                service.call(actor, req["name"], req["args"]), loop
            )
            reply = future.result()
        except Refusal as exc:
            reply = {"ok": False, "code": str(exc)}
        except Exception:  # noqa: BLE001 - 隔离不可信输入，屏蔽原始异常内容
            # 错误响应不能回显原始请求、堆栈或管道内部凭据。
            reply = {"ok": False, "code": "transport_error"}
        try:
            packet(pipe, reply)
            win32file.FlushFileBuffers(pipe)
        except (OSError, pywintypes.error, Refusal):
            return


def accept(address, pipe, loop, service):
    """@brief 保留一个监听实例，避免短连接关闭导致仲裁空窗。"""
    while True:
        try:
            win32pipe.ConnectNamedPipe(pipe, None)
        except pywintypes.error as exc:
            if exc.winerror != 535:
                raise
        active = pipe
        pipe = server_handle(address, False)
        threading.Thread(target=handle_request, args=(active, loop, service), daemon=True).start()


async def serve(home, idle, factory=Service):
    """@brief 按需后台。仍有客户端、监听或恢复窗时不能空闲退出。"""
    address = endpoint(home)
    try:
        pipe = server_handle(address, True)
    except pywintypes.error as exc:
        if exc.winerror in (5, 231):
            return
        raise
    store = Store(home)
    marker = home / "log-root.json"
    if marker.is_file() and not marker.is_symlink():
        store.switch(json.loads(marker.read_text(encoding="utf8"))["directory"])
    service = factory(store)
    loop = asyncio.get_running_loop()
    threading.Thread(target=accept, args=(address, pipe, loop, service), daemon=True).start()
    while True:
        await asyncio.sleep(0.05)
        service.sweep()
        # 最后一次活动包括客户端保活和独立监听结束。
        if service.idle_due(milliseconds(), idle):
            return


def connect_once(address):
    """@brief 打开单次请求并校验服务归属，失败时保持原错误。"""
    p = win32file.CreateFile(
        address,
        win32con.GENERIC_READ | win32con.GENERIC_WRITE,
        0,
        None,
        win32con.OPEN_EXISTING,
        0,
        None,
    )
    try:
        check_peer(win32pipe.GetNamedPipeServerProcessId(p))
        win32pipe.SetNamedPipeHandleState(p, win32pipe.PIPE_READMODE_MESSAGE, None, None)
        return p
    except BaseException:
        p.Close()
        raise


def connect(home, module="serial_mcp.pipe"):
    """@brief 冷启动加锁复查，只重试尚未发送的连接。"""
    addr = endpoint(home)
    try:
        return connect_once(addr)
    except pywintypes.error as exc:
        if exc.winerror not in (2, 231):
            raise
    with closing(
        win32event.CreateMutex(None, False, "Local\\serial-start-" + addr.split("-")[-1])
    ) as lock:
        ensure(win32event.WaitForSingleObject(lock, 8000) in (0, 128), "startup_timeout")
        try:
            end = time.monotonic() + 6
            child = None
            while time.monotonic() < end:
                try:
                    return connect_once(addr)
                except pywintypes.error as exc:
                    if exc.winerror not in (2, 231):
                        raise
                    if child is None and exc.winerror == 2:
                        # 后台与前端标准流隔离，避免破坏 MCP 协议。
                        child = subprocess.Popen(
                            [
                                sys.executable,
                                *(["-I"] if sys.flags.isolated else []),
                                "-m",
                                module,
                                str(home),
                            ],
                            stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW,
                        )
                    time.sleep(0.04)
            raise Refusal("startup_timeout")
        finally:
            win32event.ReleaseMutex(lock)


def base_dir():
    """@brief 由启动方指定隔离工作区，默认在当前用户的本机目录。"""
    fallback = Path(os.environ["LOCALAPPDATA"]) / "serial-mcp" / "local"
    return safe_dir(os.environ.get("SERIAL_MCP_HOME", fallback))


class Client:
    """直接 Python 入口与 MCP 入口共用客户端，不向工具结果公开内部会话。"""

    worker_module = "serial_mcp.pipe"

    def __init__(self, home=None):
        """@brief 建立独立执行者。@param home 本地启动设置，不接受设备输出覆盖。"""
        self.home = safe_dir(home or base_dir())
        self.session = identity()
        self.stop = threading.Event()
        self.worker = None
        self.guard = threading.Lock()

    def _send(self, name, args, launch=True):
        """@brief 发送一次，不在结果不明时重放。"""
        opener = connect(self.home, self.worker_module) if launch else connect_once(endpoint(self.home))
        with closing(opener) as p:
            packet(p, {"session": self.session, "protocol": 2, "name": name, "args": args})
            return read_packet(p)

    def _heartbeat(self):
        """@brief 每 10 秒保活，不启动或复活已丢失的后台。"""
        while not self.stop.wait(10):
            try:
                self._send("_renew", {}, False)
            except (OSError, pywintypes.error, Refusal, ValueError):
                return

    def call(self, tool, **arguments):
        """@brief 调用 serial_ 工具。@param arguments 与 SDK 发现结果相同，二进制可直接传 bytes。"""
        from .contract import TOOLS

        name = tool.removeprefix("serial_")
        ensure(name in TOOLS and not self.stop.is_set(), "client_state")
        if isinstance(arguments.get("data"), bytes):
            arguments.update(data=arguments["data"].hex(), format="hex")
        result = self._send(name, arguments)
        with self.guard:
            if (self.worker is None or not self.worker.is_alive()) and not self.stop.is_set():
                self.worker = threading.Thread(target=self._heartbeat, daemon=True)
                self.worker.start()
        return result

    def close(self):
        """@brief 关闭执行者，独立采集按原授权期限继续。"""
        if self.stop.is_set():
            return
        self.stop.set()
        if self.worker:
            self.worker.join(timeout=1)
            try:
                self._send("_exit", {}, False)
            except (OSError, pywintypes.error, Refusal, ValueError):
                return

    def __enter__(self):
        """@brief 返回当前入口。"""
        return self

    def __exit__(self, *exc):
        """@brief 即使调用异常也结束续租。"""
        self.close()


if __name__ == "__main__":
    asyncio.run(
        serve(safe_dir(sys.argv[1]), max(1000, int(os.environ.get("SERIAL_MCP_IDLE_MS", "300000"))))
    )
