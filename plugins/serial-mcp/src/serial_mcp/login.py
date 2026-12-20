"""保护单次别名登录。工具参数、事件和诊断只含状态，失败后旧连接不能继续发送。"""

import asyncio
from contextlib import suppress

from .approval import credential
from .runtime import Refusal, ensure, identity
from .stream import Budget


class PrivateReply:
    """仅在登录期间持有的有限接收窗口，不暴露给一般读者。"""

    def __init__(self):
        """@brief 每个阶段重新开始，防止旧提示满足下一步。"""
        self.tail = bytearray()
        self.overflow = False

    def feed(self, data):
        """@brief 超过窗口停止判断，不能截去拒绝行后误判登录成功。"""
        if len(self.tail) + len(data) > 4096:
            self.overflow = True
        else:
            self.tail.extend(data)

    def clear(self):
        """@brief 用完及时释放本地临时明文，禁止日志及异常引用。"""
        self.tail.clear()

    def verify(self, expected, deny):
        """@brief 只接受边界明确的终止提示，拒绝行优先。"""
        ensure(not self.overflow and deny not in self.tail, "authentication_rejected")
        # 允许换行和分包。遇到账号、口令回显或未知文本时立即中止，不能继续取下一项凭据。
        pending = self.tail.lstrip(b"\r\n")
        ensure(expected.startswith(pending), "authentication_rejected")
        return pending == expected


async def login(service, t, actor, grant, args):
    """@brief 受控一次性登录。@pre 已核实工位、角色、启动模式、本轮起点和账户提示。"""
    from .service import Operation

    policy = service.access.current(t).get("login")
    ensure(policy and args["credential"] == policy["alias"] and not t.attempted, "credential_scope")
    ensure(not t.pending and not t.unsynced and t.lease.human_until is None, "pending")
    ensure(args.get("epoch") == t.epoch and "start" in args, "epoch_required")
    start = args["start"]
    recent, gap = t.rx.slice(start, t.rx.tail)
    first = policy["account"].encode()
    ensure(not gap and (recent == first or recent.endswith(b"\n" + first)), "account_prompt")
    budget = Budget(service.clock(), args)
    op = Operation(args.get("operation", identity()), actor, grant, budget)
    ensure(0 < len(op.id) <= 64, "operation")
    fetch = service.vault or credential
    # 先封锁分流，随后才取用账户和口令。无法确认收尾时整轮继续遮蔽。
    t.masked = t.attempted = True
    t.pending[op.id] = op
    t.protected = PrivateReply()
    service.redact(t, 1)
    service._event(t, "authentication_start", masked=True)
    outcome = "authentication_stopped"

    def check():
        """@brief 每次取用与实写都独立复核，不能借上一阶段授权继续。"""
        service.access.current(t)
        now = service.clock()
        ensure(
            not t.draining and t.lease.grant == grant and now < min(t.lease.expires, t.lease.hard),
            "control_lost",
        )
        ensure(op.cancelled is None, "cancelled")
        if budget.expired(now):
            raise Refusal(budget.expired(now)[0])

    try:
        for phase, next_prompt in (("account", "password"), ("password", "success")):
            check()
            secret = fetch(policy["alias"], phase)
            ensure(
                isinstance(secret, str) and secret and secret.isprintable(), "authentication_stopped"
            )
            wire = (secret + policy["ending"]).encode()
            # 敏感写入不复用通用发送事件，也不记录长度。
            t.protected.clear()
            budget.enter("write", service.clock())
            t.writing = True
            t.active_write = op.id
            try:
                count, err = await t.driver.transmit(
                    wire, check, lambda: min(budget.total, budget.deadline) - service.clock()
                )
                check()
                ensure(not err and count == len(wire), "authentication_stopped")
            finally:
                t.writing = False
                t.active_write = None
                del wire, secret
            budget.enter("first", service.clock())
            while True:
                t.wake.clear()
                check()
                if t.protected.verify(policy[next_prompt].encode(), policy["reject"].encode()):
                    break
                with suppress(TimeoutError):
                    await asyncio.wait_for(t.wake.wait(), 0.02)
        check()
        outcome = "authenticated"
        t.masked = False
    except Refusal as exc:
        if str(exc) in {
            "cancelled",
            "total_timeout",
            "write_timeout",
            "first_timeout",
            "authentication_rejected",
            "control_lost",
        }:
            outcome = str(exc)
    except Exception:  # noqa: BLE001 - 原凭据提供方异常不允许回传
        outcome = "authentication_stopped"
    finally:
        t.protected.clear()
        t.protected = None
        t.pending.pop(op.id, None)
        if t.masked:
            t.unsynced = t.uncertain = True
        service._event(t, "authentication_end", outcome=outcome, masked=True)
        t.wake.set()
    return {
        "ok": not t.masked,
        "code": outcome,
        "operation": op.id,
        "task": t.id,
        "epoch": t.epoch,
        "protected": True,
        "recovery": "release_and_verify" if t.masked else "none",
    }
