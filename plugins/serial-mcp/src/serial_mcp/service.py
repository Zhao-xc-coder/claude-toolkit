"""当前用户的共享服务。所有可变任务状态只在同一个 asyncio 循环内提交。"""

import asyncio
import json
from dataclasses import asdict, dataclass, field

from .access import Permission
from .contract import TOOLS, info, validate
from .runtime import Device, Grant, Lease, Reader, Refusal, ensure, identity, milliseconds, resolve
from .storage import Journal, atom, safe_dir, stamp
from .stream import MAX_WINDOW, Budget, Ring, check_rule, encode, match

# 这是隔离模拟器仅有的动作。没有将字符串转交给外部程序或真实设备的路径。
VECTOR = bytes.fromhex("00 55 AA 00 FF 7E 00")
FIXTURES = {
    b"PING": b"PONG\r\n",
    b"PING\r\n": b"PONG\r\n",
    b"SILENT": b"",
    b"SPLIT": b"OK\r\nNEXT",
    b"PART": b"HE",
    b"FAIL": b"ERR ARGS\r\n",
    VECTOR: VECTOR,
}


class Simulated:
    """独立的内存端点。可在单测替换驱动以注入短写与迟到事件。"""

    def __init__(self):
        """@brief 测试只记录动作次数，不记录敏感输入。"""
        self.writes = 0

    def open(self, device, settings):
        """@brief 打开内存端点，不枚举也不触碰系统设备。"""
        self.opened = True

    def ready(self):
        """@brief 模拟驱动的就绪屏障，后续测试可独立注入失败。"""
        return self.opened

    def close(self):
        """@brief 关闭本轮内存端点。"""
        self.opened = False

    def write(self, data, receive):
        """@brief 在返回本地写入事实前允许先收到应答。"""
        self.writes += 1
        reply = FIXTURES[data]
        if reply:
            receive(reply)
        return len(data)


@dataclass
class Task:
    id: str
    epoch: str
    device: Device
    lease: Lease
    driver: Simulated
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


@dataclass
class Operation:
    id: str
    actor: str
    grant: Grant
    budget: Budget
    cancelled: int | None = None
    events: list = field(default_factory=list)
    overflow: bool = False


