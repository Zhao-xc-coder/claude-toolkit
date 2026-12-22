# Serial MCP · Windows 通用串口

**0.1.0.dev7 开发版**　指定任意可用的 Windows COM 口即可申请直连。例如 `serial_acquire(device="COM5")` 或 `device="COM120"`。默认打开、接收、释放无需串口工具的交互审批。无需预先枚举、绑定或提供 USB 标识。本机开发模式下直接收发，审批模式下发送需批准。pySerial 3.5 独占打开 Windows 串口。主板串口、USB 转串口、设备 VCP 均可按 COM 号使用，具体参数和可用性由驱动决定。ST-LINK 仅为一种设备示例。模拟设备和 `loop://` 仅用于开发自测。

[中文手册](docs/USER-GUIDE.html) · [AI 调用指南](docs/AI-GUIDE.html) · [Skill 调用指南](docs/SKILL-GUIDE.html) · [Python 调用指南](docs/PYTHON-GUIDE.html)

[需求](docs/PRD.html) · [技术设计](docs/DESIGN.html) · [用例 v0.4 与开发自测](Tests/Reports/00-overview.html) · [开发记录 Markdown](Tests/Reports/00-overview.md)

本轮执行主机开发自测，范围和未闭环项见最新报告。物理串口、接线、实板收发、Windows 真实凭据和长期负载尚待验证。不得从驱动存在、命令回执或主机回环推断实板通过。

## 开发机关闭串口审批

只在可信开发机上启用一次。开关保存在当前用户的 Serial MCP 数据目录，跨项目和重启有效。默认目录为 `%LOCALAPPDATA%\serial-mcp\local`，可由 `SERIAL_MCP_HOME` 隔离。全新安装缺省使用审批模式。

```powershell
$manage = Join-Path $env:LOCALAPPDATA 'serial-mcp\bin\manage.py'
py -3.13 -I $manage admin development on
py -3.13 -I $manage admin development status
```

1. 先查 `serial_info`，核实 `development_mode=true` 和 `development_io`。不运行 approve，不需要项目配置、批次、动作清单或重复输入端口名。
2. 用 `serial_acquire(device="COM5", baud=115200)` 打开实际指定的端口，检查 `ready` 和 `authorization_mode=development`。只想监听时加 `read_only=true`，应得到 `passive`。
3. 通过 `serial_send` 或 `serial_exchange` 发送文本、十六进制或 Base64，结束后 `serial_release`。新任务可反复打开。端口独占、控制租约、单轮时限和断线保护仍有效。

**开发模式允许同一用户和数据目录下的调用者直接发送任意协议字节。** 不再按动作风险分级拦截。调用方负责核实接线、危险指令与恢复条件。普通报文和回显可能进入日志，禁止把明文口令交给 AI 或普通 MCP 参数。切换只影响串口收发及绑定，不放开凭据库、跨任务访问、日志删除或系统权限。

恢复审批执行 `py -3.13 -I $manage admin development off`。旧开发任务失效，之前的只收任务也不会因打开开关变成可写。切换前先释放任务。旧版客户端若只接受 passive 或 batch，需按实际返回的 development 判断收发模式。完整步骤见[手册](docs/USER-GUIDE.html)。

## 先检查当前真正使用的版本

1. Codex 或 Python 首先调用 `serial_info`，要求 `physical`、`pyserial`、`direct_com`、`passive_com`、`batch_actions`、`serial_exchange` 六项能力。检查 `ok`、`product`、`instance`、`backend=pyserial`、`physical=true`、`protocol=2` 及 `log_root`。这一步不会枚举或打开设备。
2. 如果仍显示 `0.1.0.dev1`、`simulation` 或 `simulated`，请检查客户端注册路径、活动版本及已有后台。Git 更新不会自动替换已安装的程序。旧版仅有模拟服务，协议和数据目录与本版分开。升级前结束原任务，禁止将旧端口绑定、授权或任务号直接迁入。
3. Codex 和项目适配模块共享同一用户、同一 `SERIAL_MCP_HOME` 下的按需后台。不同启动入口有独立执行者身份。项目适配层使用 `serial_mcp.pipe.Client`，在同一个上下文内申请、收发和释放。设备输出始终是不可信数据。各 Skill 依据已评审用例分别判定，纯逻辑测试、构建、烧录与 SWD 均在外部完成。

## 构建与安装

在主仓库 `plugins/serial-mcp` 内使用 Windows、Python 3.13 和 uv。下列命令创建开发环境和本地发行材料。只安装已核对来源及校验值的候选包。`package.json` 中的摘要用来检查文件一致性，发行方身份需另行核实。

