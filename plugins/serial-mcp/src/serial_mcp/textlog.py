"""串口文本视图。直接追加 UTF-8，结构化归档仍独立保存原始字节和事件边界。"""

import codecs
from datetime import datetime

from .runtime import ensure, identity
from .storage import fingerprint


class Lines:
    """跨分包延续方向、行位置和 UTF-8 解码状态。无换行提示符立即可见。"""

    def __init__(self, hexadecimal=False):
        self.hexadecimal = hexadecimal
        self.decoder = codecs.getincrementaldecoder("utf-8")("surrogateescape")
        self.direction = None
        self.ended = True
        self.cr = False
        self.when = None

    def render(self, direction, data, at, final=False):
        """@brief 新行加本地毫秒时间与方向。原有 CR、LF、空行和水平制表符保持原样。"""
        parts = []
        if direction != self.direction:
            if self.direction:
                parts.append(self.render(self.direction, b"", self.when, final=True).decode())
                if not self.ended:
                    parts.append("\r\n")
            self.ended = True
            self.cr = False
            self.direction = direction
        if not self.decoder.getstate()[0]:
            self.when = at

        def prefix():
            timestamp = datetime.fromisoformat(self.when).astimezone()
            return f"[{timestamp:%Y-%m-%d %H:%M:%S}.{timestamp.microsecond // 1000:03}] {direction}  "

        if self.hexadecimal:
            if data:
                parts.append(prefix() + "[HEX] " if self.ended else " ")
                parts.append(data.hex(" ").upper())
                self.ended = False
            return "".join(parts).encode()

        text = self.decoder.decode(data, final=final)
        binary = bytearray()

        def drain():
            if binary:
                parts.append("[HEX " + binary.hex(" ").upper() + "]")
                binary.clear()

        for char in text:
            if self.ended and not (self.cr and char == "\n"):
                parts.append(prefix())
            self.cr = char == "\r"
            self.ended = char in "\r\n"
            if char in "\r\n\t" or not (
                ord(char) < 32 or 127 <= ord(char) <= 159 or 0xDC80 <= ord(char) <= 0xDCFF
            ):
                drain()
                parts.append(char)
            else:
                binary.extend(char.encode("utf-8", "surrogateescape"))
            self.when = at
        drain()
        return "".join(parts).encode("utf-8")


class TextLog:
    """由归档线程独占。只将驱动确认写入的 TX 字节记入文本，避免伪造成功发送。"""

    def __init__(self, store, run, mode, project, display):
        self.store, self.run, self.mode, self.project = store, run, mode, project
        self.root = store.root
        self.files = []
        self.hexadecimal = display == "hex"
        self.lines = Lines(self.hexadecimal)
        self.pending = None
        self.deferred = []
        self.uncertain = False
        self._open()

    def _open(self):
        """@brief 采集开始即登记可直接打开的文件，不等待串口出现第一行。"""
        ensure(self.root == self.store.root, "root_changed")
        label = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        path = self.root / f"run-{label}-{identity()}.log"
        path.touch(exist_ok=False)
        reasons = ["active"] if self.mode == "continuous" else ["active", self.mode]
        self.store.register(path, self.run, reasons, self.project, self.mode)
        self.files.append(path)
        self.size = 0
        self.opened = self.store.clock()

    def _write(self, output):
        if not output:
            return
        path = self.files[-1]
        self.store.charge(len(output), self.project)
        fp = fingerprint(path)
        ensure(fp[:2] == self.store.files[str(path)]["id"][:2] and fp[2] == self.size, "changed")
        # 二进制追加避免 Windows 文本模式将 CRLF 再次展开。每个事件结束即可在编辑器读取。
        with path.open("ab") as file:
            ensure(file.write(output) == len(output), "short_write")
        self.size += len(output)

    def _emit(self, direction, data, at):
        if not data:
            return
        pending = self.lines.decoder.getstate()[0]
        join_crlf = self.lines.cr and self.lines.direction == direction and data.startswith(b"\n")
        output = self.lines.render(direction, data, at)
        if (
            self.size
            and output
            and (
                self.size + len(output) > self.store.segment
                or self.store.clock() - self.opened >= self.store.period
            )
            and not pending
            and not join_crlf
        ):
            self.store.finish(self.files[-1], self.uncertain)
            self._open()
            self.lines = Lines(self.hexadecimal)
            output = self.lines.render(direction, data, at)
        self._write(output)

    def _flush_rx(self):
        events, self.deferred = self.deferred, []
        for event in events:
            self._emit("RX", bytes.fromhex(event["hex"]), event["at"])

    def append(self, event):
        """@brief 写入期间到达的快速回显随确认后的发送前缀按序落盘。"""
        kind = event.get("kind")
        if kind == "tx_attempt":
            self.pending = event
        elif kind == "tx_result":
            if self.pending is not None:
                count = event["written"]
                if count is None:
                    self.uncertain = True
                elif count:
                    self._emit("TX", bytes.fromhex(self.pending["hex"])[:count], self.pending["at"])
                self.pending = None
                self._flush_rx()
        elif kind == "rx":
            if self.pending is None:
                self._emit("RX", bytes.fromhex(event["hex"]), event["at"])
            else:
                ensure(len(self.deferred) < 1024, "archive_overflow")
                self.deferred.append(event)

    def close(self, failed):
        """@brief 停止、超时或断线时保留不完整字符的原始十六进制。"""
        try:
            self._flush_rx()
            if self.lines.direction:
                self._write(self.lines.render(self.lines.direction, b"", self.lines.when, final=True))
        except Exception:
            failed = True
            raise
        finally:
            self.store.finish(self.files[-1], failed or self.pending is not None or self.uncertain)
        ensure(self.pending is None and not self.uncertain, "write_unknown")
