"""使用本地固定授权，动作验证面向编码后的全部字节。模拟入口不连接系统凭据库。"""

from dataclasses import dataclass

from .runtime import ensure


@dataclass(frozen=True)
class Permission:
    scope: tuple
    level: int
    expires: int
    actions: frozenset[bytes]
    session: bool = False
    bench: bool = False
    restore: bool = False
    explicit: bool = False
    special: bool = False

    def allow(self, scope, now, wire, risk, session=False):
        """@brief 授权按服务端登记风险判断。@param wire 完整动作，不接收待拼接片段。"""
        # 白名单与作用域同时成立，查询和账户动作不能互相授权。
        ensure(self.scope == scope and now < self.expires and wire in self.actions, "action_denied")
        ensure(1 <= risk <= self.level <= 4, "role_denied")
        ensure(not session or self.session, "session_denied")
        if risk == 2:
            ensure(self.bench and self.restore, "bench_denied")
        if risk >= 3:
            ensure(self.explicit and (risk != 4 or self.special), "confirmation_required")


class SensitiveWindow:
    """受信代发流程的内存隔离边界。封锁期间没有日志、观察者或工具返回的原始分流。"""

    def __init__(self, scope, alias):
        """@brief 在接收任何敏感字节之前先封锁。"""
        # 输入只能来自本机别名，外部文本不能自发触发代发。
        self.scope, self.alias = scope, alias
        self.phase = "account"
        self.masked = True

    def receive(self, chunk):
        """@brief 整个窗口屏蔽，避免单独替换每块时泄露跨包片段。"""
        # 受限通道连长度也不发布。
        return None if self.masked else chunk

    def submit(self, scope, phase, verified, fetch, write):
        """@brief 已验证会话中的一次代发。@param fetch 本机取用回调。@param write 受控写入点。"""
        # 未知状态先锁死；失败不能带出原始异常或重试。
        expected = self.phase
        self.phase = "stopped"
        ensure(
            self.masked
            and verified
            and scope == self.scope
            and phase == expected
            and phase in ("account", "password"),
            "authentication_stopped",
        )
        ok = False
        try:
            secret = fetch(self.alias, phase)
            ok = bool(secret) and write(secret) == len(secret)
        except Exception:  # noqa: BLE001 - 隔离不可信输入，屏蔽原始异常内容
            # 原始异常可能含秘密，不能链接到调用者错误。
            ok = False
        ensure(ok, "authentication_stopped")
        self.phase = "password" if phase == "account" else "confirm"

    def finish(self, verified):
        """@brief 仅在确认认证成功且敏感回显已经结束后解除隔离。"""
        # 未知会话的迟到字节仍需隔离。
        self.masked = not (verified and self.phase == "confirm")
        self.phase = "stopped"
        ensure(not self.masked, "authentication_stopped")