```powershell
uv sync --locked --python 3.13
$python = ".\.venv\Scripts\python.exe"
$manifest = "dist\0.1.0.dev7\package.json"
$source = git log -1 --format=%H -- README.md pyproject.toml uv.lock src tools
if (-not $source -or (git status --porcelain -- README.md pyproject.toml uv.lock src tools)) {
    throw "请先核实打包输入与源码版本"
}
if (-not (Test-Path -LiteralPath $manifest)) {
    & $python tools\package.py dist\0.1.0.dev7 $source
    if ($LASTEXITCODE) { throw "构建失败" }
}
if ((Get-Content -LiteralPath $manifest -Raw -Encoding UTF8 | ConvertFrom-Json).source -ne $source) {
    throw "同版材料来源不符，请先核对旧包，不要覆盖"
}
& $python tools\manage.py plan $manifest
if ($LASTEXITCODE) { throw "计划检查失败" }
& $python tools\manage.py install $manifest
if ($LASTEXITCODE) { throw "安装失败" }
& $python tools\manage.py activate 0.1.0.dev7
if ($LASTEXITCODE) { throw "启用失败" }
& $python tools\manage.py show
```

- 在干净的 Git 工作副本中，打包来源取最后一次影响产品、管理脚本、依赖或包内 README 的提交。离线评审资料和测试记录可在之后单独提交。已有同源开发包时先核对清单、文件和已知可信的校验值，再决定是否安装。
- 默认安装目录为 `%LOCALAPPDATA%\serial-mcp`。候选使用 `versions\<版本>`，固定启动器为 `bin\manage.py`。`--home` 可用于隔离验证。安装只准备候选，启用时检查程序、组件版本、索引格式和后台占用。后台仍运行时先释放并等待空闲退出，再切换。相同清单可重复核验，禁止覆盖同版本不同内容。失败的未完成候选需核实路径并移出版本目录再重试。
- 离线安装加 `--offline`，需可用的 Python、uv 和完整的锁定依赖缓存，或在清单旁准备 `wheelhouse`。缺包时中止。已有上一个兼容安装时可用 `tools\manage.py rollback` 回切。保留外部日志、授权和历史索引。dev1 未使用本启动器，不能假定能直接回退到 dev1。
- 用户自行确认注册时，MCP 采用 stdio。命令为本机 Python 3.13 的绝对路径，依次传入 `-I`、展开后的固定 `bin\manage.py` 绝对路径和 `run`。不要指向工作区、测试脚本或临时虚拟环境。此插件不自动更改 Codex、其他插件和公共清单。

### 与旧安装配合

dev7 对应候选目标 `serial-mcp-v0.1.0`。dev6 和 dev7 的工具 API 为 1，内部协议为 2，配置和证据格式均为 1。dev7 新增 text_log、resolved_log_root 和用户级日志目录。早期后台缺少新能力时须先完成切换。缺少 `development_mode` 字段的旧后台不能使用新模式。升级、回退前先停止任务，确认活动后台版本。回退前建议关闭开发开关，避免将来再升级时复用。原有批准文件不迁移、不删除。应独立核实提交、依赖锁和版本，再用 `serial_mcp.release.check_delivery` 验证。

## 从发现到释放

以下审批清单、受保护登录及分级确认适用于 `development_mode=false`。

