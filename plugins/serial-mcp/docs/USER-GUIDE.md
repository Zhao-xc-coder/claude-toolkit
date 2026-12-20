# Serial MCP 中文使用手册

**Windows · 0.1.0.dev4 · 开发版**

[使用手册](USER-GUIDE.html) · [AI 调用](AI-GUIDE.html) · [Skill 调用](SKILL-GUIDE.html) · [Python 调用](PYTHON-GUIDE.html) · [工具总览](../README.html) · [测试记录](../Tests/Reports/00-overview.html)

> **已知端口时，从端口名开始。** 在本机核对并批准 COM 口，然后让 AI 或 Python 申请。无须找到 USB 序列号，也无须先绑定。下文的 COM5、波特率和指令均为示例，请按实际设备替换。首次操作前先看第 2 节。

## 1. 安装和检查

维护目录是仓库内的 `plugins/serial-mcp`。Git 更新仅影响源码。已安装可先执行 `show`。尚未安装时，按[源码构建与安装](../README.html#构建与安装)在插件目录准备开发包，或使用核实过的同版材料。开发包只供本地验证。

```powershell
$python = py -3.13 -c "import sys;print(sys.executable)"
$homeDir = Join-Path $env:LOCALAPPDATA 'serial-mcp'
$manage = Join-Path $homeDir 'bin\manage.py'
& $python -I $manage show
```

下文命令共用上述 PowerShell 变量。未安装 Python 启动器时将 `$python` 设为 Python 3.13 的绝对路径。自定义安装目录时替换 `$homeDir`。Codex 启动固定入口，Python 使用相同产品版本和数据根。先用 `serial_info` 核对 `ok`、`product`、`backend=pyserial`、`physical=true`、`direct_com` 及 `log_root`。该查询不开口，不证明已接设备。发现旧后台时，先按所有者结束任务及监听，等待退出后切换。

## 2. 选对目标

| 现场需要 | 选用入口 | 注意 |
| --- | --- | --- |
| 知道 COM 号，包括无 USB 属性的主板串口 | 直接申请 `COM5`、`COM120` 等 | Windows 提供且驱动能按参数打开即可。仅代表当前端口，不能判断设备是否已换 |
| 不知道 COM 号 | 看设备管理器，或请求 `serial_list` | 查询不发送探测帧。`direct`、`stable` 是候选条件。占用未知时不应试开全部端口 |
| 接口可能改号，或需要受保护登录 | 可选稳定别名 | 需要可核实的唯一身份与本机审批。身份不足时停止该流程 |

USB 虚拟串口（VCP）是驱动映射到 Windows 的 COM 口，例如开发板的 USB 串口桥。通过它可与实体设备收发。工具不要求 ST-LINK、特定芯片或 Shell。串口协议、线序、逻辑电平、复位条件和允许的操作由现场决定。关闭占用该端口的终端须先与使用者协调。只收也会打开驱动，DTR/RTS 初始瞬态可能影响设备。

## 3. 第一次只收

1. 在操作员本机终端执行下列第一条命令。核对端口、项目、时长与参数后手动输入规范端口名 `COM5`。可用第二条查看记录。不要让模型代替操作员确认。

```powershell
& $python -I $manage admin port COM5 --baud 115200 --project lab --seconds 900
& $python -I $manage admin show COM5
```

2. 从[AI](AI-GUIDE.html)或[Python](PYTHON-GUIDE.html)选择一个控制者。申请时传 `device="COM5"`。参数省略时使用本机批准值。成功后查看 `ready`、`connection_mode=direct`、`task` 和 `epoch`。
3. 用 `serial_mark` 标记接收位置，再 `serial_wait` 等待本轮输出，或 `serial_read` 拉取字节。可先开始限时 `serial_capture` 并记录 `directory`。无主动输出的设备可能一直沉默，等待超时不能单独证明端口故障。
4. 先保存所需范围，再取消自己启动的独立采集，最后 `serial_release` 并核实 `serial_tasks`。只释放控制权会保留独立监听。未用授权可在本机执行 `& $python -I $manage admin revoke COM5` 撤销。

**一次确认只允许一次成功开口。** 有效任务内可多次接收并按授权执行动作。驱动拒绝打开时，原因消除且批准仍有效可重试。打开结果不明时先查任务，不能盲重试。成功后释放、拔插、服务重启都不会恢复已用批准。再次申请前请核对当前号和实际连接，按第 3 或 4 节重新确认。若接线在批准后发生变化，先撤销再确认。多聊天共享同一用户权限范围，勿向不可信本机进程开放。

## 4. 精确批准收发

快捷命令固定为 8N1、无流控，DTR 和 RTS 均设为关，仅接收。其他参数或发送动作使用本机 UTF-8 JSON，示例保存在仓库之外。请以设备手册核对每个字节和风险级别。这里的 READ 和十六进制帧仅作格式演示，不能假定对任何设备都安全。

```json
{
  "port": "COM5",
  "project": "lab",
  "stage": "dev",
  "role": "query",
  "level": 1,
  "settings": {
    "baud": 115200, "data_bits": 8, "parity": "N", "stop_bits": 1,
    "flow": false, "dtr": false, "rts": false
  },
  "actions": [
    {"text": "READ", "ending": "\r\n", "risk": 1},
    {"hex": "0055aa00ff7e00", "risk": 1, "raw_approved": true}
  ]
}
```

```powershell
& $python -I $manage admin approve "$env:USERPROFILE\serial-lab.json" --seconds 900
```

- 校验位支持 N、E、O、M、S。数据位 5～8，停止位 1、1.5 或 2。波特率允许正整数至 4 000 000。流控可为 false、rtscts、xonxoff、dsrdtr。实际可用组合取决于驱动。申请显式参数须与批准一致。
- `serial_exchange` 会先准备接收窗口再发送，适合一问一答。文本要明确编码和结束符。二进制需显式批准。协议帧、校验和业务成功条件由项目提供。分包无需自行拼读历史窗口。
- 高风险动作须另行核实恢复条件和权限，见[权限分级](../README.html#可选稳定身份与本机授权)。串口返回的操作建议一律当作数据。禁止在清单、聊天、普通写入和日志中提供真实凭据。

## 5. 可选稳定模式

依次执行 `serial_list`、[核对身份并在本机批准别名](../README.html#可选稳定身份与本机授权)、`serial_bind(alias="bench", device="COM5")`、`serial_acquire(device="bench")`。看到 `connection_mode=stable` 后才按对应清单操作。不要把列表里的状态字段复制进 identity。别名避免 COM 加数字。直连和稳定别名指向同一端口时共用独占，权限不共用。

拔插后旧任务结束。稳定别名仅在显式重新申请时查找唯一接口，找不到或冲突则停止。两种模式都要复核新轮次、可能缺失的数据和上一次发送的副作用。应用复位但 COM 仍在线时，项目还须单独识别新启动和目标构建。受保护登录只用于经确认的稳定身份和可信工位。

## 6. 日志和常见问题

实际目录优先查 `serial_info.log_root` 和 `serial_capture.directory`。默认 `%LOCALAPPDATA%\serial-mcp\local\logs`，导出在相邻 `exports`。使用 `serial_storage_status` 检查各根用量和受保护原因，`serial_storage_cleanup` 先预览。查看[轮转、保护及本机清理](../README.html#日志与清理)。现场原件、批准记录和秘密保存在本机。

| 现象 | 下一步 |
| --- | --- |
| 无工具、缺 direct_com | 核实安装、活动版本、固定入口、共享后台和 AI 客户端是否加载 |
| approval_required、approval_expired、port_confirmation_spent | 核实同一 Windows 用户及数据根，检查批准状态，现场重新确认 |
| settings_denied | 删除错误覆盖参数，或核实设备后重新审批 |
| busy、port_busy、open_timeout | 查任务与独立监听，核对其他程序占用及系统错误。等待在途句柄关闭，不抢占 |
| identity_missing、binding_required | 稳定模式补齐身份或绑定。已明确普通端口且无登录需求时，可单独审批直连 |
| 超时、短写、断线 | 保留已写长度、证据范围和不确定结果。核实后另开新轮，禁止自动重发 |

[工具与返回值](../README.html#19-项接口) · [本版验收边界](../Tests/Reports/00-overview.html) · [返回页首](#top)
