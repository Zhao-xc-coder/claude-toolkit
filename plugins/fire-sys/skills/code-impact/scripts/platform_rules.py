"""平台探测与规则预设。

设计原则：**通用形态内置，厂商 API 名字外置。**

内存映射寄存器访问在 C 里的形态是跨厂商的（写全大写的成员），只有厂商 SDK 的
函数命名各不相同。所以把前者写死在通用规则里，后者做成可探测、可覆盖的预设。

探测不出平台时退到 generic —— 只用平台无关规则，仍然可用，只是会漏掉那些
只调 SDK 封装、自己不碰寄存器的驱动层函数。

覆盖：被分析仓库根目录的 `.code-impact.json`
    {"platform": "esp-idf"}                       选预设
    {"platform": "custom",
     "driver_call": "\\bmy_bsp_[a-z]+\\(",         自定义厂商模式
     "driver_dirs": "^(hal|myport)(/|$)"}

用法:
    python platform_rules.py --repo <路径>
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import emit  # noqa: E402

# ---------------------------------------------------------------- 平台无关规则

# 内存映射寄存器写入：写一个全大写的结构体成员。GPIOB->BSRR、PORTA->PCR 都命中，
# 不依赖任何厂商的寄存器名枚举。
REGISTER_WRITE = r"\w\s*->\s*[A-Z][A-Z0-9_]*(\s*\[[^\]]*\])?\s*(=|\|=|&=|\^=)"
# volatile 指针解引用写入 —— C 语言级，完全通用。
# 用 [^;]* 而不是 \)\s*[A-Za-z_]：后者漏掉裸十六进制地址；且这个写法排除了读。
VOLATILE_WRITE = r"\*\s*\(\s*volatile\b[^;]*="
# 直接对全大写宏做位操作：P1OUT |= BIT0（MSP430、AVR、8051 等常见写法）
MACRO_BITOP = r"\b[A-Z][A-Z0-9_]{2,}\s*(\|=|&=|\^=)"

# 驱动层目录 —— 跨厂商的行业惯例，比枚举 API 名可靠
DRIVER_DIRS = r"^(hal|drivers?|bsp|port|arch|mcu|chip|soc|periph|ll|platform)(/|$)"

# ---------------------------------------------------------------- 平台预设

PRESETS = {
    "stm32": {
        "includes": [r"stm32\w*_hal", r"stm32\w*_ll_", r"stm32\w+xx\.h", r"core_cm\d"],
        "driver_call": r"\b(HAL|LL)_[A-Za-z0-9]+_[A-Za-z0-9]+",
        "isr": r"(_IRQHandler|_Handler)$",
    },
    "esp-idf": {
        "includes": [r"driver/(gpio|uart|spi_master|i2c|ledc)\.h", r"esp_(system|log|err)\.h"],
        "driver_call": r"\b(gpio|uart|spi|i2c|ledc|adc|rmt|nvs)_[a-z_]+",
        "isr": r"(_isr_handler|_intr_handler)$",
    },
    "nxp": {
        "includes": [r"fsl_\w+\.h", r"MK\w+\.h"],
        "driver_call": r"\b(GPIO|UART|LPUART|SPI|I2C|FTM|ADC)_[A-Z][A-Za-z0-9]+",
        "isr": r"(_IRQHandler|_DriverIRQHandler)$",
    },
    "zephyr": {
        "includes": [r"zephyr/", r"<zephyr\.h>"],
        "driver_call": r"\b(gpio|uart|spi|i2c|pwm|adc)_[a-z_]+",
        "isr": r"(_isr|_handler)$",
    },
    "linux": {
        "includes": [r"sys/ioctl\.h", r"sys/mman\.h", r"linux/\w+\.h", r"fcntl\.h"],
        # Linux 下"碰硬件"= 系统调用与设备节点操作，形态与单片机完全不同
        "driver_call": r"\b(ioctl|mmap|munmap|sysconf|gpiod_\w+|i2c_smbus_\w+)",
        "isr": r"(_handler|_callback)$",
    },
    "arduino": {
        "includes": [r"Arduino\.h", r"wiring"],
        "driver_call": r"\b(digitalWrite|analogWrite|pinMode|Serial\w*\.)",
        "isr": r"(_isr|ISR)$",
    },
    "generic": {
        "includes": [],
        "driver_call": "",           # 无厂商模式，只靠通用形态与目录
        "isr": r"(_IRQHandler|_Handler|_isr)$",
    },
}

SOURCE_EXT = (".c", ".h", ".cpp", ".hpp", ".cc")
SKIP_DIRS = {".git", "build", "out", "node_modules", "graphify-out", ".vs", "Debug", "Release"}


def scan_includes(repo: str, limit: int = 4000) -> list:
    """收集 #include 行。只读文本，不解析代码。"""
    include_re = re.compile(r'^\s*#\s*include\s*[<"]([^>"]+)[>"]')
    found = []
    seen = 0
    for root, dirs, files in os.walk(repo):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        for name in files:
            if not name.endswith(SOURCE_EXT):
                continue
            seen += 1
            if seen > limit:
                return found
            try:
                with open(os.path.join(root, name), encoding="utf-8", errors="ignore") as fh:
                    for line in fh:
                        match = include_re.match(line)
                        if match:
                            found.append(match.group(1))
                        elif line.strip() and not line.lstrip().startswith(("#", "/", "*")):
                            break  # 越过头部就不再往下读
            except OSError:
                continue
    return found


