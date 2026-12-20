# Serial MCP · Windows 通用串口

**0.1.0.dev2 开发版** 默认使用 pySerial 3.5 枚举和独占打开 Windows COM 口，支持文本、二进制、连续监听与受控发送。ST-LINK 的 USB 虚拟串口（VCP）属于真实设备通信路径。`loop://` 和模拟设备只供 `Tests/Host` 自测，产品没有模拟开关，安装包不带测试设备。

[需求](docs/PRD.html) · [技术设计](docs/DESIGN.html) · [用例 v0.2 与开发自测](Tests/Reports/00-overview.html) · [开发记录 Markdown](Tests/Reports/00-overview.md)

当前完成主机自测。物理串口、接线、实板收发、Windows 真实凭据和长期负载尚待验证。不得从驱动存在、命令回执或主机回环推断实板通过。

## 先检查当前真正使用的版本

1. Codex 或 Python 首先调用 `serial_info`，要求 `physical`、`pyserial`、`serial_exchange` 三项能力。检查 `ok`、`product`、`instance`、`backend=pyserial`、`physical=true`、`protocol=2` 及 `log_root`。这一步不会枚举或打开设备。
2. 如果仍显示 `0.1.0.dev1`、`simulation` 或 `simulated`，请检查客户端注册路径、活动版本及已有后台。Git 更新不会自动替换已安装的程序。旧版仅有模拟服务，协议和数据目录与本版分开。升级前结束原任务，禁止将旧端口绑定、授权或任务号直接迁入。
3. Codex 和项目适配模块共享同一用户、同一 `SERIAL_MCP_HOME` 下的按需后台。不同启动入口有独立执行者身份。项目适配层使用 `serial_mcp.pipe.Client`，在同一个上下文内申请、收发和释放。设备输出始终是不可信数据。各 Skill 依据已评审用例分别判定，纯逻辑测试、构建、烧录与 SWD 均在外部完成。

## 构建与安装

在主仓库 `plugins/serial-mcp` 内使用 Windows、Python 3.13 和 uv。下列命令创建开发环境和本地发行材料。只安装已核对来源及校验值的候选包。`package.json` 中的摘要用来检查文件一致性，发行方身份需另行核实。

```powershell
uv sync --locked --python 3.13
$python = ".\.venv\Scripts\python.exe"
& $python tools\package.py dist\0.1.0.dev2 (git rev-parse HEAD)
$manifest = "dist\0.1.0.dev2\package.json"
& $python tools\manage.py plan $manifest
& $python tools\manage.py install $manifest
& $python tools\manage.py activate 0.1.0.dev2
& $python tools\manage.py show
```

- 默认安装目录为 `%LOCALAPPDATA%\serial-mcp`。候选使用 `versions\<版本>`，固定启动器为 `bin\manage.py`。`--home` 可用于隔离验证。安装只准备候选，启用时检查程序、组件版本、索引格式和后台占用。后台仍运行时先释放并等待空闲退出，再切换。相同清单可重复核验，禁止覆盖同版本不同内容。失败的未完成候选需核实路径并移出版本目录再重试。
- 离线安装加 `--offline`，需可用的 Python、uv 和完整的锁定依赖缓存，或在清单旁准备 `wheelhouse`。缺包时中止。已有上一个兼容安装时可用 `tools\manage.py rollback` 回切。保留外部日志、授权和历史索引。dev1 未使用本启动器，不能假定能直接回退到 dev1。
- 用户自行确认注册时，MCP 采用 stdio。命令为本机 Python 3.13 的绝对路径，依次传入 `-I`、展开后的固定 `bin\manage.py` 绝对路径和 `run`。不要指向工作区、测试脚本或临时虚拟环境。此插件不自动更改 Codex、其他插件和公共清单。

## 从发现到释放

