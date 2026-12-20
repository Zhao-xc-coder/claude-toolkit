"""MCP 与 Python 共用工具清单。契约独立于串口后端，不将声明当作授权。"""

from collections import Counter

from . import __version__

# 名称是兼容性边界。未启用的功能在 info 中单列，不能靠只注册名字表示支持。
TOOLS = {
    "info": ("查询版本和缺少的能力", "", "require"),
    "list": ("查询模拟设备，不打开端口", "", "vid pid"),
    "status": ("查看任务、轮次及接收位置", "task", ""),
    "bind": ("绑定空闲的模拟通信接口", "alias device", ""),
    "acquire": ("申请模拟设备控制权", "device", "baud data_bits parity stop_bits flow duration_ms"),
    "tasks": ("列出当前入口可见任务", "", ""),
    "observe": ("从授权区间创建独立的只读位置", "task", "start end"),
    "cancel": ("取消本入口的等待或后台监听", "task", "operation capture"),
    "resume": ("复核失联模拟任务并换代", "task device epoch", ""),
    "release": ("释放控制权，保留未到期的独立监听", "task", ""),
    "mark": ("标记当前已就绪轮次的字节位置", "task", ""),
    "read": ("读取本读者范围，返回文本及原始十六进制", "task", "start limit epoch encoding"),
    "send": (
        "按既有授权发送一条模拟动作，不确认设备执行",
        "task data",
        "format encoding ending write_ms total_ms operation",
    ),
    "wait": (
        "不发送，从标记或当前点等待目标响应",
        "task match",
        "start epoch encoding first_ms gap_ms total_ms operation",
    ),
    "exchange": (
        "先安装接收窗口，再发送并匹配，不重发",
        "task data match",
        "format encoding ending write_ms first_ms gap_ms total_ms operation",
    ),
    "capture": ("限时后台接收并保留日志，返回任务和实际路径", "task duration_ms", "mode"),
    "export": ("导出已授权的原始片段到受管目录", "task start end epoch", ""),
    "storage_status": ("统计日志目录、保护与可回收量", "", ""),
    "storage_cleanup": ("预览清理。执行另需本机专项授权", "", "preview_id"),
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
    "mode": {"enum": ["continuous", "formal", "fault"]},
    "capture": {"type": "boolean"},
    "flow": {"type": "boolean"},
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
    "write_ms",
    "first_ms",
    "gap_ms",
    "total_ms",
]:
    FIELDS[key] = {"type": "integer", "minimum": 0 if key in {"start", "end"} else 1}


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


def info(instance, require=()):
    """@brief 报告当前实例的版本与实际能力。@param instance 本地后台编号。@param require 必需能力集合。"""
    # 物理设备和真实凭据不作为模拟后端的能力，缺项须由调用方中止对应步骤。
    supported = ["simulated", "binary", "bounded_wait", "capture", "leases", "observation"] + [
        "serial_" + k for k in TOOLS
    ]
    missing = sorted(set(require) - set(supported))
    return {
        "ok": not missing,
        "code": "missing_capability" if missing else "ok",
        "instance": instance,
        "product": __version__,
        "api": 1,
        "protocol": 1,
        "config": 1,
        "evidence": 1,
        "backend": "simulation",
        "physical": False,
        "credentials": False,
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


def negotiate(remote, needed, protocol=1, *, evidence=None):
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


def compatible(remote, needed, protocol=1):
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
    for key, value in args.items():
        field = FIELDS.get(key, {"type": "string"})
        if "enum" in field:
            ensure(value in field["enum"], "arguments")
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