def detect(repo: str) -> dict:
    includes = scan_includes(repo)
    joined = "\n".join(includes)
    scores = {}
    evidence = {}
    for name, preset in PRESETS.items():
        if not preset["includes"]:
            continue
        hits = []
        for pattern in preset["includes"]:
            found = re.findall(pattern, joined, re.I)
            if found:
                hits.append(pattern)
        if hits:
            scores[name] = len(hits)
            evidence[name] = hits

    if not scores:
        return {
            "platform": "generic",
            "confidence": "none",
            "evidence": [],
            "includes_scanned": len(includes),
            "note": (
                "未探测到已知平台，退到 generic —— 只用平台无关规则"
                "（寄存器写入的通用形态 + 驱动层目录）。仍然可用，但只调 SDK 封装、"
                "自己不碰寄存器的驱动层函数可能被漏掉。"
                "如需精确，在仓库根建 .code-impact.json 指定 platform 或自定义 driver_call。"
            ),
        }

    best = max(scores, key=lambda k: scores[k])
    return {
        "platform": best,
        "confidence": "high" if scores[best] >= 2 else "low",
        "evidence": evidence[best],
        "runner_up": sorted(scores, key=lambda k: -scores[k])[1:3],
        "includes_scanned": len(includes),
    }


def resolve(repo: str) -> dict:
    """探测 + 读取 .code-impact.json 覆盖，返回最终生效的规则集。"""
    detected = detect(repo)
    platform = detected["platform"]
    override_path = os.path.join(repo, ".code-impact.json")
    override = {}
    if os.path.isfile(override_path):
        try:
            with open(override_path, encoding="utf-8") as fh:
                override = json.load(fh) or {}
        except (OSError, json.JSONDecodeError) as exc:
            detected["override_error"] = f"{override_path} 无法解析：{exc}"

    if override.get("platform"):
        platform = override["platform"]
        detected["overridden_by"] = override_path

    preset = PRESETS.get(platform, PRESETS["generic"])
    return {
        "platform": platform,
        "detected": detected,
        "driver_call": override.get("driver_call", preset["driver_call"]),
        "driver_dirs": override.get("driver_dirs", DRIVER_DIRS),
        "isr": override.get("isr", preset["isr"]),
        "register_write": REGISTER_WRITE,
        "volatile_write": VOLATILE_WRITE,
        "macro_bitop": MACRO_BITOP,
        "available_presets": sorted(PRESETS),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    args = parser.parse_args()
    rules = resolve(os.path.abspath(args.repo))
    rules["ok"] = True
    rules["next_step"] = (
        "把 platform 与 detected.evidence 写进产出物 —— 平台探错会让 §1 的候选识别失准，"
        "读的人需要能核对。探测为 generic 且项目确实有驱动层时，建议在仓库根建 "
        ".code-impact.json 指定平台。"
    )
    emit(rules)


if __name__ == "__main__":
    main()