`serial_list` 只读枚举，不试发。核对真实线序、设备和接口后才授权。Windows 端口名可能变化。绑定依据 VID、PID、序列号及接口号，另核实记录中的实例和容器。标识缺失、重复或矛盾时暂停，不能只凭位置或旧 COM 号猜测。无法稳定识别的普通串口在本版可见但不会自动开口。

### 本机授权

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
| 发现与持有 | `serial_info`、`serial_list`、`serial_bind(alias, device)`、`serial_acquire(device=别名)`。绑定使用当前端口名，申请按已批准身份重新解析。确认 `ready` 才进行后续操作。 |
| 观察与控制 | `serial_tasks`、`serial_status`、`serial_observe`、`serial_resume`、`serial_release`。同口一个控制者，观察者独立游标。失联后只允许在有效窗口复核接管。`serial_mark` 可指定 `pause_ms`，恢复反馈后仍需重采。 |
| 收发 | `serial_mark`、`serial_send`、`serial_wait`、`serial_exchange`、`serial_read`、`serial_cancel`。等待不发送，交换先装接收窗口再写。`text/hex/base64` 输入，返回字节区间、十六进制、可解码文本和状态。`write_ms/first_ms/gap_ms/total_ms` 分别约束适用阶段，未知结果、超时或短写不自动重发。 |
| 证据 | `serial_capture`、`serial_export`、`serial_storage_status`、`serial_storage_cleanup`。独立监听可在释放控制后继续，需显式取消或等到限时结束。 |

断线或插拔后，先核实旧轮末端与未知副作用。重新发现并申请产生新任务及轮次，同一接口改号可重新匹配，禁止自动重发。板卡软件复位即使未导致 VCP 断开，项目也须另划应用启动边界。提前监听、构建核对、Shell 提示、两次 diag、拨码比对和 LED 实物观察归项目适配层。

## 日志与清理

`serial_info.log_root` 和 `serial_capture.directory` 显示实际目录。默认数据根为 `%LOCALAPPDATA%\serial-mcp\local`，可在启动前用 `SERIAL_MCP_HOME` 指定本机独立绝对目录。`logs` 存分段，`exports` 存人工导出，`approvals`、`bindings.json` 和 `storage-index.json` 为本机状态。`admin log-root <已存在目录>` 在下次冷启动生效并保留旧索引。

`serial_storage_status` 显示各根、占用量、不可达项、保护原因和可回收量。查询可按项目、任务、根和时间过滤。普通段封存后压缩，正式、故障、中断、活动和异常证据受保护。默认候选为 64 MB 或 1 小时轮转、普通日志保留 30 天、10 GB 配额及 1 GB 剩余空间。80% 和 90% 分级提示。到限不静默覆盖。以 `issue`、`last_saved` 和缺口复核完整性。

MCP 清理默认只预览。人工执行用 `admin cleanup <项目名>` 或 `admin cleanup all`，核对预览后输入本次完整标识。清单变动或过期须重新预览。导出副本及项目归档另行管理。正式报告仅引用已脱敏的证据及本轮版本，不提交现场原始日志和本机路径。

## 开发自测

```powershell
uv run --locked python -m pytest -q --ignore Tests/Host/test_pipe.py --ignore Tests/Host/test_multi.py --ignore Tests/Host/test_installed.py
uv run --locked python Tests/Host/measure.py "$env:TEMP\serial-unit-new"
$env:RUN_WINDOWS_IPC = "1"
uv run --locked python -m pytest -q Tests/Host/test_pipe.py Tests/Host/test_multi.py Tests/Host/test_installed.py
```

安装包取证时，在独立候选环境另装测试依赖，仅复制 `Tests/Host` 到临时目录并将其放入 `PYTHONPATH`，排除源码路径再运行后面三份脚本。`Tests/Host/codex_discovery.py` 接收已安装的固定启动器路径，用临时空白 Codex 配置检查工具发现。主机自测用合成身份、Windows API 替身和 pySerial 内存回环，不操作现场串口或真实凭据。`Tests/Host/lcm_fixture.py` 只存协议样本。实板操作须另获用户确认。
