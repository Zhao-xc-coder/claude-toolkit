"""Windows 数据面。枚举不打开端口，只有经服务授权的申请才构造 pySerial 句柄。"""

import asyncio
import ctypes
import queue
import re
import threading
from contextlib import suppress
from dataclasses import asdict

import serial
from serial.tools import list_ports

from .runtime import Device, Refusal, ensure, milliseconds, port_name, resolve


def windows_ids():
    """@brief 用 SetupAPI 读取当前端口实例与容器。@return COM 名到实例和容器的映射。"""
    # pySerial 的 interface 在 Windows 可能只是一段描述，单独取实例中的 MI_xx。
    from uuid import UUID

    from serial.tools import list_ports_windows as api

    class Property(ctypes.Structure):
        _fields_ = [("fmtid", ctypes.c_ubyte * 16), ("pid", ctypes.c_ulong)]

    key = Property.from_buffer_copy(
        UUID("8c7ed206-3f8a-4827-b3ab-ae9e1faefc6c").bytes_le + (2).to_bytes(4, "little")
    )
    prop = ctypes.WinDLL("setupapi").SetupDiGetDevicePropertyW
    prop.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(api.SP_DEVINFO_DATA),
        ctypes.POINTER(Property),
        ctypes.POINTER(api.DWORD),
        ctypes.c_void_p,
        api.DWORD,
        ctypes.POINTER(api.DWORD),
        api.DWORD,
    ]
    prop.restype = ctypes.c_int
    result = {}
    for family in ("Ports", "Modem"):
        guids = (api.GUID * 16)()
        count = api.DWORD()
        if not api.SetupDiClassGuidsFromName(family, guids, len(guids), ctypes.byref(count)):
            continue
        for guid in guids[: count.value]:
            handle = api.SetupDiGetClassDevs(ctypes.byref(guid), None, None, api.DIGCF_PRESENT)
            try:
                item = api.SP_DEVINFO_DATA()
                item.cbSize = ctypes.sizeof(item)
                index = 0
                while api.SetupDiEnumDeviceInfo(handle, index, ctypes.byref(item)):
                    index += 1
                    # 只读设备登记的名称。缺失或矛盾均不靠位置猜测。
                    reg = api.SetupDiOpenDevRegKey(
                        handle, ctypes.byref(item), api.DICS_FLAG_GLOBAL, 0, api.DIREG_DEV, api.KEY_READ
                    )
                    if not reg or reg == ctypes.c_void_p(-1).value:
                        continue
                    try:
                        name = ctypes.create_unicode_buffer(256)
                        size = api.ULONG(ctypes.sizeof(name))
                        if api.RegQueryValueEx(
                            reg, "PortName", None, None, ctypes.byref(name), ctypes.byref(size)
                        ):
                            continue
                    finally:
                        api.RegCloseKey(reg)
                    ident = ctypes.create_unicode_buffer(1024)
                    if not api.SetupDiGetDeviceInstanceId(
                        handle, ctypes.byref(item), ident, len(ident), None
                    ):
                        continue
                    raw = (ctypes.c_ubyte * 16)()
                    kind = api.DWORD()
                    container = ""
                    if (
                        prop(
                            handle,
                            ctypes.byref(item),
                            ctypes.byref(key),
                            ctypes.byref(kind),
                            raw,
                            16,
                            None,
                            0,
                        )
                        and kind.value == 13
                    ):
                        container = str(UUID(bytes_le=bytes(raw)))
                    port = name.value.upper()
                    ensure(port not in result, "ambiguous_device")
                    result[port] = (ident.value, container)
            finally:
                api.SetupDiDestroyDeviceInfoList(handle)
    return result


