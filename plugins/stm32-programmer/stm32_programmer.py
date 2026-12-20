"""STM32 Programmer 首版。构建 LCM Application，核对镜像后通过 ST-Link 下载。"""

import argparse
import hashlib
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile

VERSION = "0.1.0"
FLASH = 0x08000000
CAPACITY = 512 * 1024
SECTOR = 8192
CLI_NAME = "STM32_Programmer_CLI.exe"


def find_cli(explicit: str | None) -> Path:
    """@brief 定位 ST 官方程序，优先使用本次明确指定的路径。
    @param[in] explicit 可执行文件路径，未指定时按本机环境查找。
    @return 本次调用固定的 CLI 绝对路径。
    """
    # ST 安装器通常只设置 STM32_PRG_PATH，不一定添加到 PATH。
    if explicit:
        candidates = [Path(explicit)]
    else:
        candidates = []
        if os.getenv("STM32_PRG_PATH"):
            candidates.append(Path(os.environ["STM32_PRG_PATH"].strip('"')) / CLI_NAME)
        if found := shutil.which(CLI_NAME):
            candidates.append(Path(found))
        candidates.append(Path(os.getenv("ProgramFiles", "C:/Program Files"))
                          / "STMicroelectronics/STM32Cube/STM32CubeProgrammer/bin" / CLI_NAME)
    for path in candidates:
        if path.is_file():
            return path.resolve()
    raise ValueError("找不到 STM32CubeProgrammer，请用 --cli 指定 STM32_Programmer_CLI.exe。")


def build(project: Path) -> tuple[Path, Path]:
    """@brief 以 Application 预设配置并构建，失败时不使用旧文件。
    @param[in] project 6_lcm_app 工程根目录。
    @return 同次构建的 ELF 与 BIN 路径。
    """
    if not (project / "6_lcm_app.ioc").is_file():
        raise ValueError(f"请用 --project 指定 6_lcm_app 工程目录。当前为 {project}")
    out = project / "build" / "Application"
    env = os.environ.copy()
    # 使用已有缓存对应的工具链，保留本机 Shell 配置。首次配置时兼容 Cube 的工具包目录。
    cache = out / "CMakeCache.txt"
    cached = {}
    if cache.is_file():
        for line in cache.read_text(encoding="utf-8", errors="replace").splitlines():
            if match := re.match(r"(CMAKE_COMMAND|CMAKE_MAKE_PROGRAM|CMAKE_OBJCOPY):\w+=(.+)", line):
                cached[match[1]] = Path(match[2])
    roots = [Path.home() / "AppData/Local/stm32cube/bundles"]
    if os.getenv("CUBE_BUNDLE_PATH"):
        roots.insert(0, Path(os.environ["CUBE_BUNDLE_PATH"]))
    bins = [str(p.parent) for p in cached.values() if p.is_file()]
    for tool in ("cmake", "ninja", "gnu-tools-for-stm32"):
        for root in roots:
            versions = (root / tool).glob("*/bin")
            bins.extend(str(p) for p in sorted(versions, reverse=True))
    env["PATH"] = os.pathsep.join([*bins, env.get("PATH", "")])
    cmake = shutil.which("cmake", path=env["PATH"])
    if not cmake:
        raise ValueError("找不到 CMake。请安装 STM32Cube 工具链或将 cmake 加入 PATH。")
    # 不清空构建目录，允许 Ninja 正常增量构建。构建失败时 check=True 立即退出。
    configure = [cmake, "--preset", "Application"]
    accounts = project / "build/local/lcm_accounts.inc"
    if not cache.exists() and accounts.is_file():
        configure.append(f"-DLCM_SHELL_ACCOUNTS_FILE={accounts.as_posix()}")
    for cmd in (configure, [cmake, "--build", "--preset", "Application"]):
        subprocess.run(cmd, cwd=project, env=env, check=True)
    return out / "lcm.elf", out / "lcm.bin"


