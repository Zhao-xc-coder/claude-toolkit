# STM32 Programmer 0.1.0

适用于当前 Windows 开发机的 AFP-LCM V1.0、STM32H533VET6 和 STLINK-V3MINIE。使用 Application 预设、四线 SWD 和软件复位，目标板独立供电。运行时使用 Python 3.10 以上版本、现有 CMake / Ninja / Arm GCC 及 STM32CubeProgrammer CLI。无需安装额外 Python 库。

## v0.1.0 验证记录

2026-12-19 在 AFP-LCM V1.0 上完成一次 Application 实板下载、校验和软件复位。通过 SWD 观察到应用心跳递增。COM5 已打开，但未收到登录提示或回显，**Shell 验证未通过**。本版仅交付下述 LCM 烧录流程，通用设计稿中的完整功能和正式验收仍待后续完成。

[实板记录（Markdown）](docs/test/00-overview.md#10-实板烧录与串口验证) · [离线评审页](docs/test/00-overview.html#10-实板烧录与串口验证)

## 一条命令烧录

在 `5_AI_Github` 根目录打开 PowerShell，运行以下命令会**改写已连接开发板的 Flash**。请先确认只有预期的 LCM 板卡接入，关闭占用探针的调试会话。

```powershell
.\plugins\stm32-programmer\flash-lcm.cmd
```

脚本按现有两个仓库的相对位置定位 `6_lcm_app`，依次配置并构建 Application、比对 ELF 装载段与 BIN、枚举探针、核对芯片族与容量、写入一次并校验、请求软件复位。编译失败直接退出。未收到下载及校验成功证据时不会再发复位或自动重写。各阶段信息输出到本机终端。

只构建和核对文件可在命令后加 `--dry-run`。该选项不会访问 USB。若工程已迁移，请显式提供工程路径。

## 常用命令

在本工具目录执行，前三条分别为枚举、只读检查、离线构建。最后一条会实际烧录，请按本机情况替换目录。

```powershell
python .\stm32_programmer.py list
python .\stm32_programmer.py check
.\flash-lcm.cmd --dry-run
python .\stm32_programmer.py program --project "D:\工程\6_lcm_app"
```

- `--sn` 选择完整探针序列号，`--freq` 指定 SWD 请求频率，默认 8000 kHz。多台探针时需指定序列号。
- `--cli` 指定厂商可执行文件。默认检查 STM32_PRG_PATH、PATH 和常见安装目录。若 Codex 沙箱内出现 DEV_CONNECT_ERR 或 ARM GCC 的 DLL 重定位错误，可以在本机 PowerShell 使用同一命令。
- 选装命令行入口可在已有独立虚拟环境中执行 `python -m pip install .`。随后在工程目录使用 `stm32-programmer program`。直接调用脚本无需安装。
- 保留工程内已有的本机 Shell 账号配置。工具不打开 COM 端口。软件复位后可由 SecureCRT 独立检查 USART6，115200、8N1、无流控。

## 适用范围

仅支持从 0x08000000 起、512 KiB 以内的连续 LCM Application，按当前工程布局使用前部完整扇区。首版不识别其他 Bootloader、共享扇区或参数保留区。请勿在布局不同的设备上使用。0x478 与容量只能核对设备族，无法区分同型号板卡。一次只运行一个烧录任务，期间不要换板或在同一输出目录并发构建。

按 [ST 官方命令说明](https://dev.st.com/stm32cube-docs/prog/2.24.0/en/docs/markup/CubeProg_Command_Lines.html) 组织写入与校验。首版固定 120 秒的单次厂商进程等待上限，属于实现暂定值。超时或写入结果未知时保留现场并检查终端信息。当前不提供自动恢复、重试、完整配置系统或串口验证。

## 开发自测

在工具目录运行 `python -B test_programmer.py -v`。测试使用合成镜像和厂商进程替身，覆盖主流程顺序、只构建、目标不符、文件不符、校验异常和编译失败。实板只读识别与实际烧录分别留证，详见[测试总览](docs/test/00-overview.html)。
