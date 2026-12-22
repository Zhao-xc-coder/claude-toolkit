"""MCP 与 Python 共用工具清单。契约独立于串口后端，不将声明当作授权。"""

from collections import Counter

from . import __version__

# 名称是兼容性边界。未启用的功能在 info 中单列，不能靠只注册名字表示支持。
TOOLS = {
    "info": ("查询版本和缺少的能力", "", "require"),
    "list": ("查询设备，不打开端口", "", "vid pid alias role"),
    "status": ("查看任务、轮次及接收位置", "task", ""),
    "bind": ("绑定空闲的通信接口", "alias device", ""),
    "acquire": (
        "先查 serial_info。development_mode=true 时直接指定 COM 口即可收发。只收可加 read_only=true。审批模式发送需批准的 project 和 batch 或稳定别名",
        "device",
        "baud data_bits parity stop_bits flow duration_ms dtr rts project batch read_only",
    ),
    "tasks": ("列出当前入口可见任务", "", "state"),
    "observe": ("从授权区间创建独立的只读位置", "task", "start end"),
    "cancel": ("取消本入口的等待或后台监听", "task", "operation capture"),
    "resume": ("复核失联任务并换代", "task device epoch", "feedback"),
    "release": ("释放控制权，保留未到期的独立监听", "task", ""),
    "mark": ("标记当前已就绪轮次的字节位置，可选限时人工暂停", "task", "pause_ms"),
    "read": ("读取本读者范围，返回文本及原始十六进制", "task", "start limit epoch encoding backfill"),
    "send": (
        "开发模式直接发送文本或二进制。审批模式按完整动作清单发送或使用已批准的凭据别名。禁止传入明文凭据",
        "task",
        "data format encoding ending write_ms first_ms total_ms operation credential epoch start",
    ),
    "wait": (
        "不发送，从标记或当前点等待目标响应",
        "task match",
        "start epoch encoding first_ms gap_ms total_ms operation continue_from",
    ),
    "exchange": (
        "先安装接收窗口，再发送并匹配，不重发",
        "task data match",
        "format encoding ending write_ms first_ms gap_ms total_ms operation",
    ),
    "capture": (
        "启动限时采集，默认实时写入 UTF-8 .log 和 JSONL，普通收发及回显原样记录，可能包含敏感信息。停止用 serial_cancel(capture=true)",
        "task duration_ms",
        "mode expected_bytes log_format",
    ),
    "export": ("导出已授权的原始片段到受管目录", "task start end epoch", "backfill"),
    "storage_status": ("统计日志目录、保护与可回收量", "", "project run root after before"),
    "storage_cleanup": (
        "预览清理。执行另需本机专项授权",
        "",
        "preview_id project run root after before",
    ),
}
FIELDS = {
    "require": {"type": "array", "items": {"type": "string"}},
    "match": {
        "type": "object",
        "description": "kind 为 contains、exact、line、prompt、regex、hex、length、until、any、all、sequence。单项用 value，组合用 items。可加 prefix 和 ignore。",
    },
    "format": {"enum": ["text", "hex", "base64"]},
    "encoding": {"enum": ["utf-8", "gbk", "ascii"]},
    "ending": {
        "type": "string",
        "description": "不自动添加。文本仅允许空、CR、LF、CRLF 或指定模板的单字节结束符。",
    },
    "device": {
        "type": "string",
        "description": "本机端口名，例如 COM5。acquire 也可传已绑定的稳定别名。",
    },
    "batch": {
        "type": "string",
        "description": "审批模式直连发送时与 project 一起指定。开发模式无需提供。",
    },
    "read_only": {"type": "boolean", "description": "仅用于直连 COM，只接收，禁止发送及主动握手。"},
    "backfill": {"type": "boolean"},
    "mode": {"enum": ["continuous", "formal", "fault"]},
    "log_format": {
        "enum": ["auto", "hex", "off"],
        "description": "auto 显示 UTF-8 文本和不可打印字节的 HEX，hex 全部以十六进制显示，off 只保留 JSONL。",
    },
    "capture": {"type": "boolean"},
    "feedback": {"type": "boolean"},
    "flow": {"oneOf": [{"type": "boolean"}, {"enum": ["xonxoff", "rtscts", "dsrdtr"]}]},
    "dtr": {"type": "boolean"},
    "rts": {"type": "boolean"},
    "operation": {"type": "string", "description": "本次操作的唯一标识，可供另一并行调用取消"},
}
for key in [
    "start",
    "end",
    "limit",
    "baud",
    "data_bits",
    "stop_bits",
    "duration_ms",
    "expected_bytes",
    "pause_ms",
    "after",
    "before",
    "write_ms",
    "first_ms",
    "gap_ms",
    "total_ms",
]:
    FIELDS[key] = {"type": "integer", "minimum": 0 if key in {"start", "end"} else 1}


