"""本机串口策略。开发模式由本地管理入口切换，工具参数不能选择或改变策略。"""

import argparse
import getpass
import json
import sys
import time
from pathlib import Path
from uuid import uuid4

from .access import Permission
from .runtime import Device, Refusal, ensure, port_name, resolve
from .storage import atom, safe_dir


def principal():
    """@brief 仅在可信本地进程读取当前 Windows 身份，不接收客户端指定的用户名。"""
    import win32api
    import win32security

    from .pipe import sid

    return win32security.ConvertSidToStringSid(sid(win32api.GetCurrentProcess()))


def alias_name(name):
    """@brief 限制文件键，拒绝 Windows 保留名和目录穿越。"""
    import os

    ensure(
        isinstance(name, str)
        and name.isidentifier()
        and len(name) <= 48
        and not os.path.isreserved(name),
        "alias",
    )
    return name


def settings_for(args):
    """@brief 统一帧设置，默认值仅在本地审批时与申请时一致才生效。"""
    defaults = {
        "baud": 115200,
        "data_bits": 8,
        "parity": "N",
        "stop_bits": 1,
        "flow": False,
        "dtr": False,
        "rts": False,
    }
    out = {k: args.get(k, v) for k, v in defaults.items()}
    ensure(
        type(out["baud"]) is int
        and 0 < out["baud"] <= 4_000_000
        and out["data_bits"] in (5, 6, 7, 8)
        and out["parity"] in ("N", "E", "O", "M", "S")
        and out["stop_bits"] in (1, 1.5, 2)
        and (type(out["flow"]) is bool or out["flow"] in ("rtscts", "xonxoff", "dsrdtr"))
        and all(type(out[k]) is bool for k in ("dtr", "rts")),
        "configuration",
    )
    return out


def wire_for(item):
    """@brief 将已审核模板转换为完整动作。文本不允许内嵌第二行或控制字符。"""
    if "hex" in item:
        ensure(
            "text" not in item and "ending" not in item and item.get("raw_approved") is True,
            "raw_denied",
        )
        raw = bytes.fromhex(item["hex"])
    else:
        text = item["text"]
        ending = item.get("ending", "")
        encoding = item.get("encoding", "utf-8")
        ensure(
            encoding in ("ascii", "utf-8", "gbk")
            and text
            and text.isprintable()
            and ending in ("", "\r", "\n", "\r\n", "~"),
            "action_format",
        )
        raw = (text + ending).encode(encoding)
    ensure(0 < len(raw) <= 65536, "action_format")
    return raw


def target(record):
    """@brief 直连与稳定别名互斥，绝不将一方的批准当成另一方使用。"""
    if "port" in record:
        name = port_name(record["port"])
        ensure(name and not {"alias", "identity", "login"}.intersection(record), "port_scope")
        return name
    alias = alias_name(record["alias"])
    ensure(not port_name(alias), "reserved_port")
    return alias


