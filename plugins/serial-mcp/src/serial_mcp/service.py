"""当前用户的共享服务。所有可变任务状态只在同一个 asyncio 循环内提交。"""

import asyncio
import json
import time
from collections import deque
from dataclasses import asdict, dataclass, field

from .approval import Approvals, check_profile, settings_for
from .archive import restore, view
from .contract import TOOLS, info, validate
from .login import login
from .runtime import (
    Device,
    Grant,
    Lease,
    Reader,
    Refusal,
    ensure,
    identity,
    milliseconds,
    port_name,
    resolve,
)
from .storage import Journal, QueuedJournal, atom, safe_dir, stamp
from .stream import MAX_WINDOW, Budget, Ring, check_rule, encode, match
from .transport import SerialPort, describe, driver_fault, inventory


@dataclass
class Task:
    id: str
    epoch: str
    device: Device
    lease: Lease
    driver: object
    settings: dict
    rx: Ring = field(default_factory=Ring)
    readers: dict = field(default_factory=dict)
    pending: dict = field(default_factory=dict)
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    queue: asyncio.Lock = field(default_factory=asyncio.Lock)
    capture: Journal | None = None
    until: int = 0
    seq: int = 0
    tx: int = 0
    uncertain: bool = False
    unsynced: bool = False
    writing: bool = False
    draining: bool = False
    last_rx: int = 0
    approval: dict | None = None
    owner: str = ""
    protected: object = None
    masked: bool = False
    attempted: bool = False
    fault: str | None = None
    system_error: int | None = None
    active_write: str | None = None
    history: list = field(default_factory=list)
    recent: deque = field(default_factory=deque)
    recent_size: int = 0
    waiting_at: int | None = None
    continuation: object = None


@dataclass
class Operation:
    id: str
    actor: str
    grant: Grant
    budget: Budget
    cancelled: int | None = None
    events: list = field(default_factory=list)
    overflow: bool = False
    encoding: str = "utf-8"
    progress: int = 0
    rule: dict | None = None
    ready_at: int = 0