def inventory(ports=None, attributes=None):
    """@brief 合并两个只读快照。@param ports 用于测试的枚举入口。@return 保留未知字段的设备列表。"""
    if ports is None:
        ports = list_ports.comports
    if attributes is None:
        attributes = windows_ids
    # 组件不同步可能表示刚发生拔插。存在明确矛盾时整次快照失效。
    try:
        rows = ports()
        ids = attributes() if rows else {}
    except OSError:
        raise Refusal("enumeration_failed") from None
    devices = []
    for row in rows:
        name = row.device.upper()
        if not port_name(name):
            continue
        instance, container = ids.get(name, ("", ""))
        usb = re.search(r"VID_([0-9A-F]{4}).*?PID_([0-9A-F]{4})", instance, re.IGNORECASE)
        if usb:
            ensure((int(usb[1], 16), int(usb[2], 16)) == (row.vid, row.pid), "identity_conflict")
        mi = re.search(r"&MI_([0-9A-F]{2})", instance, re.IGNORECASE)
        channel = int(mi[1], 16) if mi else None
        if channel is None and instance and row.vid is not None:
            # 非复合 USB 串口没有 MI 字段，仍由序列号和实例交叉确认。
            channel = 0
        sn = row.serial_number or ""
        if "&" in sn and instance.upper().startswith("USB\\"):
            sn = ""  # Windows 位置派生的复合设备实例尾段不能替代硬件序列号。
        devices.append(
            Device(name, row.vid, row.pid, sn, channel, container, instance, row.location or "")
        )
    return devices


def describe(device, devices):
    """@brief 让调用者区分可见、缺字段、冲突与已确认，枚举本身不探测占用。"""
    missing = [k for k in ("vid", "pid", "serial", "interface") if getattr(device, k) in (None, "")]
    try:
        resolve(device, devices)
        reason = "unique"
    except Refusal as exc:
        reason = str(exc)
    return asdict(device) | {
        "missing": missing,
        "identity": reason,
        "external_busy": None,
        "direct": bool(port_name(device.name)),
        "stable": reason == "unique",
    }


def driver_fault(exc):
    """@brief 只返回可公开的错误类别和系统编号，避免回显串口内容。"""
    # pySerial 在 Windows 会将 WinError 包在 SerialException 的文本中。
    number = getattr(exc, "winerror", None)
    if number is None:
        found = re.search(r"(?:WinError\s+|,\s*None,\s*)(\d+)", str(exc))
        number = int(found[1]) if found else None
    code = {
        2: "device_absent",
        3: "device_absent",
        5: "busy_or_access_denied",
        32: "port_busy",
        1167: "disconnected",
    }.get(number, "driver_error")
    return code, number


