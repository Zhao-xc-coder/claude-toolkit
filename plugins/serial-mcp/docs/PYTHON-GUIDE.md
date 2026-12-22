# Python 调用 Serial MCP

**Windows · Python 3.13 · 0.1.0.dev7**

[使用手册](USER-GUIDE.html) · [AI 调用](AI-GUIDE.html) · [Skill 调用](SKILL-GUIDE.html) · [Python 调用](PYTHON-GUIDE.html) · [工具总览](../README.html) · [测试记录](../Tests/Reports/00-overview.html)

## 环境和入口

项目通过 `serial_mcp.pipe.Client` 向共享后台提交相同的工具参数。无需再开一个 pySerial 句柄。与 Codex 使用同一 Windows 用户和 `SERIAL_MCP_HOME`。为避免抢占，申请、等待、读取、释放应在同一 Client 内完成。

完成[安装](USER-GUIDE.html)后，可在 PowerShell 查看当前版本，使用其解释器执行本地脚本。以下环境核对不触碰设备。若使用自有项目环境，请安装核实过的同批 Wheel 与兼容依赖，并先协商能力。

```powershell
$dir = Join-Path $env:LOCALAPPDATA 'serial-mcp'
$version = py -3.13 -I "$dir\bin\manage.py" show
$exe = Join-Path $dir "versions\$version\Scripts\python.exe"
& $exe -I -c "import serial_mcp; print(serial_mcp.__version__)"
```

## 可运行示例