class Service:
    """后台仲裁器，Windows 管道适配器和单元测试调用相同入口。"""

    def __init__(
        self,
        store,
        clock=milliseconds,
        driver=SerialPort,
        ttl=60000,
        grace=120000,
        *,
        discover=inventory,
        devices=None,
        test_actions=(),
        vault=None,
    ):
        """@brief 默认使用 pySerial，只有开发夹具可注入固定清单。"""
        self.store, self.clock, self.factory = store, clock, driver
        self.ttl, self.grace = ttl, grace
        self.instance = identity()
        self.physical = devices is None
        self.devices = [] if self.physical else devices
        self.discover = discover
        self.test_actions = frozenset(test_actions)
        self.vault = vault
        self.access = Approvals(store.home)
        self.opening = set()
        # 一份共享的物理端口预留，覆盖两种连接方式和迟到的驱动回调。
        self.ports = set()
        self.open_timeout = 5.0
        self.pending_open = {}
        self.ended = []
        self.bindings = {d.name: d for d in self.devices}
        self.binding_file = store.home / "bindings.json"
        if self.binding_file.exists():
            self.bindings.update(
                {
                    n: Device(**v)
                    for n, v in json.loads(self.binding_file.read_text(encoding="utf8")).items()
                }
            )
        self.tasks = {}
        self.owners = {}
        self.grants = {}
        self.audit = []
        self.completed = []
        self.enabled = True
        self.activity = milliseconds()
        self.clients = {}

    def idle_due(self, now, idle):
        """@brief 注册的前端、任务、独立监听及恢复窗口都阻止空闲退出。"""
        # 客户端每 10 秒续约。异常消失的客户端不能无限期阻止退出。
        self.clients = {k: end for k, end in self.clients.items() if now < end}
        return not self.clients and not self.tasks and not self.opening and now - self.activity >= idle

    def disconnect(self, t, reason="disconnected", system_error=None):
        """@brief 由驱动报告连接中断。切断匹配，保留旧轮缺口，重开需重新申请。"""
        if self.owners.get(t.device.key) != t.id or t.draining:
            return
        t.draining = True
        t.fault, t.system_error = reason, system_error
        if t.writing and self.physical:
            t.driver.interrupt()
        t.lease.end("disconnected")
        self._event(t, "disconnect", end=t.rx.tail, reason=reason, system_error=system_error)
        if t.capture:
            t.capture.error = t.capture.error or "interrupted"
            self._close_capture(t)
        t.wake.set()
        self.sweep()

    def _event(self, t, kind, **details):
        """@brief 保存原始方向与位置。审计仅存类型、操作号和必要的非敏感元数据。"""
        t.seq += 1
        event = {
            "task": t.id,
            "seq": t.seq,
            "epoch": t.epoch,
            "at": stamp(),
            "ms": self.clock(),
            "kind": kind,
            **details,
        }
        if self.physical:
            # 故障前窗保存已经脱敏的同轮事件，容量与时间两者取较短者。
            t.recent.append(event)
            t.recent_size += len(event.get("hex", "")) + 256
            while t.recent and (t.recent_size > 8_000_000 or event["ms"] - t.recent[0]["ms"] > 300000):
                old = t.recent.popleft()
                t.recent_size -= len(old.get("hex", "")) + 256
        if t.capture:
            t.capture.append(event)

    def redact(self, t, count):
        """@brief 只提交受保护区间，不把密文或明文交给缓冲、观察者和归档。"""
        a, b = t.rx.hide(count)
        self._event(t, "masked", start=a, end=b)
        t.wake.set()

    def receive(self, t, data, received=None):
        """@brief 将一次接收分发给缓冲和记录，结束轮次的迟到数据直接忽略。"""
        # 防止一个已关闭端点的回调污染新连接。
        if t.draining or self.owners.get(t.device.key) != t.id:
            return
        if t.masked:
            # 先于缓冲、匹配、审计和所有日志分流，失败后整轮保持隔离。
            if t.protected is not None:
                t.protected.feed(data)
                t.wake.set()
            return
        a, b = t.rx.append(data)
        t.last_rx = self.clock() if received is None else received
        waiting = list(t.pending.values())
        if t.continuation:
            waiting.append(t.continuation)
        for op in waiting:
            if hasattr(op, "start"):
                if len(op.events) < 4096:
                    op.events.append((t.last_rx, b))
                else:
                    op.overflow = True
        self._event(t, "rx", start=a, end=b, hex=data.hex(), received_ms=t.last_rx)
        t.wake.set()

    def _valid(self, t, actor):
        """@brief 校验本入口私有的任务授权。"""
        grant = self.grants.get((actor, t.id))
        t.lease.check(grant, self.clock())
        return grant

    def _close_capture(self, t):
        """@brief 封存一次独立监听，返回最后可信序号和占用量。"""
        journal = t.capture
        if journal is None:
            return {}
        try:
            journal.finish()
        except (OSError, Refusal):
            journal.error = "seal_failed"
        t.capture = None
        t.until = 0
        record = {
            "task": t.id,
            "directory": str(journal.root),
            "project": (t.approval or {}).get("project", ""),
            "finished": self.store.clock(),
            "cleanup_tool": "serial_storage_cleanup",
            "last_saved": journal.last,
            "issue": journal.error,
            "memory": [t.rx.start, t.rx.tail],
            "recovery": "check_archive_or_change_root" if journal.error else "none",
            "files": [str(x) for x in journal.files],
            "log_files": [str(x) for x in journal.log_files],
            "peak_events": getattr(journal, "peak", 0),
            "run_bytes": self._run_size(journal.files + journal.log_files),
        }
        self.completed.append(record)
        del self.completed[:-20]
        return record

    @staticmethod
    def _run_size(paths):
        """@brief 卷不可访问或分段缺失时不以零冒充已知用量。"""
        try:
            return sum(p.stat().st_size for p in paths)
        except OSError:
            return None

    def sweep(self):
        """@brief 先冻结过期授权。独立监听未结束时仍保持占口。"""
        now = self.clock()
        if self.tasks:
            self.activity = milliseconds()
        for t in list(self.tasks.values()):
            old = t.lease.state
            t.lease.refresh(now)
            if (
                self.physical
                and not t.draining
                and (t.lease.state != "ended" or t.capture)
                and not self._approved(t)
            ):
                self.disconnect(t, "approval_revoked")
                continue
            if old != t.lease.state:
                if self.physical and t.writing:
                    t.driver.interrupt()
                self._event(t, t.lease.state)
                t.wake.set()
            if (
                t.capture
                and t.capture.path
                and self.store.clock() - t.capture.opened >= self.store.period
            ):
                try:
                    t.capture.seal()
                except (OSError, Refusal):
                    t.capture.error = "seal_failed"
            if t.capture and now >= t.until:
                self._event(t, "capture_end")
                self._close_capture(t)
            if t.lease.state == "ended" and not t.capture and not t.pending and not t.writing:
                try:
                    t.driver.close()
                except OSError:
                    # 不能确定关闭成功时继续拒绝二次占用。
                    t.draining = True
                    t.uncertain = True
                    continue
                if self.physical:
                    self.access.complete(t)
                self.ended.append(
                    {
                        "task": t.id,
                        "epoch": t.epoch,
                        "code": t.fault or t.lease.reason,
                        "system_error": t.system_error,
                        "last_rx": t.rx.tail,
                        "uncertain": t.uncertain,
                        "masked": t.masked,
                        "history": t.history,
                        "owner": t.owner,
                    }
                )
                del self.ended[:-40]
                self.owners.pop(t.device.key, None)
                self.ports.discard(t.device.name)
                del self.tasks[t.id]
                for pair in list(self.grants):
                    if pair[1] == t.id:
                        del self.grants[pair]

    def visible(self, t, actor):
        """@brief 只报告公开的任务信息，绝不将授权标识返回给模型。"""
        return {
            "task": t.id,
            "epoch": t.epoch,
            "device": t.device.name,
            "connection_mode": ("direct" if "port" in t.approval else "stable")
            if t.approval
            else "simulation",
            "authorization_mode": (
                "passive"
                if t.approval.get("passive")
                else "development"
                if "development" in t.approval
                else "batch"
                if "batch" in t.approval
                else "stable"
            )
            if t.approval
            else "simulation",
            "params": t.settings,
            "state": t.lease.state,
            "generation": t.lease.generation,
            "control": bool(t.lease.grant and t.lease.grant.owner == actor),
            "expires": t.lease.expires,
            "restore_before": t.lease.recover_until,
            "ready": not t.draining and t.driver.ready(),
            "earliest": t.rx.start,
            "tail": t.rx.tail,
            "uncertain": t.uncertain,
            "unsynced": t.unsynced,
            "capture_until": t.until,
            "capture_issue": t.capture.error if t.capture else None,
            "last_saved": t.capture.last if t.capture else None,
            "masked": t.masked,
            "reason": t.fault,
            "system_error": t.system_error,
            "history": list(t.history) if actor == t.owner else [],
            "human_until": t.lease.human_until,
            "directory": str(t.capture.root) if t.capture else None,
            "log_file": str(t.capture.log_files[-1]) if t.capture and t.capture.log_files else None,
        }

    def _approved(self, t):
        """@brief 对活动任务复查授权，过期或撤销终止接收和控制。"""
        try:
            self.access.current(t)
            return True
        except Refusal:
            return False

    def _visible(self, t, actor):
        """@brief 缺省只公开自己的任务，额外观察和恢复由本机显式授权。"""
        if not self.physical or t.owner == actor:
            return True
        if t.approval.get("observe") is True:
            return True
        return t.lease.state == "frozen" and t.approval.get("resume") is True

    async def _refresh(self, *, listing=False):
        """@brief 直连不依赖枚举。列表允许在缺失可选属性时退回端口名，绑定仍须严格枚举。"""
        if self.physical:
            try:
                self.devices = await asyncio.to_thread(self.discover)
            except Refusal:
                if not listing or self.discover is not inventory:
                    raise
                self.devices = await asyncio.to_thread(inventory, attributes=dict)

    def _available(self, d):
        """@brief 同一 COM 的两种入口互斥，稳定身份改号时仍检查原有预留。"""
        return d.name not in self.ports and d.key not in self.owners and d.key not in self.opening

    def _finish_open(self, t):
        """@brief 只有关闭确实完成或句柄从未建立时才能让出名称。"""
        self.opening.discard(t.device.key)
        if t.device.key not in self.owners:
            self.ports.discard(t.device.name)

    async def _open(self, actor, a):
        """@brief 先预留唯一身份，再打开并复核，读线程就绪后才发布任务。"""
        ensure(self.enabled, "upgrade_pending")
        name = a["device"]
        port = port_name(name) if self.physical else None
        ensure(port or not a.get("read_only"), "read_only_scope")
        if port:
            # 由 Windows 打开结果决定该端口是否存在及可用，不能借同名绑定发送。
            d = Device(port, None, None, "", None)
        else:
            bound = self.bindings.get(name)
            ensure(bound, "binding_required" if self.physical else "device_absent")
            d = resolve(bound, self.devices)
        ensure(self._available(d), "busy")
        ensure(port or not {"project", "batch"}.intersection(a), "batch_scope")
        profile = None
        settings = settings_for(a)
        duration = a.get("duration_ms", 900000)
        ensure(0 < duration <= 3600000, "duration")
        now = self.clock()
        if self.physical:
            profile = self.access.for_device(name, a, settings)
            if not port and "development" not in profile:
                ensure(resolve(check_profile(profile), self.devices) == d, "approval_scope")
            expected = settings_for(profile.get("settings", {}))
            ensure(all(k not in a or a[k] == v for k, v in expected.items()), "settings_denied")
            settings = expected
            if "expires" in profile:
                duration = min(duration, int((profile["expires"] - time.time()) * 1000))
            ensure(duration > 0, "approval_expired")
        grant = Grant(actor, 1)
        lease = Lease(grant, now + min(duration, self.ttl), now + duration, self.ttl, self.grace)
        t = Task(
            identity(), identity(), d, lease, self.factory(), settings, approval=profile, owner=actor
        )
        self.opening.add(d.key)
        self.ports.add(d.name)
        try:
            if self.physical:
                # 其他端口和后台接收不等待 Windows 打开过程。
                attempt = asyncio.create_task(asyncio.to_thread(t.driver.open, d, settings))
                self.pending_open[d.key] = attempt
                try:
                    await asyncio.wait_for(asyncio.shield(attempt), self.open_timeout)
                except TimeoutError:
                    raise Refusal("open_timeout") from None
                self.pending_open.pop(d.key, None)
                t.driver.listen(
                    asyncio.get_running_loop(),
                    lambda data, at: self.receive(t, data, at),
                    lambda code, err: self.disconnect(t, code, err),
                )
                self.owners[d.key] = t.id
                if not port:
                    ensure(
                        resolve(bound, await asyncio.to_thread(self.discover)) == d, "device_changed"
                    )
                self.access.current(t)
                lease.check(grant, self.clock())
            else:
                t.driver.open(d, settings)
            ensure(t.driver.ready() and not t.draining, "not_ready")
            if port and "batch" in profile:
                self.access.direct(profile, commit=True)
        except BaseException:
            # 已启动接收时也可能发现身份变化。清空本次登记，禁止用旧快照写入。
            self.owners.pop(d.key, None)
            attempt = self.pending_open.pop(d.key, None)
            if attempt and not attempt.done():
                # 取消等待不能中断 Windows 的打开调用。完成前继续占用身份，返回后只允许关闭。
                self.pending_open[d.key] = attempt

                def close_late(future):
                    """@brief 收回迟到句柄，不发布任务或启动读线程。"""
                    if not future.cancelled():
                        future.exception()
                    try:
                        t.driver.close()
                    except OSError:
                        t.draining = t.uncertain = True
                        lease.end("close_failed")
                        self.tasks[t.id] = t
                        self.owners[d.key] = t.id
                    self.pending_open.pop(d.key, None)
                    self._finish_open(t)

                attempt.add_done_callback(close_late)
                raise
            try:
                t.driver.close()
            except OSError:
                t.draining = t.uncertain = True
                lease.end("close_failed")
                self.tasks[t.id] = t
                self.owners[d.key] = t.id
            raise
        finally:
            if d.key not in self.pending_open:
                self._finish_open(t)
        t.readers[actor] = Reader(0, 0)
        self.tasks[t.id] = t
        self.owners[d.key] = t.id
        self.grants[actor, t.id] = grant
        return self.visible(t, actor)

    async def _read(self, actor, t, a, export):
        """@brief 观察者只在授权区间读取。导出不影响现有游标。"""
        ensure(a.get("epoch", t.epoch) == t.epoch, "stale_epoch")
        r = t.readers.get(actor)
        ensure(r is not None, "reader_denied")
        limit = a["end"] - a["start"] if export else a.get("limit", 4096)
        ensure(0 < limit <= MAX_WINDOW, "read_limit")
        start, end = r.bounds(a.get("start"), limit, t.rx.tail)
        if export:
            ensure(end == a["end"], "range_denied")
        # 仅显式补读已封存的缺失前缀，不使档案内容进入实时匹配器。
        archived = None
        stop = min(end, t.rx.start)
        if a.get("backfill") and stop > start:
            archived = await asyncio.to_thread(restore, self.store, t.id, t.epoch, start, stop)
            ensure(
                t.readers.get(actor) is r and min(end, t.rx.start) == stop and not t.draining,
                "reader_changed",
            )
            if self.physical:
                self.access.current(t)
        payload = view(t.rx, start, end, archived) | {
            "task": t.id,
            "epoch": t.epoch,
            "start": start,
            "end": end,
            "next": end,
        }
        chunk = bytes.fromhex(payload["hex"])
        if export:
            folder = safe_dir(self.store.home / "exports")
            folder.mkdir(exist_ok=True)
            dest = folder / (identity() + ".json")
            atom(dest, payload)
            return {k: v for k, v in payload.items() if k not in ("hex", "parts")} | {
                "file": str(dest.resolve(strict=True))
            }
        encoding = a.get("encoding", "utf-8")
        ensure(encoding in {"utf-8", "gbk", "ascii"}, "encoding")
        try:
            payload["text"] = chunk.decode(encoding)
        except UnicodeError:
            payload["text"] = None
            payload["decode"] = "incomplete_or_invalid"
        r.cursor = end
        return payload

    async def call(self, actor, name, a):
        """@brief 调用受控接口。@param actor 传输层分配，禁止从工具参数获取。"""
        try:
            self.sweep()
            self.activity = milliseconds()
            if name == "_exit":
                self.clients.pop(actor, None)
            else:
                self.clients[actor] = self.activity + 30000
            ensure(name in TOOLS or name in {"_renew", "_exit"}, "unknown_tool")
            if name in TOOLS:
                validate(name, a)
            result = await self._dispatch(actor, name, a)
            result = {"ok": True, "code": "ok", **result}
        except Refusal as exc:
            result = {"ok": False, "code": str(exc)}
        except (TypeError, ValueError, KeyError, AttributeError, OverflowError):
            result = {"ok": False, "code": "arguments"}
        except OSError as exc:
            code, number = driver_fault(exc)
            result = {
                "ok": False,
                "code": code if self.physical else "storage_or_driver",
                "system_error": number,
            }
        # 仅允许类别和受控标识进入内存审计。设备内容不触发工具。
        self.audit.append((self.clock(), name if name in TOOLS else "internal", result["code"]))
        if self.physical and name in (
            "send",
            "exchange",
            "resume",
            "cancel",
            "capture",
            "release",
            "mark",
        ):
            task = self.tasks.get(a.get("task")) if isinstance(a.get("task"), str) else None
            if task:
                self._event(
                    task,
                    "audit",
                    operation_kind=name,
                    code=result["code"],
                    generation=task.lease.generation,
                    stage=task.approval["stage"],
                    role=task.approval["role"],
                )
        del self.audit[:-500]
        self.sweep()
        return result

    async def _dispatch(self, actor, name, a):
        """@brief 首先处理无需端口的动作，随后按任务角色收窄权限。"""
        if name in {"info", "storage_status", "capture"} and not any(
            task.capture for task in self.tasks.values()
        ):
            self.store.refresh_root()
        if name == "info":
            return info(
                self.instance,
                a.get("require", []),
                physical=self.physical,
                development=self.physical and bool(self.access.development_id()),
            ) | {
                "log_root": str(self.store.root),
                "cleanup_tool": "serial_storage_cleanup",
            }
        if name in ("list", "bind") or (name == "acquire" and not port_name(a["device"])):
            await self._refresh(listing=name == "list")
        if name == "list":
            role_keys = set()
            if "role" in a:
                for alias, bound in self.bindings.items():
                    try:
                        record = self.access.read(alias)
                        if record["role"] == a["role"] and check_profile(record).key == bound.key:
                            role_keys.add(bound.key)
                    except Refusal:
                        continue
            return {
                "devices": [
                    describe(d, self.devices)
                    for d in self.devices
                    if "role" not in a or d.key in role_keys
                    if "alias" not in a
                    or (a["alias"] in self.bindings and self.bindings[a["alias"]].key == d.key)
                    if all(a.get(k, getattr(d, k)) == getattr(d, k) for k in ("vid", "pid"))
                ]
            }
        if name == "tasks":
            return {
                "tasks": [
                    self.visible(t, actor)
                    for t in self.tasks.values()
                    if self._visible(t, actor) and a.get("state", t.lease.state) == t.lease.state
                ],
                "ended": [
                    {k: v for k, v in row.items() if k != "owner"}
                    for row in self.ended
                    if row["owner"] == actor
                ],
            }
        if name == "storage_status":
            status = await asyncio.to_thread(self.store.status, **a)
            return status | {
                "completed": [
                    row
                    for row in self.completed
                    if (not a.get("project") or a["project"] == row["project"])
                    and (not a.get("run") or a["run"] == row["task"])
                    and (not a.get("root") or a["root"] == row["directory"])
                    and ("after" not in a or a["after"] <= row["finished"])
                    and ("before" not in a or row["finished"] < a["before"])
                ]
            }
        if name == "storage_cleanup":
            return await asyncio.to_thread(self.store.cleanup, actor, **a)
        if name == "bind":
            key = a["alias"]
            ensure(
                isinstance(key, str) and key.isidentifier() and len(key) <= 48 and not port_name(key),
                "alias",
            )
            target = next((d for d in self.devices if d.name == a["device"]), None)
            ensure(target, "device_absent")
            if self.physical:
                if self.access.development_id():
                    # 免审批并不允许将缺失、冲突或重复的身份当作稳定别名。
                    resolve(target, self.devices)
                else:
                    record = self.access.read(key)
                    ensure(resolve(check_profile(record), self.devices) == target, "approval_scope")
                ensure(self._available(target), "busy")
            old = self.bindings.get(key)
            ensure(not old or self._available(old), "busy")
            updated = self.bindings | {key: target}
            atom(self.binding_file, {k: asdict(v) for k, v in updated.items()})
            self.bindings = updated
            return {"alias": key, "previous": old.name if old else None, "device": target.name}
        if name == "acquire":
            return await self._open(actor, a)
        if name in {"_renew", "_exit"}:
            for t in list(self.tasks.values()):
                if name == "_exit":
                    t.readers.pop(actor, None)
                if t.lease.grant and t.lease.grant.owner == actor:
                    if name == "_renew":
                        t.lease.renew(self._valid(t, actor), self.clock())
                    else:
                        t.lease.freeze(self.clock())
                        if self.physical and t.writing:
                            t.driver.interrupt()
                        t.wake.set()
            if name == "_exit":
                self.store.previews.pop(actor, None)
            return {}
        t = self.tasks.get(a["task"])
        ensure(t and self._visible(t, actor), "unknown_task")
        direct = bool(t.approval and "port" in t.approval)
        if name == "resume" and not direct:
            await self._refresh()
            ensure(self.tasks.get(t.id) is t, "unknown_task")
        if self.physical:
            t.driver.drain()
            ensure(not t.draining, "disconnected")
            self.access.current(t)
        if name == "status":
            return self.visible(t, actor)
        if name == "observe":
            ensure(not self.physical or t.approval.get("observe") is True, "reader_denied")
            ensure(not t.lease.grant or actor != t.lease.grant.owner, "already_controller")
            start = a.get("start", t.rx.tail)
            end = a.get("end")
            ensure(
                0 <= start <= t.rx.tail and (end is None or start <= end <= t.rx.tail), "range_denied"
            )
            t.readers[actor] = Reader(start, start, end)
            return {"task": t.id, "epoch": t.epoch, "cursor": start}
        if name in {"read", "export"}:
            return await self._read(actor, t, a, name == "export")
        if name == "resume":
            if a.get("feedback"):
                ensure(
                    a["epoch"] == t.epoch
                    and a["device"] == t.device.name
                    and t.lease.human_until is not None,
                    "feedback_denied",
                )
                t.lease.feedback(self._valid(t, actor), self.clock())
                return self.visible(t, actor) | {"recheck_from": t.waiting_at}
            ensure(not self.physical or t.approval.get("resume") is True, "resume_denied")
            # 重新绑定、未知副作用和未结束写入都必须先在现场核实。
            ok = (
                a["epoch"] == t.epoch
                and a["device"] == t.device.name
                and not t.uncertain
                and not t.pending
                and not t.unsynced
                and not t.writing
                and (t.driver.ready() if direct else resolve(t.device, self.devices) == t.device)
            )
            grant = t.lease.resume(actor, self.clock(), ok)
            t.continuation = None
            t.owner = actor
            self.grants[actor, t.id] = grant
            t.readers[actor] = Reader(t.rx.tail, t.rx.tail)
            self._event(t, "resume", generation=grant.generation)
            return self.visible(t, actor)
        if name == "cancel" and a.get("capture"):
            ensure(t.capture and t.capture.actor == actor and not a.get("operation"), "capture_denied")
            result = self._close_capture(t)
            return result | {"storage": self.store.status()}
        grant = self._valid(t, actor)
        if name == "mark":
            ensure(t.driver.ready(), "not_ready")
            if "pause_ms" in a:
                ensure(not t.pending and not t.writing, "pending")
                t.lease.pause(grant, self.clock(), a["pause_ms"])
                t.waiting_at = t.rx.tail
            return {
                "task": t.id,
                "epoch": t.epoch,
                "start": t.rx.tail,
                "ms": self.clock(),
                "human_until": t.lease.human_until,
            }
        if name == "release":
            if self.physical and t.writing:
                t.driver.interrupt()
            if t.writing:
                t.uncertain = True
            t.lease.end("released")
            self._event(t, "release")
            t.wake.set()
            t.readers.pop(actor, None)
            self.sweep()
            ensure(not t.draining, "close_failed")
            return {
                "control": False,
                "directory": str(self.store.root),
                "cleanup_tool": "serial_storage_cleanup",
                "retained": bool(t.capture or t.pending or t.writing),
                "recovery": "unknown" if t.uncertain else "no_pending_control",
            }
        if name == "capture":
            ensure(not t.capture and 0 < a["duration_ms"] <= 86_400_000, "capture_state")
            ensure(not t.writing, "writer_pending")
            self.store.preflight(a.get("expected_bytes", 0), (t.approval or {}).get("project", ""))
            mode = a.get("mode", "continuous")
            display = a.get("log_format", "auto")
            if self.physical:
                t.capture = QueuedJournal(
                    self.store, t.id, mode, t.approval["project"], log_format=display
                )
            else:
                t.capture = Journal(self.store, t.id, mode, log_format=display)
            history_ms = 0
            if mode == "fault" and t.recent:
                history_ms = self.clock() - t.recent[0]["ms"]
                for event in t.recent:
                    t.capture.append(event)
            t.capture.actor = actor
            t.until = self.clock() + a["duration_ms"]
            self._event(t, "capture_ready", start=t.rx.tail)
            if t.capture.error:
                self._close_capture(t)
                raise Refusal("capture_failed")
            return {
                "task": t.id,
                "ready": True,
                "start": t.rx.tail,
                "epoch": t.epoch,
                "until": t.until,
                "pretrigger_ms": history_ms,
                "pretrigger_short": mode == "fault" and history_ms < 300000,
                "directory": str(t.capture.root),
                "log_file": str(t.capture.log_files[-1]) if t.capture.log_files else None,
                "log_format": display,
                "storage": self.store.status(),
            }
        if name == "cancel":
            op = t.pending.get(a.get("operation"))
            ensure(op and op.grant == grant, "unknown_operation")
            if op.cancelled is None:
                op.cancelled = self.clock()
                if self.physical and t.active_write == op.id:
                    t.driver.interrupt()
            t.wake.set()
            return {"operation": op.id, "cancellation_requested": True}
        if t.capture and t.capture.error:
            raise Refusal("capture_incomplete")
        if "credential" in a:
            t.continuation = None
            ensure(
                self.physical
                and name == "send"
                and not ({"data", "format", "encoding", "ending"} & a.keys()),
                "credential_scope",
            )
            return await login(self, t, actor, grant, a)
        return await self._operate(t, actor, grant, name, a)

    async def _operate(self, t, actor, grant, name, a):
        """@brief 受理时启动总时钟。每口仅一项未决控制动作，排队也可取消。"""
        ensure(not t.masked, "protected_session")
        budget = Budget(self.clock(), a)
        op = Operation(a.get("operation", identity()), actor, grant, budget)
        ensure(isinstance(op.id, str) and 0 < len(op.id) <= 64 and op.id not in t.pending, "operation")
        rule = a.get("match")
        enc = a.get("encoding", "utf-8")
        ensure(enc in {"utf-8", "ascii", "gbk"}, "encoding")
        op.encoding = enc
        if name != "send":
            check_rule(rule, enc)
        wire = None
        if name != "wait":
            ensure("start" not in a, "arguments")
            wire = encode(a["data"], a.get("format", "text"), enc, a.get("ending", ""))
        if self.physical and "start" in a:
            ensure(name == "wait" and "epoch" in a, "epoch_required")
        ensure(a.get("epoch", t.epoch) == t.epoch, "stale_epoch")
        op.rule = rule
        if "continue_from" in a:
            previous = t.continuation
            ensure(
                previous
                and previous.id == a["continue_from"]
                and previous.grant == grant
                and previous.rule == rule
                and previous.encoding == enc
                and not t.pending
                and op.id != previous.id
                and set(a) <= {"task", "epoch", "operation", "encoding", "match", "continue_from"},
                "continuation_denied",
            )
            ensure(not previous.budget.expired(self.clock()), "budget_exhausted")
            budget = op.budget = previous.budget
            op.start, op.events, op.progress = previous.start, previous.events, previous.progress
            op.overflow, op.ready_at = previous.overflow, previous.ready_at
        t.continuation = None
        t.pending[op.id] = op
        # 按同一事件循环中的受理次序放行。仅轮询锁状态会使后到请求越过先到者。
        # 取消和超时可独立退出队列，读取无需等待写入。
        try:
            while next(iter(t.pending)) != op.id or t.queue.locked():
                now = self.clock()
                if budget.expired(now) or op.cancelled is not None:
                    return self._finish(t, op, wire, 0, "cancelled", now)
                self._valid(t, actor)
                await asyncio.sleep(0.002)
            async with t.queue:
                return await self._run(t, op, wire, rule, a)
        finally:
            t.pending.pop(op.id, None)

    def _finish(self, t, op, wire, written, code, now, hit=None):
        """@brief 固化最早终态，保留阶段、字节数、次因及可归属的接收范围。"""
        cut = min(now, op.cancelled) if op.cancelled is not None else now
        causes = op.budget.expired(cut)
        if causes:
            code = causes[0]
        elif op.cancelled is not None and op.cancelled <= now:
            code = "cancelled"
        start = getattr(op, "start", t.rx.tail)
        end = start + hit.end if hit and code == "ok" else min(t.rx.tail, start + MAX_WINDOW)
        chunk, gap = t.rx.slice(start, end)
        try:
            decoded = chunk.decode(op.encoding)
        except UnicodeError:
            decoded = None
        masks = t.rx.hidden(start, end)
        if masks:
            chunk, decoded = b"", None
        if (
            code == "cancelled"
            and wire is None
            and op.ready_at is not None
            and hasattr(op, "start")
            and op.budget.phase
        ):
            t.continuation = op
        unknown = written is None or bool(written) and code != "ok"
        if unknown:
            # 迟到无关联号的应答不可被下一条命令消费。核实后须重新开轮。
            t.unsynced = True
            t.uncertain = True
        self._event(t, "finish", code=code, start=start, end=end, operation=op.id)
        t.history.append(
            {"operation": op.id, "code": code, "start": start, "end": end, "written": written}
        )
        del t.history[:-16]
        return {
            "ok": code == "ok",
            "code": code,
            "also": list(causes[1:]),
            "cancelled_at": op.cancelled,
            "task": t.id,
            "operation": op.id,
            "epoch": t.epoch,
            "phase": op.budget.phase,
            "times": op.budget.events,
            "elapsed_ms": now - op.budget.started,
            "limits": op.budget.limits,
            "planned": len(wire or b""),
            "written": written,
            "effect": "unknown" if unknown else ("local_write_only" if written else "none"),
            "start": start,
            "end": end,
            "missing": gap,
            "masked": masks,
            "hex": chunk.hex(),
            "next": end,
            "text": decoded,
            "branch": hit.branch if hit else -1,
            "parts": hit.parts if hit else (),
            "match_start": start + hit.start if hit and hit.start >= 0 else None,
            "evidence": "incomplete" if gap or masks or (t.capture and t.capture.error) else "buffer",
            "recovery": "reopen_after_check" if t.unsynced else "none",
        }

    async def _run(self, t, op, wire, rule, a):
        """@brief 先固定起点，再复核代次并写入。等待只按有效目标推进。"""
        budget = op.budget
        now = self.clock()
        if self.physical:
            t.driver.drain()
            ensure(t.driver.ready(), "disconnected")
        start = getattr(op, "start", a.get("start", t.rx.tail))
        ensure(0 <= start <= t.rx.tail, "range")
        ensure(not t.unsynced, "resync_required")
        op.start = start
        t.lease.check(op.grant, now)
        if budget.expired(now) or op.cancelled is not None:
            return self._finish(t, op, wire, 0, "cancelled", now)
        written = 0
        if wire is not None:
            if self.physical:
                self.access.allow(t, wire)
            else:
                ensure(wire in self.test_actions, "action_denied")
            t.lease.check(op.grant, self.clock())
            if t.lease.human_until is not None:
                raise Refusal("paused")
            budget.enter("write", self.clock())
            t.writing = True
            try:
                self._event(t, "tx_attempt", start=t.tx, hex=wire.hex())
                # 任何可能耗时的准备之后重新检查，已过期时不得进入驱动。
                now = self.clock()
                t.lease.check(op.grant, now)
                if budget.expired(now):
                    return self._finish(t, op, wire, 0, "write_timeout", now)
                if self.physical:
                    t.active_write = op.id

                    def check():
                        """@brief 线程实际写入前再次核实授权，旧队列与已撤销任务不能写。"""
                        self.access.allow(t, wire, commit=True)
                        current = self.clock()
                        ensure(
                            t.lease.grant == op.grant
                            and current < min(t.lease.hard, t.lease.expires)
                            and not t.draining,
                            "control_lost",
                        )
                        ensure(op.cancelled is None, "cancelled")

                    def remaining():
                        """@brief 写调用同时受本阶段和总截止约束。"""
                        return min(budget.total, budget.deadline) - self.clock()

                    written, reason = await t.driver.transmit(wire, check, remaining)
                    if reason:
                        return self._finish(t, op, wire, written, reason, self.clock())
                else:
                    written = t.driver.write(wire, lambda data: self.receive(t, data))
            except OSError:
                written = None
                return self._finish(t, op, wire, None, "write_unknown", self.clock())
            finally:
                t.writing = False
                t.active_write = None
                if written is not None:
                    t.tx += written
                self._event(t, "tx_result", written=written, end=t.tx)
            now = self.clock()
            t.lease.refresh(now)
            if t.lease.grant != op.grant:
                return self._finish(t, op, wire, written, "control_lost", now)
            if written != len(wire):
                return self._finish(t, op, wire, written, "short_write", now)
            if budget.expired(now) or rule is None or op.cancelled is not None:
                return self._finish(t, op, wire, written, "ok", now)
        if "continue_from" not in a:
            budget.enter("first", now)
            op.ready_at = now
        if start < t.rx.tail and not op.events and "continue_from" not in a:
            op.events.append((now, t.rx.tail))
        enc = a.get("encoding", "utf-8")
        while True:
            t.wake.clear()
            # 使用已记录的到达时刻，不能让事件循环晚唤醒颠倒成功和超时。
            if t.draining:
                return self._finish(t, op, wire, written, "disconnected", self.clock())
            if t.capture and t.capture.error:
                return self._finish(t, op, wire, written, "capture_incomplete", self.clock())
            if op.overflow:
                return self._finish(t, op, wire, written, "event_overflow", self.clock())
            while op.events:
                at, tail = op.events.pop(0)
                when = max(at, op.ready_at)
                if budget.expired(when) or (op.cancelled is not None and op.cancelled <= when):
                    return self._finish(t, op, wire, written, "cancelled", when)
                t.lease.refresh(when)
                if t.lease.grant != op.grant:
                    return self._finish(t, op, wire, written, "control_lost", when)
                if tail - start > MAX_WINDOW:
                    return self._finish(t, op, wire, written, "search_limit", when)
                if t.rx.hidden(start, tail):
                    return self._finish(t, op, wire, written, "redacted", when)
                data, gap = t.rx.slice(start, tail)
                if gap:
                    return self._finish(t, op, wire, written, "gap", when)
                try:
                    if rule["kind"] == "regex" or "items" in rule:
                        hit = await asyncio.to_thread(match, data, rule, enc)
                    else:
                        hit = match(data, rule, enc)
                except Refusal as problem:
                    return self._finish(t, op, wire, written, str(problem), when)
                except UnicodeError:
                    return self._finish(t, op, wire, written, "invalid_response", when)
                if hit.end >= 0:
                    return self._finish(t, op, wire, written, "ok", when, hit)
                if hit.progress > op.progress:
                    op.progress = hit.progress
                    budget.enter("gap", when)
            current = self.clock()
            if budget.expired(current) or op.cancelled is not None:
                return self._finish(t, op, wire, written, "cancelled", current)
            t.lease.refresh(current)
            if t.lease.grant != op.grant:
                return self._finish(t, op, wire, written, "control_lost", current)
            try:
                await asyncio.wait_for(
                    t.wake.wait(), min(0.1, (min(budget.total, budget.deadline) - current) / 1000)
                )
            except TimeoutError:
                # 下一轮优先检查已经到达的串口事件。
                continue