class SerialPort:
    """一个实例只拥有一轮物理句柄。接收线程只投递原始块，任务状态只在 asyncio 线程改变。"""

    def __init__(self, factory=None):
        """@brief 可由主机测试注入 pySerial 内存回环，实际入口始终使用 Serial。"""
        self.factory = factory or serial.Serial
        self.port = None
        self.stopping = threading.Event()
        self.started = threading.Event()
        self.inbox = queue.Queue(maxsize=512)
        self.thread = None
        self.fault = None
        self.tx_active = threading.Event()
        self.interrupted = threading.Event()
        self.tx_pending = None

    def open(self, device, settings):
        """@brief 配置后独占打开。@param device 已核实的 COM 接口。@param settings 物理帧参数。"""
        # 生产路径绝不接受 URL，避免网络后端和测试回环绕过绑定。
        ensure(port_name(device.name) == device.name and device.name, "device_name")
        flow = settings["flow"]
        port = self.factory(
            port=None,
            baudrate=settings["baud"],
            bytesize=settings["data_bits"],
            parity=settings["parity"],
            stopbits=settings["stop_bits"],
            timeout=0.03,
            write_timeout=1.0,
            xonxoff=flow == "xonxoff",
            rtscts=flow in (True, "rtscts"),
            dsrdtr=flow == "dsrdtr",
        )
        self.port = port
        port.port = device.name
        # 默认不主动复位目标。部分 USB 桥在打开时的瞬态需现场确认。
        port.dtr = settings.get("dtr", False)
        port.rts = settings.get("rts", False)
        port.open()

    def listen(self, loop, on_bytes, on_loss):
        """@brief 安装接收及断线回调，等待读线程就绪后才允许通知外部复位。"""
        self.loop, self.on_bytes, self.on_loss = loop, on_bytes, on_loss
        self.thread = threading.Thread(target=self._reader, daemon=True, name="serial-rx")
        self.thread.start()
        ensure(self.started.wait(1) and self.ready(), "not_ready")

    def ready(self):
        """@brief 句柄、线程和故障状态必须同时有效。"""
        return bool(
            self.port
            and self.port.is_open
            and self.started.is_set()
            and not self.stopping.is_set()
            and not self.fault
        )

    def _reader(self):
        """@brief 持续接收并在读取返回时标记单调时间。队满按证据中断处理。"""
        self.started.set()
        try:
            while not self.stopping.is_set():
                data = self.port.read(max(1, min(self.port.in_waiting, 8192)))
                if data and not self.stopping.is_set():
                    self.inbox.put_nowait((milliseconds(), data))
                    self.loop.call_soon_threadsafe(self.drain)
        except (OSError, ValueError, queue.Full, RuntimeError) as exc:
            if not self.stopping.is_set():
                self.fault = ("rx_overflow", None) if isinstance(exc, queue.Full) else driver_fault(exc)
                with suppress(RuntimeError):
                    self.loop.call_soon_threadsafe(self.drain)

    def drain(self):
        """@brief 仅事件循环调用，在建立新边界前同步已读块，禁止后台线程修改任务。"""
        for _ in range(self.inbox.maxsize):
            try:
                at, data = self.inbox.get_nowait()
            except queue.Empty:
                break
            self.on_bytes(data, at)
        if self.fault and not self.stopping.is_set():
            self.on_loss(*self.fault)

    async def transmit(self, wire, check, remaining):
        """@brief 在后台只发一次。@param check 实写前权限屏障。@param remaining 剩余毫秒回调。"""

        def send():
            """@brief 在工作线程重新校验代次与总预算，取消后不进入驱动。"""
            ms = remaining()
            if ms <= 0:
                return 0, "write_timeout"
            try:
                self.port.write_timeout = ms / 1000
                self.tx_active.set()
                check()
                if remaining() <= 0:
                    return 0, "write_timeout"
                ensure(self.ready(), "disconnected")
                return self.port.write(wire), None
            except serial.SerialTimeoutException:
                return None, "write_timeout"
            except (ValueError, OSError):
                return None, "write_unknown"
            finally:
                self.tx_active.clear()

        ensure(self.tx_pending is None or self.tx_pending.done(), "writer_pending")
        self.interrupted.clear()
        pending = asyncio.create_task(asyncio.to_thread(send))
        self.tx_pending = pending

        def consume(future):
            """@brief 迟到异常不能变成事件循环中的未处理异常或改变终态。"""
            if not future.cancelled():
                future.exception()

        pending.add_done_callback(consume)
        try:
            while not pending.done():
                done, _ = await asyncio.wait(
                    [pending], timeout=max(0.001, min(0.02, remaining() / 1000))
                )
                if not done and (remaining() <= 0 or self.interrupted.is_set()):
                    self.interrupt()
                    # 给驱动一次有限的退出机会。未确认的写入保持隔离，绝不复用。
                    if not (await asyncio.wait([pending], timeout=0.10))[0]:
                        self.fault = ("writer_pending", None)
                        self.loop.call_soon(self.drain)
                        return None, "write_unknown"
                    break
            return await asyncio.shield(pending)
        except asyncio.CancelledError:
            self.interrupt()
            self.fault = ("writer_pending", None)
            self.loop.call_soon(self.drain)
            raise

    def interrupt(self):
        """@brief 取消只影响在途写入，不能撤回已经通过线路的字节。"""
        self.interrupted.set()
        if self.tx_active.is_set():
            with suppress(OSError, AttributeError, TypeError):
                self.port.cancel_write()

    def close(self):
        """@brief 先停止读线程，最后归还 Windows 句柄。关闭不确定时保留仲裁登记。"""
        self.stopping.set()
        if not self.port:
            return
        if self.port.is_open:
            with suppress(OSError, AttributeError, TypeError):
                self.port.cancel_read()
        if self.thread:
            self.thread.join(timeout=0.5)
            if self.thread.is_alive():
                raise OSError("reader_pending")
        if self.tx_pending is not None and not self.tx_pending.done():
            self.interrupt()
            raise OSError("writer_pending")
        self.port.close()