def snapshot(elf: Path, binary: Path, folder: Path) -> Path:
    """@brief 从 ELF 装载地址核对 LCM 连续镜像，固定本次下载副本。
    @param[in] elf 本轮 Application ELF。
    @param[in] binary 本轮 objcopy 导出的 BIN。
    @param[in] folder 本次任务独占的临时目录。
    @return 经字节比较的 BIN 副本，调用方负责清理。
    """
    raw = elf.read_bytes()
    if len(raw) < 52 or raw[:6] != b"\x7fELF\x01\x01" or struct.unpack_from("<HH", raw, 16) != (2, 40):
        raise ValueError("需要 32 位小端 ARM 可执行 ELF。")
    offset, = struct.unpack_from("<I", raw, 28)
    size, count = struct.unpack_from("<HH", raw, 42)
    if size != 32 or offset + size * count > len(raw):
        raise ValueError("ELF 程序头无效。")
    # 使用物理装载地址 p_paddr。RAM 中运行的 .data 初值也占用 Flash，跳过纯 BSS。
    segments = []
    for i in range(count):
        kind, pos, _, addr, length = struct.unpack_from("<5I", raw, offset + i * size)
        if kind == 1 and length:
            if pos + length > len(raw) or addr + length > FLASH + CAPACITY:
                raise ValueError("ELF 装载段截断或超出 LCM Flash。")
            segments.append((addr, raw[pos:pos + length]))
    image = bytearray()
    for addr, data in sorted(segments):
        if addr != FLASH + len(image):
            raise ValueError("首版只支持从 0x08000000 开始的连续 LCM Application。")
        image.extend(data)
    if not image or binary.read_bytes() != image:
        raise ValueError("ELF 与 BIN 内容不符或为空，已停止下载。")
    # 固定已比对的字节，后续工作区重新编译不会替换厂商进程的输入。
    path = folder / "lcm.bin"
    path.write_bytes(image)
    end = FLASH + len(image)
    limit = FLASH + ((len(image) + SECTOR - 1) // SECTOR) * SECTOR
    print(f"镜像 {binary}\n{len(image)} 字节，写入 [0x{FLASH:08X}, 0x{end:08X})，"
          f"覆盖扇区止于 0x{limit:08X}（不含）\nSHA-256 {hashlib.sha256(image).hexdigest()}")
    return path


def cube(cli: Path, *args: str) -> str:
    """@brief 同步运行一次厂商命令并保留本机终端输出。
    @param[in] cli 已定位的厂商程序。
    @param[in] args 逐项传入的参数，包含路径时也不拼接 shell。
    @return 去除 ANSI 颜色码的厂商输出。
    """
    # 部分版本报错仍返回零，后续步骤还要核实对应的正向证据。
    proc = subprocess.run([cli, *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          timeout=120, check=False)
    text = re.sub(r"\x1b\[[0-9;]*m", "", proc.stdout.decode("utf-8", errors="replace"))
    text = text.replace("\r\r\n", "\n").replace("\r\n", "\n")
    print(text.rstrip(), flush=True)
    if proc.returncode or re.search(r"(?im)^\s*(?:error\s*:|fatal\b|st-link error\b)", text):
        raise ValueError(f"CubeProgrammer 报错（退出码 {proc.returncode}）。请检查探针占用、供电和接线。")
    return text


def select_probe(cli: Path, requested: str | None) -> str:
    """@brief 非侵入枚举探针，仅允许唯一匹配项。
    @param[in] cli 厂商程序。
    @param[in] requested 用户指定的完整序列号，可为空。
    @return 实际枚举的探针序列号。
    """
    # 多台时不按顺序猜，避免将正确固件下载到相邻台架。
    text = cube(cli, "-l", "st-link-only")
    probes = re.findall(r"(?im)^\s*ST-?LINK\s+SN\s*:\s*([0-9a-f]+)\s*$", text)
    if requested:
        probes = [sn for sn in probes if sn.upper() == requested.upper()]
    if len(probes) != 1:
        raise ValueError("没有可用探针或选择不唯一。请检查 USB，连接多台时用 --sn 指定完整序列号。")
    return probes[0]


def check_target(cli: Path, sn: str, freq: int) -> tuple[str, ...]:
    """@brief 通过 HOTPLUG 查询设备并返回本次固定连接参数。
    @param[in] cli 厂商程序。
    @param[in] sn 唯一匹配的 ST-Link 序列号。
    @param[in] freq SWD 频率，单位 kHz。
    @return 后续下载和复位共同使用的参数。
    """
    conn = ("-c", "port=SWD", f"sn={sn}", f"freq={freq}", "reset=SWrst")
    # 先非复位连接检查芯片族和容量。串口、探针型号不能代表目标芯片。
    info = cube(cli, *conn, "mode=HOTPLUG")
    # CubeProgrammer 2.24.0 在 H533 上显示 NVM size，旧版可能使用 Flash size。
    if not (re.search(r"Device\s+ID\s*:\s*0x0*478\b", info, re.I)
            and re.search(r"(?:NVM|Flash)\s+size\s*:\s*512\s*K(?:i?B|Bytes?)\b", info, re.I)):
        raise ValueError("未确认设备 ID 0x478 和 512 KiB Flash，未写入。")
    print("目标检查通过，设备族 0x478，容量 512 KiB。")
    return conn


def program(cli: Path, image: Path, sn: str, freq: int) -> None:
    """@brief 核对 LCM 目标后提交一次写入和校验，成功才请求软件复位。
    @param[in] cli 厂商程序。
    @param[in] image 已核对的私有 BIN 文件。
    @param[in] sn 本次固定的探针序列号。
    @param[in] freq SWD 请求频率，单位 kHz。
    @note 复位命令完成不代表 Shell 已启动。任何阶段失败均不重放写入。
    """
    conn = check_target(cli, sn, freq)
    # J3 无 NRST。-v 必须紧随 -w，禁止对不确定的写入自动重试。
    print("开始下载并校验，请勿断电。", flush=True)
    result = cube(cli, *conn, "mode=NORMAL", "-w", str(image), f"0x{FLASH:08X}", "-v")
    if not (re.search(r"File download complete", result, re.I)
            and re.search(r"Download verified successfully", result, re.I)):
        raise ValueError("未确认下载和校验均成功。Flash 可能已经改变，已停止，未请求末尾复位。")
    # 另一次非复位连接仅执行软件复位，避免失败时仍执行预排的启动命令。
    print("Flash 校验通过，正在请求软件复位。", flush=True)
    reset = cube(cli, *conn, "mode=HOTPLUG", "-rst")
    if not re.search(r"(?:software|system)\s+reset\s+(?:is\s+)?(?:performed|successful)", reset, re.I):
        raise ValueError("Flash 已校验，软件复位结果待确认，请检查上方输出，不要重复烧录。")
    print("下载、校验和软件复位完成。应用启动状态请通过串口确认。")


def main() -> int:
    """@brief 解析命令。默认只显示帮助，program 才进入构建流程。
    @retval 0 帮助、枚举、预览或所请求的烧录动作完成。
    @retval 1 操作失败，终端保留最后确认的阶段。
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=VERSION)
    sub = parser.add_subparsers(dest="action")
    listing = sub.add_parser("list", help="仅枚举 ST-Link")
    flash = sub.add_parser("program", help="构建并下载 LCM Application")
    check = sub.add_parser("check", help="只检查探针、芯片族和容量，不下载")
    for cmd in (listing, flash, check):
        cmd.add_argument("--cli", help="STM32_Programmer_CLI.exe 路径")
    for cmd in (flash, check):
        cmd.add_argument("--sn", help="ST-Link 完整序列号")
        cmd.add_argument("--freq", type=int, default=8000, help="SWD 频率 kHz，默认 8000")
    flash.add_argument("--project", type=Path, help="6_lcm_app 根目录，默认当前工程")
    flash.add_argument("--dry-run", action="store_true", help="仅构建并核对镜像，不访问设备")
    args = parser.parse_args()
    try:
        if not args.action:
            parser.print_help()
        elif args.action == "list":
            cube(find_cli(args.cli), "-l", "st-link-only")
        else:
            if args.freq <= 0:
                parser.error("--freq 需要正整数")
            if args.action == "check":
                cli = find_cli(args.cli)
                check_target(cli, select_probe(cli, args.sn), args.freq)
                return 0
            root = args.project or (Path("6_lcm_app") if Path("6_lcm_app").is_dir() else Path.cwd())
            elf, binary = build(root.resolve())
            # 预览路径在任何 USB 枚举之前结束。任务退出时仅清理自己的副本。
            with tempfile.TemporaryDirectory(prefix="lcm-") as temp:
                image = snapshot(elf, binary, Path(temp))
                if args.dry_run:
                    print("预览完成，未访问设备。")
                    return 0
                cli = find_cli(args.cli)
                program(cli, image, select_probe(cli, args.sn), args.freq)
    except (OSError, ValueError, subprocess.SubprocessError, KeyboardInterrupt) as error:
        print(f"已停止，未自动重试。{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