def check_profile(record):
    """@brief 校验已审批范围。@return 经核实的身份。无动作清单只允许被动接收。"""
    allowed = {
        "alias",
        "project",
        "stage",
        "role",
        "identity",
        "port",
        "batch",
        "settings",
        "level",
        "observe",
        "resume",
        "actions",
        "session",
        "trusted_station",
        "bench",
        "restore",
        "login",
        "format",
        "revision",
        "principal",
        "issued",
        "expires",
    }
    ensure(record.keys() <= allowed, "profile_fields")
    ensure(record.get("settings", {}).keys() <= settings_for({}).keys(), "configuration")
    name = target(record)
    ensure(
        all(
            isinstance(record[k], str) and record[k].isprintable() and record[k].strip()
            for k in ("project", "stage", "role")
        ),
        "approval_scope",
    )
    if "batch" in record:
        batch = record["batch"]
        ensure(
            "port" in record
            and isinstance(batch, str)
            and batch.isprintable()
            and 0 < len(batch) <= 80
            and batch == batch.strip(),
            "batch_scope",
        )
    if "port" in record:
        device = Device(name, None, None, "", None)
    else:
        device = Device(**record["identity"])
        resolve(device, [device])
    settings_for(record.get("settings", {}))
    level = record.get("level", 0)
    ensure(type(level) is int and 0 <= level <= 4, "role_denied")
    seen = set()
    for item in record.get("actions", []):
        ensure(
            item.keys()
            <= {
                "text",
                "encoding",
                "hex",
                "ending",
                "risk",
                "raw_approved",
                "confirmed",
                "special",
                "session",
            },
            "action_format",
        )
        raw = wire_for(item)
        ensure(
            raw not in seen and type(item["risk"]) is int and 1 <= item["risk"] <= level, "role_denied"
        )
        seen.add(raw)
        if item["risk"] == 2:
            ensure(record.get("bench") is True and record.get("restore"), "bench_denied")
        if item["risk"] >= 3:
            ensure(
                item.get("confirmed") is True and (item["risk"] < 4 or item.get("special") is True),
                "confirmation_required",
            )
    if auth := record.get("login"):
        ensure(
            auth.keys() == {"alias", "mode", "ending", "account", "password", "success", "reject"},
            "session_denied",
        )
        alias_name(auth["alias"])
        ensure(
            level >= 1
            and record.get("trusted_station") is True
            and record.get("session") is True
            and auth.get("mode") == "application"
            and auth.get("ending") in ("\r", "\n", "\r\n"),
            "session_denied",
        )
        prompts = [auth[k] for k in ("account", "password", "success", "reject")]
        ensure(
            len(set(prompts)) == 4
            and all(
                isinstance(v, str) and v.isprintable() and v.strip() and len(v) <= 128 for v in prompts
            ),
            "prompt",
        )
    return device