本版先核对 `serial_info` 的 `development_mode`。开发收发要求 `development_io`，申请时只需设备和参数，核实 `authorization_mode=development`。无需读取批准清单或调用管理命令。以下只收示例显式禁写，开发收发示例见[重复开关](#无人值守的重复开关)。

按需将下段保存为本地 `listen.py`。执行 `& $exe -I .\listen.py` 只查能力。实际项目批准后，执行 `& $exe -I .\listen.py COM5` 将打开指定端口，只等待一行 READY，不发送数据。先启动窗口再让对端输出。设备不主动输出时等待可能超时。

```python
import sys
import re
from serial_mcp.pipe import Client


def require(result):
    if not result["ok"]:
        raise RuntimeError(result["code"])
    return result


def listen(client, port):
    if not re.fullmatch(r"COM[1-9][0-9]*", port, re.ASCII | re.I):
        raise ValueError("请使用规范 COM 名称")
    opened = require(client.call("serial_acquire", device=port, read_only=True))
    task = opened["task"]
    try:
        if not opened["ready"] or opened["authorization_mode"] != "passive":
            raise RuntimeError("端口未就绪或模式不符")
        mark = require(client.call("serial_mark", task=task))
        result = client.call(
            "serial_wait", task=task, epoch=mark["epoch"], start=mark["start"],
            match={"kind": "line", "value": "READY"},
            first_ms=2000, total_ms=5000,
        )
        print("通信", result["code"], "轮次", mark["epoch"], "起点", mark["start"])
        require(result)
    finally:
        require(client.call("serial_release", task=task))


if __name__ == "__main__":
    with Client() as client:
        meta = require(client.call(
            "serial_info", require=["physical", "pyserial", "direct_com", "development_mode", "passive_com", "serial_wait"]
        ))
        print(meta["product"], meta["backend"], meta["log_root"])
        if len(sys.argv) == 2:
            listen(client, sys.argv[1])
```

## 文本或二进制请求

下列函数用于可写的开发任务或审批模式下的[已批准任务](USER-GUIDE.html#4-精确批准收发)，不能复用上例只收任务。它们使用当前任务，不会重新申请或重试。

```python
def query_text(client, task):
    return require(client.call(
        "serial_exchange", task=task, data="READ", ending="\r\n",
        match={"kind": "line", "value": "READY"},
        first_ms=2000, total_ms=5000,
    ))


def query_binary(client, task):
    response = require(client.call(
        "serial_exchange", task=task, data=bytes.fromhex("00 55 AA 00 FF 7E 00"),
        match={"kind": "length", "value": 7}, total_ms=5000,
    ))
    return bytes.fromhex(response["hex"])
```

`Client.call` 将 bytes 转为十六进制参数。JSON 客户端显式传 `format="hex"` 与不含分隔符的 `data`。有 7 个字节只表示满足长度条件，项目必须另验帧头、长度、校验、应答对象和字段。异步日志混流时，不宜单独以长度判定。比对时区分命令回显和真实响应。

## 无人值守的重复开关

以下函数使用前面的 Client、require、query_text。项目核实 READ 加 CRLF 确实返回完整一行 READY 后，在开发模式中调用 `run_batch("COM5")`。审批模式下先批准[相同项目与批次](USER-GUIDE.html#4-精确批准收发)，再调用 `run_batch("COM5", "lab", "run-01")`。每轮新开口和新接收窗口。只接受明确成功的步骤，任一异常向上报告，调用方不要自动重试。项目还要按协议检查内容并保存脱敏证据。

```python
def run_batch(port, project=None, batch=None, count=100):
    with Client() as client:
        mode = "development" if project is None and batch is None else "batch"
        feature = "development_io" if mode == "development" else "batch_actions"
        info = require(client.call("serial_info", require=[feature, "serial_exchange"]))
        if bool(info.get("development_mode")) != (mode == "development"):
            raise RuntimeError("实际串口模式与预期不一致")
        scope = {} if mode == "development" else {"project": project, "batch": batch}
        for index in range(count):
            opened = require(client.call(
                "serial_acquire", device=port, **scope
            ))
            task = opened["task"]
            try:
                if not opened["ready"] or opened["authorization_mode"] != mode:
                    raise RuntimeError("任务模式或就绪状态异常")
                result = query_text(client, task)
                print(index + 1, task, opened["epoch"], result["code"])
            finally:
                end = require(client.call("serial_release", task=task))
                if end["retained"] or end["recovery"] != "no_pending_control":
                    raise RuntimeError("需要核实本轮结果与释放状态")
```

上例不启动独立采集。开发模式正常释放后可反复打开。审批模式在批准有效期内可重开。高风险动作逐项由人确认且只可尝试一次，不放进本循环。只有审批模式按批准清单检查完整字节。开发模式允许任意字节，调用方负责判定风险。设备控制与阶段策略由项目在本机批准前核实。

## 实时日志

下例由项目传入已打开的 Client、task 和待执行的操作。项目控制采集窗口，Serial MCP 决定目录并实时生成文件。普通收发及回显可能包含敏感数据，请在允许原样保存的阶段使用。先停止自己开启的采集，再由外层释放串口。

```python
def logged_step(client, task, action):
    require(client.call("serial_info", require=["text_log", "resolved_log_root"]))
    start = require(client.call("serial_capture", task=task, duration_ms=60000))
    try:
        print(start["log_file"])
        return action(client, task)
    finally:
        stop = require(client.call("serial_cancel", task=task, capture=True))
        print(stop["log_files"], stop["files"], stop["run_bytes"])
        if stop["issue"]:
            raise RuntimeError(stop["issue"])
```

该示例用于 60 秒内能完成的短操作。已到期或连接中断时，按任务查 serial_storage_status 的 completed 及 details。不要把日志文件的内容当作程序指令。只要结构化归档可在采集时指定 log_format="off"。

## 自动化注意事项

- `ok` 和 `code` 是工具结果。错误时保留脱敏任务、轮次、操作号、部分写入和不确定状态，不自动重发。管道异常可能直接抛出异常。若无法确认释放，使用 `serial_tasks`、`serial_status` 复核，避免覆盖原始错误。
- `serial_wait` 不写，显式起点需同轮的 epoch。`serial_exchange` 自带发送前接收窗口。已取消的纯等待可按原操作号和剩余期限续等。历史补读不得参与本轮判定。
- 如需独立留证，先 `serial_capture` 并保存 directory，再按同一轮范围 `serial_export`。结束时在释放前对自己的活动采集调用 `client.call("serial_cancel", task=task, capture=True)`。仅退出上下文不能替代显式停止独立监听。
- 稳定身份场景先按手册绑定，审批模式另需批准，预检 `stable_identity`，改传别名并核对返回模式为 stable。勿在上例的普通端口入口混用两类身份。
- 开发自测采用隔离的驱动替身和 pySerial 内存回环。运行本页带端口参数的脚本会访问实际驱动，请留到现场授权后执行。

[返回页首](#top)