FIELDS["stop_bits"] = {"type": "number", "enum": [1, 1.5, 2]}
for key in ("vid", "pid"):
    FIELDS[key] = {"type": "integer", "minimum": 0, "maximum": 65535}


def definitions():
    """@brief 按唯一的参数表构造工具发现结果，禁止调用者另传角色和令牌。"""
    # 新生成容器，调用端调整返回字段不会改变后续请求的权限。
    return [
        {
            "name": "serial_" + k,
            "description": desc,
            "inputSchema": {
                "type": "object",
                "required": req.split(),
                "additionalProperties": False,
                "properties": {p: FIELDS.get(p, {"type": "string"}) for p in (req + " " + opt).split()},
            },
        }
        for k, (desc, req, opt) in TOOLS.items()
    ]


def info(instance, require=(), *, physical=True, development=False):
    """@brief 报告当前实例的版本与实际能力。@param instance 本地后台编号。@param require 必需能力集合。"""
    # 能力表示已安装的驱动路径，不表示设备存在、已授权或通过实板验证。
    supported = (
        (
            [
                "physical",
                "pyserial",
                "credential_alias",
                "direct_com",
                "stable_identity",
                "passive_com",
                "batch_actions",
            ]
            if physical
            else ["simulated"]
        )
        + (["development_io"] if physical and development else [])
        + [
            "development_mode",
            "text_log",
            "resolved_log_root",
            "authorization_mode",
            "connection_mode",
            "binary",
            "bounded_wait",
            "archive_backfill",
            "wait_continuation",
            "capture",
            "leases",
            "observation",
        ]
        + ["serial_" + k for k in TOOLS]
    )
    missing = sorted(set(require) - set(supported))
    return {
        "ok": not missing,
        "code": "missing_capability" if missing else "ok",
        "instance": instance,
        "product": __version__,
        "api": 1,
        "protocol": 2,
        "config": 1,
        "evidence": 1,
        "backend": "pyserial" if physical else "simulation",
        "physical": physical,
        "development_mode": physical and development,
        "credentials": physical,
        "capabilities": supported,
        "missing": missing,
    }


def discovery_diff(expected, observed):
    """@brief 对比声明和实查结果，保留重名、多余与缺失三类证据。"""
    counts = Counter(observed)
    return {
        "missing": sorted(set(expected) - counts.keys()),
        "unexpected": sorted(counts.keys() - set(expected)),
        "duplicate": sorted(n for n, c in counts.items() if c > 1),
    }


def negotiate(remote, needed, protocol=2, *, evidence=None):
    """@brief 能力协商不改写旧记录。证据格式只约束需要历史读取的调用。"""
    if remote.get("protocol") != protocol:
        return "incompatible_transport"
    if remote.get("api") != 1:
        return "incompatible_api"
    if evidence is not None and remote.get("evidence") != evidence:
        return "use_compatible_reader"
    capabilities = remote.get("capabilities")
    if not isinstance(capabilities, list) or not all(isinstance(x, str) for x in capabilities):
        return "invalid_capabilities"
    return "missing_capability" if set(needed) - set(capabilities) else "ok"


def compatible(remote, needed, protocol=2):
    """@brief 兼容性按必需能力和协议逐一核验。@param remote 实例声明。@param needed 所需字段与能力。@param protocol 本地协议。"""
    # 可选字段可以增加；必要字段缺失或语义不兼容时不能按版本号猜测。
    return negotiate(remote, needed, protocol) == "ok"


def validate(name, args):
    """@brief 同时校验 SDK 与直接 Python 调用，不依赖调用者主动验证。"""
    from .runtime import ensure

    _, required, optional = TOOLS[name]
    ensure(
        set(required.split()) <= args.keys() <= set((required + " " + optional).split()), "arguments"
    )
    if name == "send":
        ensure(("data" in args) != ("credential" in args), "arguments")
    for key, value in args.items():
        field = FIELDS.get(key, {"type": "string"})
        if key == "flow":
            ensure(type(value) is bool or value in ("xonxoff", "rtscts", "dsrdtr"), "arguments")
        elif "enum" in field:
            ensure(type(value) is not bool and value in field["enum"], "arguments")
        elif field["type"] == "integer":
            ensure(
                type(value) is int and field["minimum"] <= value <= field.get("maximum", value),
                "arguments",
            )
        elif field["type"] == "boolean":
            ensure(type(value) is bool, "arguments")
        elif field["type"] == "array":
            ensure(isinstance(value, list) and all(isinstance(x, str) for x in value), "arguments")
        elif field["type"] == "object":
            ensure(isinstance(value, dict), "arguments")
        else:
            ensure(isinstance(value, str), "arguments")