class Approvals:
    """每个别名一个原子替换的记录。新批准也使上一轮任务失效。"""

    def __init__(self, home):
        """@brief 只允许在当前用户启动时指定的目录读取。"""
        self.folder = safe_dir(home / "approvals")
        self.mode_file = home / "development.json"

    def development_id(self):
        """@brief 本地开关缺失、损坏或不可读时使用审批模式。每次重新启用均换代。"""
        try:
            if self.mode_file.is_symlink():
                return None
            data = json.loads(self.mode_file.read_bytes())
            if isinstance(data, dict) and data.keys() == {"development"}:
                value = data["development"]
                if (
                    isinstance(value, str)
                    and len(value) == 32
                    and all(c in "0123456789abcdef" for c in value)
                ):
                    return value
        except (OSError, ValueError, RecursionError):
            pass
        return None

    def development(self, enabled):
        """@brief 仅本机管理员命令调用。重复启用不会中断当前开发任务。"""
        ensure(type(enabled) is bool and not self.mode_file.is_symlink(), "unsafe_path")
        self.mode_file.parent.mkdir(parents=True, exist_ok=True)
        revision = (self.development_id() or uuid4().hex) if enabled else None
        atom(self.mode_file, {"development": revision})

    def for_device(self, name, args, settings):
        """@brief 仅从后台本地设置选择策略。开发任务不读写批准文件或占用批次。"""
        port = port_name(name)
        if args.get("read_only"):
            ensure(port and not {"project", "batch"}.intersection(args), "batch_scope")
            return self.for_port(port, args, settings)
        revision = self.development_id()
        if not revision:
            return self.for_port(port, args, settings) if port else self.read(name)
        project = args.get("project", "local")
        # 兼容现有调用的标记，但不以这些标记签发或宣称批次许可。
        for label in (project, args.get("batch", "dev")):
            ensure(label.isprintable() and label.strip() and len(label) <= 80, "batch_scope")
        return {
            "port" if port else "alias": port or name,
            "development": revision,
            "role": "developer",
            "stage": "dev",
            "project": project,
            "settings": settings,
        }

    def path(self, name):
        """@brief 检查文件位置，调用端只能选择已确认的逻辑名称。"""
        # COM1～COM9 在 Windows 上是保留文件名。独立子目录也避免与稳定别名冲突。
        port = port_name(name)
        if port:
            file = safe_dir(self.folder / "ports") / ("port-" + port + ".json")
        else:
            file = safe_dir(self.folder) / (alias_name(name) + ".json")
        ensure(not file.is_symlink(), "unsafe_path")
        return file

    def read(self, name):
        """@brief 缺失、过期、格式异常均禁止新操作。"""
        try:
            record = json.loads(self.path(name).read_text(encoding="utf8"))
            ensure(
                target(record) == (port_name(name) or name)
                and record["format"] == 1
                and record["revision"],
                "approval_scope",
            )
            ensure(record["principal"] == principal(), "principal_mismatch")
            ensure(record["issued"] <= time.time() < record["expires"], "approval_expired")
            check_profile(record)
            return record
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            raise Refusal("approval_required") from None

    def confirm(self, profile, seconds):
        """@brief 在本机明确批准后持久化，限定最长一天。"""
        check_profile(profile)
        ensure(0 < seconds <= 86400, "duration")
        now = time.time()
        file = self.path(target(profile))
        file.parent.mkdir(exist_ok=True, parents=True)
        revision = uuid4().hex
        if "batch" in profile:
            # 先签发新代次的可用标记。写入任一步失败都不能让旧任务恢复许可。
            marker = file.with_suffix(".used")
            ensure(not marker.is_symlink(), "unsafe_path")
            atom(marker, "ready-" + revision)
        atom(
            file,
            profile
            | {
                "principal": principal(),
                "format": 1,
                "revision": revision,
                "issued": now,
                "expires": now + seconds,
            },
        )

    def for_port(self, name, args, settings):
        """@brief 无范围时只创建内存只收权限。显式申请批次时不得回落到其他批准。"""
        if "project" not in args and "batch" not in args:
            # 握手线和软件流控可令驱动主动发信号，需另行核准参数。
            ensure(not any(settings[k] for k in ("dtr", "rts", "flow")), "settings_denied")
            return {
                "port": name,
                "passive": True,
                "level": 0,
                "role": "listener",
                "project": "local",
                "stage": "receive",
                "settings": settings,
            }
        ensure(args.get("project") and args.get("batch"), "batch_scope")
        record = self.read(name)
        ensure(
            record.get("batch") == args["batch"] and record["project"] == args["project"], "batch_scope"
        )
        self.direct(record)
        return record

    def direct(self, record, *, commit=False):
        """@brief 批次就绪时登记在途标记，异常或进程退出后保留，防止旧批准自动复用。"""
        # 服务已持有当前端口的预留。同一批准尚未干净释放时不得重新授权发送。
        marker = self.path(target(record)).with_suffix(".used")
        ensure(not marker.is_symlink(), "unsafe_path")
        ensure(
            marker.is_file()
            and marker.read_bytes().strip() == json.dumps("ready-" + record["revision"]).encode(),
            "batch_interrupted",
        )
        if commit:
            atom(marker, record["revision"])

    def complete(self, task):
        """@brief 仅正常关闭且结果确定时允许复用相同批次，不清除高风险动作的独立标记。"""
        record = task.approval
        if not record or "batch" not in record:
            return
        if task.lease.reason != "released" or task.draining or task.uncertain:
            return
        try:
            marker = self.path(target(record)).with_suffix(".used")
            ensure(not marker.is_symlink(), "unsafe_path")
            ensure(json.loads(marker.read_bytes()) == record["revision"], "batch_interrupted")
            atom(marker, "ready-" + record["revision"])
        except (OSError, Refusal, ValueError):
            # 标记不完整时不能影响其他任务的回收，也不能声称本轮正常结束。
            task.fault = "batch_interrupted"
            task.uncertain = True

    def current(self, task):
        """@brief 每次敏感操作前复核完整快照，撤销、替换或过期后旧任务不可复活。"""
        if "development" in task.approval:
            ensure(task.approval["development"] == self.development_id(), "approval_changed")
            return task.approval
        if task.approval.get("passive") is True:
            return task.approval
        record = self.read(target(task.approval))
        ensure(record == task.approval, "approval_changed")
        return record

    def allow(self, task, wire, *, commit=False):
        """@brief 以最终字节匹配单个模板，不拼接，不推断风险。"""
        record = self.current(task)
        if "development" in record:
            ensure(0 < len(wire) <= 65536, "action_format")
            return
        item = next((i for i in record.get("actions", []) if wire_for(i) == wire), None)
        ensure(item, "action_denied")
        scope = (task.id, task.device.key, task.lease.generation)
        permission = Permission(
            scope,
            record["level"],
            record["expires"],
            frozenset([wire]),
            record.get("session") is True,
            record.get("bench") is True,
            bool(record.get("restore")),
            item.get("confirmed") is True,
            item.get("special") is True,
        )
        permission.allow(scope, time.time(), wire, item["risk"], item.get("session", False))
        if item["risk"] >= 3:
            # 明确确认的高风险动作按授权版本一次性消费，写入结果不明也不允许重放。
            from hashlib import sha256

            token = sha256((target(record) + record["revision"]).encode() + wire).hexdigest()
            used = safe_dir(self.folder) / ("spent-" + token + ".flag")
            ensure(not used.exists(), "confirmation_spent")
            if commit:
                try:
                    used.touch(exist_ok=False)
                except OSError:
                    raise Refusal("confirmation_spent") from None


