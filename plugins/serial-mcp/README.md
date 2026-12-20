# Serial MCP · Windows 主机开发版

**0.1.0.dev1** 对应目标产品 v0.1.0。[需求](docs/PRD.html)、[技术设计](docs/DESIGN.html)与[测试总览](Tests/Reports/00-overview.html)可离线查阅。用例集 v0.2 已评审通过，产品验收和候选参数冻结另行记录。

本版在当前用户下运行。仅提供 `SIM-A`、`SIM-B` 两个内存设备。没有真实端口枚举、硬件写入、凭据读取、编译、下载或修改 Codex 配置的路径。所有示例输入都是公开样本。请勿传入真实账号、口令或业务数据。

## 启动与验证

在本目录使用 Windows、Python 3.13 和 uv。`uv sync --locked --python 3.13` 创建项目虚拟环境。已有依赖缓存时可加 `--offline`。开发包用 `uv build --wheel --no-build-isolation` 构建。需要使用独立安装环境时，可用 uv 将 Wheel 装入另一个专用虚拟环境。不要覆盖已有版本。

- MCP stdio 使用 `.venv\Scripts\python.exe -m serial_mcp`，也可用环境里的 `serial-mcp.exe`。前端只在标准流上处理 MCP 消息。后台按需启动，同一 Windows 用户、同一本机目录共享用户级命名管道。不同入口拥有不同会话。退出前显式释放控制权。
- Python 入口使用 `serial_mcp.pipe.Client`。工具名可用完整形式，参数和状态码与 MCP 共用。应先查 `serial_info` 核对能力，再检查每次调用的 `ok` 和 `code`。`ok` 只说明对应通信或管理操作完成，协议期望和测试结论由调用方判断。
- 后台约每 10 秒收到保活，默认 5 分钟空闲退出。测试可在启动进程前设置 `SERIAL_MCP_IDLE_MS` 缩短空闲时间。这些数值仅供模拟，正式值待实测。进程意外中断时按未完成处理，禁止自动重发。

```python
from serial_mcp.pipe import Client

with Client() as client:
    info = client.call("serial_info", require=["simulated", "serial_exchange"])
    if not info["ok"] or info["backend"] != "simulation":
        raise RuntimeError("需要模拟服务")
    lease = client.call("serial_acquire", device="SIM-A")
    if not lease["ok"]:
        raise RuntimeError(lease["code"])
    try:
        reply = client.call("serial_exchange", task=lease["task"], data="PING",
                            match={"kind": "line", "value": "PONG"})
        print(reply["code"], reply.get("hex"))
    finally:
        print(client.call("serial_release", task=lease["task"])["code"])
```

成功样本返回 `504f4e470d0a`。`SPLIT` 返回一行 OK 和后续 NEXT，`PART` 仅返回 HE，`SILENT` 无响应，`FAIL` 返回一行 ERR ARGS。二进制向量为 `00 55 AA 00 FF 7E 00`。发送只接受样本白名单。`serial_wait` 可从本轮标记等待，`serial_read` 用于复核已有数据。区间包含起点、不含终点。写入结果不明或应答丢失后禁止用原轮次继续配对。核实后重新申请。

## 数据在哪里

默认根为 `%LOCALAPPDATA%\serial-mcp\simulation`。通过进程环境变量 `SERIAL_MCP_HOME` 可选择隔离的本地绝对目录。测试使用独立临时根。不要放到源码、同步盘或共享目录。后台在受管根的 `logs` 存 JSONL 分段，`exports` 存主动导出的片段。`bindings.json` 和 `storage-index.json` 是本机状态，均不进 Git。

`serial_capture` 返回目录、轮次、起点和期限。`serial_storage_status` 显示当前及历史根、已知字节数、保护和可回收量、不可达位置及近期封存记录。`serial_storage_cleanup` 默认仅预览，运行端禁用实际删除。正式、异常、活动或有疑问的证据先保留。导出副本单独管理，不计入普通日志回收量。仅在核实不再需要、监听已结束并备份保留项后处理专用模拟目录。

## 开发自测

在插件根执行以下命令。跨进程检查需同一 Windows 用户的命名管道权限，默认跳过。测试只操作 pytest 的临时目录和模拟器。覆盖文件请选择本轮新目录，避免覆盖已交接的证据。

```powershell
uv run --locked python -m pytest -q --ignore Tests/Host/test_pipe.py
uv run --locked python Tests/Host/measure.py "$env:TEMP\serial-unit-new"
$env:RUN_WINDOWS_IPC = "1"
uv run --locked python -m pytest -q Tests/Host/test_pipe.py
```

`Tests/Host/lcm_fixture.py` 是协议反例与候选参数的主机夹具，实际适配层归 LCM 项目。`Tests/Evidence` 只保留筛选后的开发自测证据。当前尚缺物理驱动、受信授权与凭据集成、生产日志调度、正式版本管理与跨版本验证。此开发包不作为现场或正式发布包使用。
