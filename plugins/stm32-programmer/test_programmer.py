"""开发自测。使用合成 ELF 和厂商输出，不访问 USB 或真实板卡。"""

import contextlib
import io
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import stm32_programmer as app


class ApplicationTests(unittest.TestCase):
    """对照已确定的 LCM 地址、探针与厂商命令，验证写入次数及复位条件。"""

    def setUp(self):
        """@brief 创建只有四个装载字节的工程替身和独立输出目录。"""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.elf = self.root / "lcm.elf"
        self.binary = self.root / "lcm.bin"
        # .data 的运行地址在 RAM，装载时仍须紧跟 Flash 中的首段。
        header = struct.pack("<16sHHIIIIIHHHHHH", b"\x7fELF\x01\x01\x01", 2, 40, 1,
                             0x08000001, 52, 0, 0, 52, 32, 2, 0, 0, 0)
        first = struct.pack("<8I", 1, 116, 0x08000000, 0x08000000, 2, 2, 5, 1)
        second = struct.pack("<8I", 1, 118, 0x20000000, 0x08000002, 2, 8, 6, 1)
        self.elf.write_bytes(header + first + second + b"ABCD")
        self.binary.write_bytes(b"ABCD")
        self.calls = []
        self.info = "Device ID   : 0x478\r\r\nNVM size    : 512 KBytes"
        self.write_log = "File download complete\nDownload verified successfully"

    def vendor(self, args, **kwargs):
        """@brief 记录厂商实参，并在下载时读取实际传入的副本。
        @param[in] args 厂商命令向量。
        @param[in] kwargs 进程选项。
        @return 对应阶段的模拟进程结果。
        """
        self.calls.append(args)
        if "-l" in args:
            output = "ST-LINK SN  : ABCD1234\r\r\n"
        elif "-w" in args:
            # 原文件不能被直接传进写进程，且传给厂商的地址和验证开关必须匹配。
            path = Path(args[args.index("-w") + 1])
            self.assertNotEqual(path, self.binary)
            self.assertEqual(path.read_bytes(), b"ABCD")
            self.assertEqual(args[-2:], ["0x08000000", "-v"])
            output = self.write_log
        elif "-rst" in args:
            output = "Software reset is performed"
        else:
            output = self.info
        return subprocess.CompletedProcess(args, 0, output.encode())

    def invoke(self, *flags):
        """@brief 从真实参数入口运行，构建与厂商进程由替身接管。
        @param[in] flags program 的附加参数。
        @return 本次进程退出码。
        """
        args = ["stm32-programmer", "program", "--cli", sys.executable, *flags]
        with (patch.object(sys, "argv", args), patch.object(app, "build", return_value=(self.elf, self.binary)),
              patch.object(subprocess, "run", side_effect=self.vendor),
              contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO())):
            return app.main()

    def test_program(self):
        """@brief 正常时一次写入校验，再以同一探针请求软件复位。"""
        self.assertEqual(self.invoke(), 0)
        self.assertEqual(len(self.calls), 4)
        # 枚举和目标预检完成后，写入请求本身不能预排复位。
        self.assertIn("st-link-only", self.calls[0])
        self.assertIn("mode=HOTPLUG", self.calls[1])
        self.assertIn("-w", self.calls[2])
        self.assertNotIn("-rst", self.calls[2])
        self.assertEqual(self.calls[3][-1], "-rst")
        for call in self.calls[1:]:
            self.assertIn("sn=ABCD1234", call)
            self.assertIn("reset=SWrst", call)

    def test_preview(self):
        """@brief 离线预览不得枚举或连接设备。"""
        self.assertEqual(self.invoke("--dry-run"), 0)
        self.assertEqual(self.calls, [])

    def test_wrong_target(self):
        """@brief 族号或容量不同不得写入。"""
        for target in ("Device ID : 0x420\nFlash size : 512 KBytes",
                       "Device ID : 0x478\nNVM size : 256 KBytes"):
            self.info = target
            self.assertEqual(self.invoke(), 1)
            self.assertFalse(any("-w" in call for call in self.calls))

    def test_mixed_image(self):
        """@brief 两份产物不一致时在枚举前终止。"""
        self.binary.write_bytes(b"ABCE")
        self.assertEqual(self.invoke(), 1)
        self.assertEqual(self.calls, [])

    def test_no_rewrite_or_reset(self):
        """@brief 退出码为零但缺少校验通过证据，不能重写或复位。"""
        self.write_log = "File download complete\nVerification failed"
        self.assertEqual(self.invoke(), 1)
        self.assertEqual(sum("-w" in c for c in self.calls), 1)
        self.assertFalse(any("-rst" in c for c in self.calls))

    def test_failed_build(self):
        """@brief 目录仍有旧文件时，配置或编译失败均不启动厂商程序。"""
        # 使用本地临时标记文件，不实际启动编译进程。
        (self.root / "6_lcm_app.ioc").touch()
        args = ["stm32-programmer", "program", "--project", str(self.root)]
        with (patch.object(sys, "argv", args), patch.object(app.shutil, "which", return_value="cmake"),
              patch.object(subprocess, "run", side_effect=[None, subprocess.CalledProcessError(1, "cmake")]),
              patch.object(app, "find_cli") as find, contextlib.redirect_stderr(io.StringIO())):
            self.assertEqual(app.main(), 1)
            find.assert_not_called()


if __name__ == "__main__":
    unittest.main()