class Service:
    """后台仲裁器，Windows 管道适配器和单元测试调用相同入口。"""

    def __init__(self, store, clock=milliseconds, driver=Simulated, ttl=60000, grace=120000):
        """@brief 将模拟清单、租约及日志根限定在一个服务实例。"""
        self.store, self.clock, self.factory = store, clock, driver
        self.ttl, self.grace = ttl, grace
        self.instance = identity()
        self.devices = [Device("SIM-" + n, 1, 2, n, 0, "box" + n) for n in "AB"]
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
        return not self.clients and not self.tasks and now - self.activity >= idle

    def disconnect(self, t):
        """@brief 由驱动报告连接中断。切断匹配，保留旧轮缺口，重开需重新申请。"""
        if self.owners.get(t.device.key) != t.id or t.draining:
            return
        t.draining = True
        t.lease.end("disconnected")
        self._event(t, "disconnect", end=t.rx.tail)
        if t.capture:
            t.capture.error = t.capture.error or "interrupted"
            self._close_capture(t)
        t.wake.set()
        self.sweep()

    def _event(self, t, kind, **details):
        """@brief 保存原始方向与位置。审计仅存类型、操作号和必要的非敏感元数据。"""
        t.seq += 1
        if t.capture:
            t.capture.append(
                dict(
                    task=t.id,
                    seq=t.seq,
                    epoch=t.epoch,
                    at=stamp(),
                    ms=self.clock(),
                    kind=kind,
                    **details,
                )
            )

    def receive(self, t, data):
        """@brief 将一次接收分发给缓冲和记录，结束轮次的迟到数据直接忽略。"""
        # 防止一个已关闭端点的回调污染新连接。
        if t.draining or self.owners.get(t.device.key) != t.id:
            return
        a, b = t.rx.append(data)
        t.last_rx = self.clock()
        for op in t.pending.values():
            if hasattr(op, "start"):
                if len(op.events) < 4096:
                    op.events.append((t.last_rx, b))
                else:
                    op.overflow = True
        self._event(t, "rx", start=a, end=b, hex=data.hex())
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
            journal.seal()
        except (OSError, Refusal):
            journal.error = "seal_failed"
        t.capture = None
        t.until = 0
        record = {
            "task": t.id,
            "directory": str(journal.root),
            "last_saved": journal.last,
            "issue": journal.error,
            "files": [str(x) for x in journal.files],
            "run_bytes": self._run_size(journal.files),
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
            if old != t.lease.state:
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
                self.owners.pop(t.device.key, None)
                del self.tasks[t.id]
                for pair in list(self.grants):
                    if pair[1] == t.id:
                        del self.grants[pair]

    def visible(self, t, actor):
        """@brief 只报告公开的模拟任务信息，绝不将授权标识返回给模型。"""
        return {
            "task": t.id,
            "epoch": t.epoch,
            "device": t.device.name,
            "params": t.settings,
            "state": t.lease.state,
            "generation": t.lease.generation,
            "control": bool(t.lease.grant and t.lease.grant.owner == actor),
            "expires": t.lease.expires,
            "restore_before": t.lease.recover_until,
            "ready": not t.draining,
            "earliest": t.rx.start,
            "tail": t.rx.tail,
            "uncertain": t.uncertain,
            "unsynced": t.unsynced,
            "capture_until": t.until,
            "capture_issue": t.capture.error if t.capture else None,
        }

    def _open(self, actor, a):
        """@brief 在同一事件循环片段内完成解析、构造端点和注册，失败不留占用。"""
        ensure(self.enabled, "upgrade_pending")
        bound = self.bindings.get(a["device"])
        ensure(bound, "device_absent")
        d = resolve(bound, self.devices)
        ensure(d.key not in self.owners, "busy")
        settings = {
            "baud": a.get("baud", 115200),
            "data_bits": a.get("data_bits", 8),
            "parity": a.get("parity", "N"),
            "stop_bits": a.get("stop_bits", 1),
            "flow": a.get("flow", False),
        }
        ensure(
            0 < settings["baud"] <= 4_000_000
            and settings["data_bits"] in [7, 8]
            and settings["parity"] in ["N", "E", "O"]
            and settings["stop_bits"] in [1, 2],
            "configuration",
        )
        duration = a.get("duration_ms", 900000)
        ensure(0 < duration <= 3_600_000, "duration")
        now = self.clock()
        grant = Grant(actor, 1)
        lease = Lease(grant, now + min(duration, self.ttl), now + duration, self.ttl, self.grace)
        t = Task(identity(), identity(), d, lease, self.factory(), settings)
        try:
            t.driver.open(d, settings)
            ensure(t.driver.ready(), "not_ready")
        except Exception:
            # 已分配驱动负责撤回部分打开的资源。关闭不确定时隔离登记。
            try:
                t.driver.close()
            except OSError:
                t.draining = t.uncertain = True
                t.lease.end("close_failed")
                self.tasks[t.id] = t
                self.owners[d.key] = t.id
            raise
        t.readers[actor] = Reader(0, 0)
        self.tasks[t.id] = t
        self.owners[d.key] = t.id
        self.grants[actor, t.id] = grant
        return self.visible(t, actor)

    def _read(self, actor, t, a, export):
        """@brief 观察者只在授权区间读取。导出不影响现有游标。"""
        ensure(a.get("epoch", t.epoch) == t.epoch, "stale_epoch")
        r = t.readers.get(actor)
        ensure(r is not None, "reader_denied")
        limit = a["end"] - a["start"] if export else a.get("limit", 4096)
        ensure(0 < limit <= MAX_WINDOW, "read_limit")
        start, end = r.bounds(a.get("start"), limit, t.rx.tail)
        if export:
            ensure(end == a["end"], "range_denied")
        chunk, gap = t.rx.slice(start, end)
        payload = {
            "task": t.id,
            "epoch": t.epoch,
            "start": start,
            "end": end,
            "next": end,
            "missing": gap,
            "hex": chunk.hex(),
            "complete": not gap,
            "data_start": end - len(chunk),
        }
        if export:
            folder = safe_dir(self.store.home / "exports")
            folder.mkdir(exist_ok=True)
            dest = folder / (identity() + ".json")
            atom(dest, payload)
            return {"file": str(dest), "start": start, "end": end, "missing": gap, "complete": not gap}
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
        except OSError:
            result = {"ok": False, "code": "storage_or_driver"}
        # 仅允许类别和受控标识进入内存审计。设备内容不触发工具。
        self.audit.append((self.clock(), name if name in TOOLS else "internal", result["code"]))
        del self.audit[:-500]
        self.sweep()
        return result

    async def _dispatch(self, actor, name, a):
        """@brief 首先处理无需端口的动作，随后按任务角色收窄权限。"""
        if name == "info":
            return info(self.instance, a.get("require", []))
        if name == "list":
            return {
                "devices": [
                    asdict(d)
                    for d in self.devices
                    if all(a.get(k, getattr(d, k)) == getattr(d, k) for k in ("vid", "pid"))
                ]
            }
        if name == "tasks":
            return {"tasks": [self.visible(t, actor) for t in self.tasks.values()]}
        if name == "storage_status":
            return self.store.status() | {"completed": list(self.completed)}
        if name == "storage_cleanup":
            return self.store.cleanup(actor, a.get("preview_id"))
        if name == "bind":
            key = a["alias"]
            ensure(isinstance(key, str) and key.isidentifier() and len(key) <= 48, "alias")
            target = next((d for d in self.devices if d.name == a["device"]), None)
            ensure(target, "device_absent")
            old = self.bindings.get(key)
            ensure(not old or old.key not in self.owners, "busy")
            updated = self.bindings | {key: target}
            atom(self.binding_file, {k: asdict(v) for k, v in updated.items()})
            self.bindings = updated
            return {"alias": key, "previous": old.name if old else None, "device": target.name}
        if name == "acquire":
            return self._open(actor, a)
        if name in {"_renew", "_exit"}:
            for t in list(self.tasks.values()):
                if name == "_exit":
                    t.readers.pop(actor, None)
                if t.lease.grant and t.lease.grant.owner == actor:
                    if name == "_renew":
                        t.lease.renew(self._valid(t, actor), self.clock())
                    else:
                        t.lease.freeze(self.clock())
                        t.wake.set()
            if name == "_exit":
                self.store.previews.pop(actor, None)
            return {}
        t = self.tasks.get(a["task"])
        ensure(t, "unknown_task")
        if name == "status":
            return self.visible(t, actor)
        if name == "observe":
            # 主机模拟域只含公开夹具，同一用户的其他入口可以只读观察。
            ensure(not t.lease.grant or actor != t.lease.grant.owner, "already_controller")
            start = a.get("start", t.rx.tail)
            end = a.get("end")
            ensure(
                0 <= start <= t.rx.tail and (end is None or start <= end <= t.rx.tail), "range_denied"
            )
            t.readers[actor] = Reader(start, start, end)
            return {"task": t.id, "epoch": t.epoch, "cursor": start}
        if name in {"read", "export"}:
            return self._read(actor, t, a, name == "export")
        if name == "resume":
            # 重新绑定、未知副作用和未结束写入都必须先在现场核实。
            ok = (
                a["epoch"] == t.epoch
                and a["device"] == t.device.name
                and not t.uncertain
                and not t.pending
                and not t.unsynced
                and not t.writing
                and resolve(t.device, self.devices) == t.device
            )
            grant = t.lease.resume(actor, self.clock(), ok)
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
            return {"task": t.id, "epoch": t.epoch, "start": t.rx.tail, "ms": self.clock()}
        if name == "release":
            t.lease.end("released")
            self._event(t, "release")
            t.wake.set()
            t.readers.pop(actor, None)
            return {
                "control": False,
                "retained": bool(t.capture or t.pending or t.writing),
                "recovery": "unknown" if t.uncertain else "no_pending_control",
            }
        if name == "capture":
            ensure(not t.capture and 0 < a["duration_ms"] <= 86_400_000, "capture_state")
            t.capture = Journal(self.store, t.id, a.get("mode", "continuous"))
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
                "directory": str(t.capture.root),
                "storage": self.store.status(),
            }
        if name == "cancel":
            op = t.pending.get(a.get("operation"))
            ensure(op and op.grant == grant, "unknown_operation")
            if op.cancelled is None:
                op.cancelled = self.clock()
            t.wake.set()
            return {"operation": op.id, "cancellation_requested": True}
        return await self._operate(t, actor, grant, name, a)

    async def _operate(self, t, actor, grant, name, a):
        """@brief 受理时启动总时钟。每口仅一项未决控制动作，排队也可取消。"""
        budget = Budget(self.clock(), a)
        op = Operation(a.get("operation", identity()), actor, grant, budget)
        ensure(isinstance(op.id, str) and 0 < len(op.id) <= 64 and op.id not in t.pending, "operation")
        rule = a.get("match")
        enc = a.get("encoding", "utf-8")
        if name != "send":
            check_rule(rule, enc)
        wire = None
        if name != "wait":
            wire = encode(a["data"], a.get("format", "text"), enc, a.get("ending", ""))
        ensure(a.get("epoch", t.epoch) == t.epoch, "stale_epoch")
        t.pending[op.id] = op
        # 锁内只运行当前控制操作，读取及取消不依赖此锁。
        try:
            while t.queue.locked():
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
        unknown = written is None or bool(written) and code != "ok"
        if unknown:
            # 迟到无关联号的应答不可被下一条命令消费。模拟器重新开轮后才能继续。
            t.unsynced = True
            t.uncertain = True
        self._event(t, "finish", code=code, start=start, end=end)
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
            "hex": chunk.hex(),
            "next": end,
            "branch": hit.branch if hit else -1,
            "parts": hit.parts if hit else (),
            "match_start": start + hit.start if hit and hit.start >= 0 else None,
            "evidence": "incomplete" if gap or (t.capture and t.capture.error) else "buffer",
            "recovery": "reopen_after_check" if t.unsynced else "none",
        }

    async def _run(self, t, op, wire, rule, a):
        """@brief 先固定起点，再复核代次并写入。等待只按有效目标推进。"""
        budget = op.budget
        now = self.clock()
        start = a.get("start", t.rx.tail)
        ensure(0 <= start <= t.rx.tail, "range")
        ensure(not t.unsynced, "resync_required")
        op.start = start
        t.lease.check(op.grant, now)
        if budget.expired(now) or op.cancelled is not None:
            return self._finish(t, op, wire, 0, "cancelled", now)
        written = 0
        if wire is not None:
            # 模拟域的设备、任务和白名单由服务决定，不能由工具参数增加动作。
            scope = (t.id, t.device.key, op.grant.generation)
            permission = Permission(scope, 1, t.lease.hard, frozenset(FIXTURES))
            permission.allow(scope, now, wire, 1)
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
                written = t.driver.write(wire, lambda data: self.receive(t, data))
            except OSError:
                return self._finish(t, op, wire, None, "write_unknown", self.clock())
            finally:
                t.writing = False
            now = self.clock()
            if written is not None:
                t.tx += written
                self._event(t, "tx_result", written=written, end=t.tx)
            t.lease.refresh(now)
            if t.lease.grant != op.grant:
                return self._finish(t, op, wire, written, "control_lost", now)
            if written != len(wire):
                return self._finish(t, op, wire, written, "short_write", now)
            if budget.expired(now) or rule is None or op.cancelled is not None:
                return self._finish(t, op, wire, written, "ok", now)
        budget.enter("first", now)
        if start < t.rx.tail and not op.events:
            op.events.append((now, t.rx.tail))
        progress = 0
        enc = a.get("encoding", "utf-8")
        while True:
            t.wake.clear()
            # 使用已记录的到达时刻，不能让事件循环晚唤醒颠倒成功和超时。
            if t.draining:
                return self._finish(t, op, wire, written, "disconnected", self.clock())
            if op.overflow:
                return self._finish(t, op, wire, written, "event_overflow", self.clock())
            while op.events:
                at, tail = op.events.pop(0)
                when = max(at, now)
                if budget.expired(when) or (op.cancelled is not None and op.cancelled <= when):
                    return self._finish(t, op, wire, written, "cancelled", when)
                if tail - start > MAX_WINDOW:
                    return self._finish(t, op, wire, written, "search_limit", when)
                data, gap = t.rx.slice(start, tail)
                if gap:
                    return self._finish(t, op, wire, written, "gap", when)
                try:
                    hit = match(data, rule, enc)
                except Refusal as problem:
                    return self._finish(t, op, wire, written, str(problem), when)
                except UnicodeError:
                    return self._finish(t, op, wire, written, "invalid_response", when)
                if hit.end >= 0:
                    return self._finish(t, op, wire, written, "ok", when, hit)
                if hit.progress > progress:
                    progress = hit.progress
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