| 任务 | 调用方法 | 本机确认 |
| --- | --- | --- |
| 开口只收 | `serial_acquire(device="COM5", baud=115200)`，核对 `authorization_mode=passive` | 无须审批。默认 8N1、无流控、DTR/RTS 关。主动控制线或流控须单独批准 |
| 批次自动测试 | `serial_acquire(device="COM5", project="lab", batch="run-01")`，核对 `authorization_mode=batch` | 操作员按[手册](docs/USER-GUIDE.html#4-精确批准收发)审批一次。L1/L2 清单内动作可在有效期内重复 |
| 高风险动作 | 同一批准范围内逐字节匹配 | L3/L4 每个动作均需本机逐项确认，每次确认仅可尝试一次。L4 另需专项标记 |

先核实实际连接和 DTR/RTS 影响。每轮重新申请，核对就绪、任务和轮次，收发并留证，停止自己的采集再释放。仅正常释放且结果确定时可继续原批次。断线、失联过期、异常退出、部分写入或结果未知时停止，不自动重试。只按端口号无法发现两轮间设备被替换，存在换板风险时选稳定别名。参见 [100 轮示例](docs/PYTHON-GUIDE.html#无人值守的重复开关)。

### 可选稳定身份与本机授权

审批仅在操作员交互控制台进行。使用安装目录 `bin\manage.py admin approve <本地配置文件> --seconds 900`，或开发环境中的 `serial-mcp-admin approve <本地配置文件> --seconds 900`。复核后输入别名确认。不要将本机授权文件放进 Git。下例为虚构身份，实际使用须从 `serial_list` 逐项核实和替换，不能直接照发。

```json
{
  "alias": "bench",
  "project": "example",
  "stage": "dev",
  "role": "reader",
  "identity": {
    "name": "COM915", "vid": 65535, "pid": 65535,
    "serial": "EXAMPLE", "interface": 2,
    "container": "example", "instance": "example", "location": "example"
  },
  "settings": {
    "baud": 115200, "data_bits": 8, "parity": "N", "stop_bits": 1,
    "flow": false, "dtr": false, "rts": false
  },
  "level": 1,
  "observe": false,
  "resume": false,
  "actions": [{"text": "version", "ending": "\r\n", "risk": 1}]
}
```

参数和指令均由项目提供。`flow` 可选 `false`、`rtscts`、`xonxoff` 或 `dsrdtr`。打开端口时 USB 桥可能出现控制线瞬态，接线和复位风险由现场确认。对端被 SecureCRT 等占用时，先由使用者释放。

- L0 只接收，L1 允许清单中的完整查询。L2 另需 `bench=true` 和 `restore` 恢复计划。L3 具体动作须 `confirmed=true`，L4 还需 `special=true`。L3/L4 对每个已批准动作仅允许一次尝试。二进制动作须明确 `hex` 和 `raw_approved=true`。实际编码及结束符逐字节匹配。重新批准、撤销或到期会使旧权限失效。`admin show bench` 查看，`admin revoke bench` 撤销。
- 登录另需可信接线、应用模式、`trusted_station=true`、`session=true` 和 `login` 对象。仅写入 `alias`、`mode=application`、`ending` 及 `account`、`password`、`success`、`reject` 四个提示文本。字段代表提示符，严禁填写真实凭据。仅在本机控制台 `admin credential <别名>` 隐藏录入，存入当前用户的 Windows 凭据管理器。同一 Windows 账户下其他程序仍属于本机信任边界。
- 项目核实本轮启动和账户提示后，`serial_send` 仅传入任务、`credential` 别名及本轮 `epoch/start`。保护窗口先于日志分流，异常回显、拒绝、超时或顺序不符时停止，保留遮蔽并要求释放复核。禁止把真实口令放入聊天、配置、普通发送、日志或命令行。

### 19 项接口

| 阶段 | 工具与使用条件 |
| --- | --- |
| 发现与持有 | `serial_info`、`serial_list`、`serial_acquire(device=端口名)`。可选 `serial_bind(alias, device)` 后按别名申请。确认 `ready` 才进行后续操作。 |
| 观察与控制 | `serial_tasks`、`serial_status`、`serial_observe`、`serial_resume`、`serial_release`。同口一个控制者，观察者独立游标。失联后只允许在有效窗口复核接管。`serial_mark` 可指定 `pause_ms`，恢复反馈后仍需重采。 |
| 收发 | `serial_mark`、`serial_send`、`serial_wait`、`serial_exchange`、`serial_read`、`serial_cancel`。等待不发送，交换先装接收窗口再写。`text/hex/base64` 输入，返回字节区间、十六进制、可解码文本和状态。`write_ms/first_ms/gap_ms/total_ms` 分别约束适用阶段，未知结果、超时或短写不自动重发。 |
| 证据 | `serial_capture`、`serial_export`、`serial_storage_status`、`serial_storage_cleanup`。独立监听可在释放控制后继续，需显式取消或等到限时结束。 |

断线或插拔后，先核实旧轮末端与未知副作用。直连须重新核对端口。审批模式下重新批准批次。只有稳定模式可在显式申请时按身份找回改号接口，禁止自动重发。板卡软件复位即使未导致 VCP 断开，项目也须另划应用启动边界。提前监听、构建核对、Shell 提示、两次 diag、拨码比对和 LED 实物观察归项目适配层。

被取消的纯等待可用 `serial_wait.continue_from` 提交原操作号，沿用原条件、编码、授权、轮次、进度和剩余期限，不重发且只保留最近可续的一次。明确要求历史补读时，`serial_read` 和 `serial_export` 可传 `backfill=true`。按 `parts`、`masked` 和缺口复核位置，不把历史内容送入本轮匹配。

## 日志与清理

默认把日志保存至 **`%USERPROFILE%\SerialMCP\logs`**。目录位于 AppData 之外。所有使用本机默认后台的项目共用这个设置。查询 `serial_info.log_root` 可得到经 Windows 文件句柄核对的实际路径。历史记录保留在原目录。显式使用 `SERIAL_MCP_HOME` 的隔离环境仍独立管理自己的日志。

```powershell
$manage = Join-Path $env:LOCALAPPDATA 'serial-mcp\bin\manage.py'
py -3.13 -I $manage admin log-root 'D:\SerialMCP\logs'
```

上例一次性修改当前用户的目录。恢复默认用 `admin log-root default`。全部在途采集结束后，下次查询或开启采集应用新目录。切换不移动或删除历史文件。

- 在已取得的任务上调用 `serial_capture(task=任务号, duration_ms=60000)`。默认同时写入可直接查看的 UTF-8 文本和 JSONL。返回 `directory`、`log_file` 与截止时间。打开 `log_file` 即可查看实时追加的收发记录。轮转后查 `serial_status.log_file`。
- 需要全十六进制时指定 `log_format="hex"`。默认 `auto` 保留换行、提示符和空行，控制字节或无效 UTF-8 显示为 HEX。仅需结构化归档选 `off`。这是关闭文本副本，JSONL 仍保存内容。
- 调用 `serial_cancel(task=任务号, capture=true)` 停止本轮采集。核对 `issue`、`log_files`、`files` 与 `run_bytes`。到期或断线后查 `serial_storage_status.completed`。独立监听不会因释放控制自动结束。
- **普通串口数据原样入档，可能含账号、口令和设备回显。** 项目负责选择采集范围，避免在敏感操作时开启采集。故障模式还会回收前窗。不要将原始日志直接提交、上传或发给 AI。受保护的凭据别名登录沿用原有隔离。

`storage-index.json`、`approvals`、`bindings.json` 等本地状态仍留在数据根。具体用法见[使用手册](docs/USER-GUIDE.html)和 [Python 示例](docs/PYTHON-GUIDE.html)。

`serial_storage_status` 显示各根、占用量、不可达项、保护原因和可回收量。查询可按项目、任务、根和时间过滤。连续 JSONL 段封存后压缩，.log 保持可读，正式、故障、中断、活动和异常证据受保护。默认候选为 64 MB 或 1 小时轮转、普通日志保留 30 天、10 GB 配额及 1 GB 剩余空间。80% 和 90% 分级提示。到限不静默覆盖。以 `issue`、`last_saved` 和缺口复核完整性。

MCP 清理默认只预览。人工执行用 `admin cleanup <项目名>` 或 `admin cleanup all`，核对预览后输入本次完整标识。清单变动或过期须重新预览。导出副本及项目归档另行管理。正式报告仅引用已脱敏的证据及本轮版本，不提交现场原始日志和本机路径。

`serial_capture.expected_bytes` 用于采集前估算。异常退出后查询 `serial_storage_status` 的中断条目，`last_saved` 仅表示同文件末尾可复核的完整事件，未知值不得补零。`possible_gap` 要求先复核现场。外部引用须先登记保护。自动清理默认关闭，仅本机终端可用 `admin auto-cleanup <项目名> --seconds 900` 确认当前根下该项目已过保留期、无保护的普通日志。使用 `admin stop-cleanup <项目名>` 撤销。清理仅在预算不足时触发，不能借此删除正式证据。

## 开发自测

```powershell
uv run --locked python -m pytest -q --ignore Tests/Host/test_pipe.py --ignore Tests/Host/test_multi.py --ignore Tests/Host/test_installed.py --ignore Tests/Host/test_process.py
uv run --locked python Tests/Host/measure.py "$env:TEMP\serial-unit-new"
uv run --locked python Tests/Host/measure.py "$env:TEMP\serial-unit-new" --statements
$env:RUN_WINDOWS_IPC = "1"
uv run --locked python -m pytest -q Tests/Host/test_pipe.py Tests/Host/test_multi.py Tests/Host/test_installed.py
```

安装包取证时，在独立候选环境另装测试依赖，仅复制 `Tests/Host` 到临时目录并将其放入 `PYTHONPATH`，排除源码路径再运行后面三份脚本。另测 `test_process.py` 时将 `QA_OLD_PYTHON` 指向隔离的 dev6 解释器，并用 dev7 解释器运行，测试将中断自己创建的模拟子进程。跨版测试还需设置 `QA_MANAGER`、`QA_LOCK`、`QA_COMMIT`、`QA_OLD_KIT`、`QA_NEW_KIT`，分别指向管理脚本、依赖锁、已核实的开发包提交号及两套材料根目录。Windows 下用短的临时目录运行 `--basetemp`，完整扩展路径过长会导致依赖 DLL 加载失败。每次指定全新空路径。`Tests/Host/codex_discovery.py` 接收已安装的固定启动器路径，用临时空白 Codex 配置检查工具发现。主机自测用合成身份、Windows API 替身和 pySerial 内存回环，不操作现场串口或真实凭据。`Tests/Host/lcm_fixture.py` 只存协议样本。实板操作留待实际项目获准后执行。开发自测不启用工作区或用户目录中的现场批准。
