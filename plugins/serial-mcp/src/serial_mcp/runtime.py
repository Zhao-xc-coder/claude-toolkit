"""设备身份和任务生命周期。由服务事件循环串行修改，测试可注入整数毫秒。"""

import re
import time
from dataclasses import dataclass, field
from uuid import uuid4


class Refusal(Exception):
    """只携带可公开的错误类别，底层异常及敏感输入不得穿透接口。"""


def ensure(valid, code):
    """@brief 在修改状态前检查前置条件。@param valid 检查值。@param code 公开错误码。"""
    # 业务拒绝在工具边界转换，不能用可能被优化器移除的断言。
    if not valid:
        raise Refusal(code)


def milliseconds():
    """@brief 以单调毫秒比较同一服务内的所有期限。"""
    # 不使用可能被校时的墙钟。
    return time.monotonic_ns() // 1_000_000


def identity():
    """@brief 生成跨服务实例不复用的轮次或内部授权标识。"""
    # 任务号只用于定位，授权另有独立的凭据。
    return uuid4().hex


def port_name(value):
    """@brief 仅识别 Windows 本机 COM 正整数端口，拒绝路径、URL、前导零和非 ASCII 数字。"""
    if isinstance(value, str) and re.fullmatch(r"COM[1-9][0-9]*", value, re.IGNORECASE | re.ASCII):
        return value.upper()
    return None


@dataclass(frozen=True)
class Device:
    name: str
    vid: int | None
    pid: int | None
    serial: str
    interface: int | None
    container: str = ""
    instance: str = ""
    location: str = ""

    @property
    def key(self):
        """@brief 稳定模式使用硬件身份。无序列号只按本次选择的端口隔离。"""
        # 同一复合设备的两个串口也必须分别仲裁。
        if not self.serial:
            return "port", self.name
        return self.vid, self.pid, self.serial, self.interface


def resolve(bound, inventory):
    """@brief 仅选择标识唯一且可交叉核对的接口。@param bound 已确认样本。@param inventory 枚举快照。"""
    # 缺失、冲突和重复都不能降级按 COM 号自动连接。
    ensure(bound.serial and bound.vid and bound.pid and bound.interface is not None, "identity_missing")
    matches = [d for d in inventory if d.key == bound.key]
    ensure(matches, "device_absent")
    ensure(len(matches) == 1, "ambiguous_device")
    d = matches[0]
    for a, b in [(bound.container, d.container), (bound.instance, d.instance)]:
        ensure(not a or a == b, "identity_conflict")
    return d


@dataclass(frozen=True)
class Grant:
    owner: str
    generation: int
    token: str = field(default_factory=identity, repr=False)


@dataclass
class Lease:
    """单任务一份租约。截止恰好相等时先作废旧权，不能等待定时器触发。"""

    grant: Grant | None
    expires: int
    hard: int
    ttl: int = 60_000
    grace: int = 120_000
    generation: int = 1
    state: str = "active"
    recover_until: int = 0
    human_until: int | None = None
    reason: str = ""

    def end(self, reason):
        """@brief 终止任务，主动结束不能再进入失联保留窗。"""
        # 先解除控制凭据，关联监听由上层另行收尾。
        self.grant = None
        self.state = "ended"
        self.reason = reason

    def refresh(self, now):
        """@brief 将过期事件归算到实际截止点。@param now 服务端毫秒。"""
        # 硬截止及人工超时不能被后来一次续租或恢复延长。
        if self.state == "ended":
            return
        if now >= self.hard:
            self.end("deadline")
        elif self.human_until is not None and now >= self.human_until:
            self.end("human_timeout")
        elif self.state == "active" and now >= self.expires:
            self.freeze(self.expires)
        if self.state == "frozen" and now >= self.recover_until:
            self.end("expired")

    def freeze(self, when):
        """@brief 执行者明确失联时允许提前冻结，不得延迟已过期的窗口。"""
        # 重复的断开通知不能重置恢复窗口。
        if self.state == "active":
            self.state = "frozen"
            self.grant = None
            self.recover_until = min(self.hard, min(when, self.expires) + self.grace)

    def check(self, grant, now):
        """@brief 校验本次动作保存的权限快照，写入前必须再次调用。"""
        # 重新取得同编号任务也不能沿用旧队列。
        self.refresh(now)
        ensure(grant is not None and self.grant == grant, "control_denied")

    def renew(self, grant, now):
        """@brief 按续租提交时刻计算新截止，不叠加未用余额。"""
        # 检查和修改之间没有等待点。
        self.check(grant, now)
        self.expires = min(now + self.ttl, self.hard)

    def resume(self, owner, now, verified):
        """@brief 核实后仅一次换代。@param verified 由受信服务核对设备与未决状态的结论。"""
        # 只有丢失执行者的旧任务可恢复。
        self.refresh(now)
        ensure(self.state == "frozen" and verified, "resume_denied")
        self.generation += 1
        self.grant = Grant(owner, self.generation)
        self.state = "active"
        self.expires = min(now + self.ttl, self.hard)
        return self.grant

    def pause(self, grant, now, duration):
        """@brief 在独占任务上开始有截止的人工步骤。"""
        # 人工等待不会停止续租或自动延长会话。
        self.check(grant, now)
        ensure(duration > 0 and self.human_until is None, "invalid_pause")
        self.human_until = min(now + duration, self.hard)

    def feedback(self, grant, now):
        """@brief 接受一次及时反馈，设备状态仍须另行采样。"""
        # 到期和重复反馈都不能触发下一条命令。
        self.check(grant, now)
        ensure(self.human_until is not None, "not_waiting")
        self.human_until = None


@dataclass
class Reader:
    start: int
    cursor: int
    end: int | None = None

    def bounds(self, offset, limit, tail):
        """@brief 计算读者有权查看的半开范围，不移动其他人的位置。"""
        # 只在读取成功后由调用方更新 cursor。
        a = self.cursor if offset is None else offset
        b = tail if self.end is None else min(tail, self.end)
        ensure(self.start <= a <= b and limit > 0, "range_denied")
        return a, min(b, a + limit)
