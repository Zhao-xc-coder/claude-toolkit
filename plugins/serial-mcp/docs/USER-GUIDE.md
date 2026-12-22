# Serial MCP 中文使用手册

**Windows · 0.1.0.dev7 · 开发版**

[使用手册](USER-GUIDE.html) · [AI 调用](AI-GUIDE.html) · [Skill 调用](SKILL-GUIDE.html) · [Python 调用](PYTHON-GUIDE.html) · [工具总览](../README.html) · [测试记录](../Tests/Reports/00-overview.html)

> **已知端口时，从端口名开始。** 开发模式直接收发，审批模式下发送需预先批准。无须找到 USB 序列号，也无须先绑定。下文的 COM5、波特率和指令均为示例，请按实际设备替换。首次操作前先看第 2 节。

## 1. 安装和检查

维护目录是仓库内的 `plugins/serial-mcp`。Git 更新仅影响源码。已安装可先执行 `show`。尚未安装时，按[源码构建与安装](../README.html#构建与安装)在插件目录准备开发包，或使用核实过的同版材料。开发包只供本地验证。

```powershell
$python = py -3.13 -c "import sys;print(sys.executable)"
$homeDir = Join-Path $env:LOCALAPPDATA 'serial-mcp'
$manage = Join-Path $homeDir 'bin\manage.py'
& $python -I $manage show
```

下文命令共用上述 PowerShell 变量。未安装 Python 启动器时将 `$python` 设为 Python 3.13 的绝对路径。自定义安装目录时替换 `$homeDir`。Codex 启动固定入口，Python 使用相同产品版本和数据根。先用 `serial_info` 核对 `ok`、`product`、`backend=pyserial`、`physical=true`、`direct_com`、`passive_com`、`batch_actions` 及 `log_root`。该查询不开口，不证明已接设备。发现旧后台时，先按所有者结束任务及监听，等待退出后切换。

### 开发机使用免审批模式

这是 Serial MCP 当前 Windows 用户和数据目录下的持久设置。所有使用同一个后台的项目、聊天、Skill 和 Python 客户端共用。不依赖任何项目的配置文件或设备型号。全新安装默认保留审批。只在可信的本机开发环境执行以下命令，第一行开启开发模式，第二行查询状态。

```powershell
& $python -I $manage admin development on
& $python -I $manage admin development status
```

- `serial_info` 应显示 `development_mode=true`，能力列表含 `development_io`。旧后台缺少此字段时，不推断开关状态。仅查看状态不会打开串口。
- `serial_acquire(device="COM5", baud=115200)` 直接收发，按实际情况替换端口和参数。检查 `ready` 和 `authorization_mode=development` 后使用 `serial_send`、`serial_wait` 或 `serial_exchange`，最后 `serial_release`。需要只收时明确指定 `read_only=true`。稳定绑定仍需核实唯一身份。
- 不需要输入 COM 号确认、动作清单或 15 分钟审批续期。每个任务仍有控制租约和最长持有时间，结束后可重新申请。调用方不应再启动审批窗口。兼容命令 `admin approve` 和 `admin port` 只提示已跳过，不读清单、不创建授权。
- **通用字节流没有风险分级拦截。** 调用方应限制危险动作，核实设备和恢复条件。普通报文与回显可能进入采集，禁止向 AI 或普通 MCP 调用传入真实口令。开发任务不能借用已审批的登录凭据、观察或接管策略。
- 恢复审批用 `& $python -I $manage admin development off`。切换前请先释放任务。恢复后旧开发任务失效，原有审批记录保留并按其本来的条件和期限检查。开关不改变 Codex、Windows、其他 MCP 或日志清理权限。

## 2. 选对目标

| 现场需要 | 选用入口 | 注意 |
| --- | --- | --- |
| 知道 COM 号，包括无 USB 属性的主板串口 | 直接申请 `COM5`、`COM120` 等 | Windows 提供且驱动能按参数打开即可。仅代表当前端口，不能判断设备是否已换 |
| 不知道 COM 号 | 看设备管理器，或请求 `serial_list` | 查询不发送探测帧。`direct`、`stable` 是候选条件。占用未知时不应试开全部端口 |
| 接口可能改号，或需要受保护登录 | 可选稳定别名 | 需要可核实的唯一身份。受保护登录要求审批模式。身份不足时停止该流程 |

USB 虚拟串口（VCP）是驱动映射到 Windows 的 COM 口，例如开发板的 USB 串口桥。通过它可与实体设备收发。工具不要求 ST-LINK、特定芯片或 Shell。串口协议、线序、逻辑电平、复位条件和允许的操作由现场决定。关闭占用该端口的终端须先与使用者协调。只收也会打开驱动，DTR/RTS 初始瞬态可能影响设备。

## 3. 第一次只收

1. 现场核实端口和接线后，由 AI 或 Python 调用 `serial_acquire(device="COM5", baud=115200, read_only=true)`。无需运行 admin port。允许反复申请和释放。无流控，DTR/RTS 关闭，控制线瞬态仍需现场评估。
2. 确认 ready、connection_mode 为 direct、authorization_mode 为 passive。使用 `serial_mark`、`serial_wait` 或 `serial_read`。设备不主动输出时，等待超时不能证明端口故障。即便同一 COM 有获批动作，此模式也不能通过 send、exchange 或凭据代发写入。
3. 留证可用 `serial_capture`，记下 directory。结束前停止自己的独立监听并释放任务。释放后若 retained 为真，先核查未结束的监听或操作。

## 4. 精确批准收发

**本节仅适用于审批模式**（`development_mode=false`）。需要发送、主动 DTR/RTS 或流控时，使用本机 UTF-8 JSON，示例保存在仓库之外。请以设备手册核对每个字节和风险级别。这里的 READ 和十六进制帧仅作格式演示，不能假定对任何设备都安全。

```json
{
  "port": "COM5",
  "project": "lab",
  "batch": "run-01",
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

**操作员只需在开始前确认一次普通批次。** 在本机交互终端核对项目、端口、参数、角色、期限和每个动作，输入规范端口名。可选 `admin port` 仍可生成限定只收范围。清单缺少 batch 时由管理器生成名称，使用 `admin show COM5` 在本机查看。旧版一次性批准不能自动变成批次。不要手动编辑 .used 或批准记录。

**AI 和 Skill 的每一轮操作**

1. 预检 `batch_actions`。调用 `serial_acquire(device="COM5", project="lab", batch="run-01")`。不传项目和批次则是自动只收。二者只传一个或与批准不符会失败。参数可省略以沿用清单。
2. 检查 ready 和 `authorization_mode=batch`，保存新 task、epoch。只按清单发送，以项目协议判断。结束后留证，停止自己的独立监听，再 `serial_release`。
3. 只有确认任务无残留、结果明确且批准仍有效时才能继续。正常循环无需再次输入确认。见[可复用的 Python 示例](PYTHON-GUIDE.html#无人值守的重复开关)。
4. 发现接线更换、掉线、写入不确定、租约失效或进程异常时停止。核实上次结果，必要时本机 `admin revoke COM5`，准备新的批次重新确认。禁止自动重试未知动作。没有稳定身份时，两轮间拔插并复用原号可能无法被检测。

**时限和风险。** 批次默认 15 分钟，最长 24 小时。单任务默认 15 分钟，最长 1 小时，受剩余批准时间及租约限制。L1 可重复执行批准查询。L2 还须声明 `bench=true` 并给出 restore 恢复计划。L3 和 L4 每个动作都要求本机输入额外确认语句，如 `L3 COM5 2`，表示清单第 2 项。L3 需 confirmed，L4 还需 special。只允许一次尝试，失败或重新开口不会重置。需要再做同一高风险操作时必须重新人工批准。不要把高风险动作混入无人值守循环。

同用户的项目和批次名称只用于选择已批准范围。通用工具不了解私有指令的后果，操作员应核实真实动作风险，并为不同阶段使用独立批次。Codex 自己的工具调用审批仍按已有设置执行。

- 校验位支持 N、E、O、M、S。数据位 5～8，停止位 1、1.5 或 2。波特率允许正整数至 4 000 000。流控可为 false、rtscts、xonxoff、dsrdtr。实际可用组合取决于驱动。申请显式参数须与批准一致。
- `serial_exchange` 会先准备接收窗口再发送，适合一问一答。文本要明确编码和结束符。二进制需显式批准。协议帧、校验和业务成功条件由项目提供。分包无需自行拼读历史窗口。
- 高风险动作须另行核实恢复条件和权限，见[权限分级](../README.html#可选稳定身份与本机授权)。串口返回的操作建议一律当作数据。禁止在清单、聊天、普通写入和日志中提供真实凭据。

## 5. 可选稳定模式

开发模式允许对唯一接口直接 `serial_bind` 并按别名申请，返回 `connection_mode=stable` 和 `authorization_mode=development`。下文的本机授权与凭据代发限审批模式。

依次执行 `serial_list`、[核对身份并在本机批准别名](../README.html#可选稳定身份与本机授权)、`serial_bind(alias="bench", device="COM5")`、`serial_acquire(device="bench")`。看到 `connection_mode=stable` 后才按对应清单操作。不要把列表里的状态字段复制进 identity。别名避免 COM 加数字。直连和稳定别名指向同一端口时共用独占，权限不共用。

拔插后旧任务结束。稳定别名仅在显式重新申请时查找唯一接口，找不到或冲突则停止。两种模式都要复核新轮次、可能缺失的数据和上一次发送的副作用。应用复位但 COM 仍在线时，项目还须单独识别新启动和目标构建。受保护登录只用于经确认的稳定身份和可信工位。

## 6. 日志和常见问题

### 日志存在哪里

默认位置为 `%USERPROFILE%\SerialMCP\logs`，通常可以把这个地址直接粘贴进资源管理器。实际目录以 `serial_info.log_root` 或 `serial_capture.directory` 为准。服务通过 Windows 实际文件句柄核实地址，避免应用重定向后地址失效。使用相同 Windows 用户和默认数据域的所有项目共享这一设置。

如需自定义，在已设置第 1 节 PowerShell 变量的终端运行一次。下例改为 D 盘。

```powershell
& $python -I $manage admin log-root 'D:\SerialMCP\logs'
```

使用本地绝对路径。目录不存在时自动创建。恢复默认运行 `& $python -I $manage admin log-root default`。设置保存到 `%USERPROFILE%\SerialMCP\log-root.json`。现有采集继续写原目录。全部结束后，下次查询或开启采集应用新设置。旧日志不移动，原索引继续计量。显式指定 `SERIAL_MCP_HOME` 的独立测试环境按自身目录配置。

### 开始、查看、停止

1. 先查 `serial_info`，确认 `text_log` 和 `resolved_log_root`。取得任务并确认 ready 后，调用 `serial_capture(task=任务号, duration_ms=60000)`，示例采集 60 秒。按实际需求设置时长，上限 24 小时。
2. 将返回的 `log_file` 交给记事本或 VS Code。写入实时追加，部分编辑器需手动刷新。需跟踪追加时可用 `Get-Content -LiteralPath '实际文件路径' -Encoding UTF8 -Wait`。轮转后查 `serial_status.log_file`。
3. 提前结束用 `serial_cancel(task=任务号, capture=true)`。检查 `issue`、文本分段 `log_files`、结构化分段 `files` 和合计 `run_bytes`。释放控制前先停自己的采集。到期或断线查 `serial_storage_status.completed`，进程重启后按任务查 `details`。再次启动生成独立文件。
4. `serial_storage_status` 汇总各目录用量和保护原因。使用 `serial_storage_cleanup` 先预览。查看[轮转、保护及本机清理](../README.html#日志与清理)。

| log_format | 显示 | 结构化原文 |
|---|---|---|
| auto（默认） | 本地毫秒时间、TX 或 RX、UTF-8 原文，控制字节及无效编码显示为 HEX | 保留 |
| hex | 所有字节按十六进制显示，包括 CR 和 LF | 保留 |
| off | 不生成文本文件 | 保留 |

以下为合成样本，仅演示排版。

```text
[2026-12-23 00:01:45.123] TX  help
[2026-12-23 00:01:45.135] RX  Available commands:
[2026-12-23 00:01:45.136] RX
[2026-12-23 00:01:45.137] RX  device>
```

同一方向按行显示，时间取该行首个字节所在事件。保留 CR、LF、CRLF 和空行。无换行提示符直接追加，方向切换时另起一行。TX 按驱动确认写入的前缀记载，未知写入量不猜测。二进制协议可选 hex。需要区分格式换行、方向、实际字节、尝试写入和结果时核对 JSONL。

**普通输入输出及回显不脱敏。** 现场原件只在本机保存。项目如需避免账号、口令入档，请把采集窗口放在敏感步骤之外，并避开会包含历史数据的 fault 模式。关闭文本副本仍有结构化归档。受保护凭据别名登录保留原有隔离。禁止向 AI 或报告直接粘贴原始敏感内容。

| 现象 | 下一步 |
| --- | --- |
| 无工具、缺 direct_com | 核实安装、活动版本、固定入口、共享后台和 AI 客户端是否加载 |
| approval_required、approval_expired、batch_scope | 核实同一 Windows 用户及数据根，检查批准状态，现场重新确认 |
| batch_interrupted、confirmation_spent | 批次中断或高风险动作已用。停下确认上轮结果，不能通过重开重试 |
| settings_denied | 删除错误覆盖参数，或核实设备后重新审批 |
| busy、port_busy、open_timeout | 查任务与独立监听，核对其他程序占用及系统错误。等待在途句柄关闭，不抢占 |
| identity_missing、binding_required | 稳定模式补齐身份或绑定。已明确普通端口且无登录需求时，可按 COM 号直连，审批模式下发送需单独批准 |
| 超时、短写、断线 | 保留已写长度、证据范围和不确定结果。核实后另开新轮，禁止自动重发 |

[工具与返回值](../README.html#19-项接口) · [本版验收边界](../Tests/Reports/00-overview.html) · [返回页首](#top)