def credential(alias, phase):
    """@brief 仅读取本机凭据，严禁将值或底层异常传向客户端。"""
    import win32cred

    row = win32cred.CredRead("serial-mcp/" + alias_name(alias), win32cred.CRED_TYPE_GENERIC, 0)
    return row["UserName"] if phase == "account" else row["CredentialBlob"].decode("utf-16-le")


def main():
    """@brief 交互式本机管理入口，不注册为 MCP 工具。"""
    from .pipe import base_dir

    parser = argparse.ArgumentParser(description="仅本机确认，配置文件不得包含账号或密码")
    parser.add_argument(
        "command",
        choices=[
            "development",
            "approve",
            "port",
            "revoke",
            "credential",
            "show",
            "cleanup",
            "log-root",
            "auto-cleanup",
            "stop-cleanup",
        ],
    )
    parser.add_argument("value", help="development 取 on、off 或 status，批准时为清单路径")
    parser.add_argument("--seconds", type=int, default=900)
    parser.add_argument("--baud", type=int, default=115200, help="port 只收模式的波特率")
    parser.add_argument("--project", default="local", help="port 只收模式的项目")
    args = parser.parse_args()
    store = Approvals(base_dir())
    if args.command == "development":
        if args.value not in {"on", "off", "status"}:
            parser.error("development on | off | status")
        if args.value != "status":
            store.development(args.value == "on")
        print(
            "development on (serial approval disabled)"
            if store.development_id()
            else "development off (serial approval enabled)"
        )
        return
    if args.command in {"approve", "port"} and store.development_id():
        print("Development mode: serial approval skipped, no grant created.")
        return
    if args.command == "show":
        print(json.dumps(store.read(args.value), ensure_ascii=False, indent=2))
        return
    ensure(sys.stdin.isatty() and sys.stdout.isatty(), "interactive_required")
    if args.command in ("auto-cleanup", "stop-cleanup"):
        from .pipe import Client

        file = store.folder.parent / "auto-cleanup.json"
        if args.command == "stop-cleanup":
            ensure(json.loads(file.read_text(encoding="utf8"))["project"] == args.value, "scope")
            file.unlink()
            return
        ensure(0 < args.seconds <= 86400 and args.value.strip(), "duration")
        with Client() as client:
            state = client.call("storage_status", project=args.value)
            ensure(state["ok"] and not state["unavailable"], "storage_unavailable")
            print(
                "仅限本项目、当前根目录、达到容量限制时已到期且无保护的普通日志",
                args.value,
                state["directory"],
                args.seconds,
            )
            ensure(input("确认限时自动删除，请输入完整项目名 ") == args.value, "unconfirmed")
            now = time.time()
            atom(
                file,
                {
                    "project": args.value,
                    "root": state["directory"],
                    "category": "continuous",
                    "issued": now,
                    "until": now + args.seconds,
                },
            )
        return
    if args.command == "cleanup":
        from .pipe import Client

        with Client() as client:
            scope = {} if args.value == "all" else {"project": args.value}
            preview = client.call("storage_cleanup", **scope)
            print(json.dumps(preview, ensure_ascii=True, indent=2))
            ensure(preview["ok"] and preview["count"] and not preview["unavailable"], "cleanup_denied")
            key = preview["preview_id"]
            ensure(input("按预览永久删除，确认请输入完整 preview_id ") == key, "unconfirmed")
            file = store.folder.parent / ("confirmed-" + key + ".json")
            atom(file, {"preview_id": key, "until": time.time() + 30})
            try:
                print(
                    json.dumps(
                        client.call("storage_cleanup", preview_id=key, **scope), ensure_ascii=False
                    )
                )
            finally:
                file.unlink(missing_ok=True)
        return
    if args.command == "log-root":
        root = safe_dir(Path(args.value))
        ensure(root.is_dir(), "directory_missing")
        ensure(input("下次服务冷启动启用新目录，输入完整路径确认 ") == str(root), "unconfirmed")
        store.folder.parent.mkdir(parents=True, exist_ok=True)
        atom(store.folder.parent / "log-root.json", {"directory": str(root)})
        return
    if args.command == "credential":
        import win32cred

        alias = alias_name(args.value)
        # 两个字段均从交互控制台秘密输入，不经过命令行或环境变量。
        account = getpass.getpass("账户（隐藏输入） ")
        password = getpass.getpass("口令（隐藏输入） ")
        ensure(
            account and password and account.isprintable() and password.isprintable(),
            "invalid_credential",
        )
        win32cred.CredWrite(
            {
                "Type": win32cred.CRED_TYPE_GENERIC,
                "TargetName": "serial-mcp/" + alias,
                "UserName": account,
                "CredentialBlob": password.encode("utf-16-le"),
                "Persist": win32cred.CRED_PERSIST_LOCAL_MACHINE,
            },
            0,
        )
        return
    if args.command == "revoke":
        store.path(args.value).unlink()
        return
    if args.command == "port":
        port = port_name(args.value)
        ensure(port, "device_name")
        profile = {
            "port": port,
            "project": args.project,
            "stage": "dev",
            "role": "listener",
            "level": 0,
            "settings": settings_for({"baud": args.baud}),
        }
    else:
        profile = json.loads(Path(args.value).read_text(encoding="utf-8-sig"))
    if "port" in profile:
        profile.setdefault("batch", uuid4().hex[:16])
    check_profile(profile)
    print(json.dumps(profile, ensure_ascii=False, indent=2), args.seconds, "秒")
    if "port" in profile:
        print("批次内可重复开口。直连不识别设备，请核对接线、DTR/RTS 及每个完整动作。")
    ensure(
        input("核实接口、权限、动作和恢复方案后输入端口名或别名确认 ") == target(profile), "unconfirmed"
    )
    for index, item in enumerate(profile.get("actions", []), start=1):
        if item["risk"] >= 3:
            # JSON 声明不能取代人工逐项确认。拒绝任何一项时不签发整批。
            label = f"L{item['risk']} {target(profile)} {index}"
            print("仅可尝试一次", label, "完整字节", wire_for(item).hex())
            ensure(input(f"确认此动作请输入 {label} ") == label, "unconfirmed")
    store.confirm(profile, args.seconds)


if __name__ == "__main__":
    main()
