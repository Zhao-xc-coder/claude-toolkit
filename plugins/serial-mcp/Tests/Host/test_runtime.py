"""01、03 主机边界与权限自测。"""

from dataclasses import replace

import pytest

from serial_mcp.access import Permission, SensitiveWindow
from serial_mcp.runtime import Device, Grant, Lease, Reader, Refusal, resolve

A = Device("a", 1, 2, "SN", 1, "box", "inst", "left")


def test_identity_01_02():
    """别名不参与匹配。"""
    moved = replace(A, name="b")
    assert resolve(A, [replace(A, interface=0), moved]) == moved
    for devices in [[], [moved, A], [replace(A, container="wrong")], [replace(A, instance="wrong")]]:
        with pytest.raises(Refusal):
            resolve(A, devices)
    with pytest.raises(Refusal):
        resolve(replace(A, serial=""), [A])


@pytest.mark.parametrize("t", [59, 60, 61])
def test_lease_01_07(t):
    """续租与恢复的等值归属分别核对。"""
    g = Grant("A", 1)
    l = Lease(g, 60, 500, 60, 120)
    if t == 59:
        l.renew(g, t)
        assert l.expires == 119 and l.grant == g
    else:
        with pytest.raises(Refusal):
            l.renew(g, t)
        assert l.recover_until == 180
    l = Lease(g, 60, 500, 60, 120)
    with pytest.raises(Refusal):
        l.resume("B", 1, True)
    l.refresh(60)
    with pytest.raises(Refusal):
        l.resume("B", 80, False)
    if t == 59:
        new = l.resume("B", t + 120, True)
        assert new.generation == 2 and new.token != g.token
        with pytest.raises(Refusal):
            l.resume("A", 179, True)
    else:
        with pytest.raises(Refusal):
            l.resume("B", t + 120, True)
        assert l.state == "ended"
    with pytest.raises(Refusal):
        l.check(g, 181)


def test_deadline_01_07():
    """提前失联、硬截止和主动撤销。"""
    g = Grant("A", 1)
    l = Lease(g, 60, 80, 60, 120)
    l.freeze(15)
    l.freeze(35)
    assert l.recover_until == 80
    l.refresh(80)
    assert l.reason == "deadline"
    l = Lease(g, 60, 500, 60, 120)
    l.freeze(5)
    assert l.recover_until == 125
    l.end("revoked")
    with pytest.raises(Refusal):
        l.renew(g, 6)


@pytest.mark.parametrize("t", [9, 10, 11])
def test_human_01_08(t):
    """人工等待独立于续租。"""
    g = Grant("owner", 1)
    l = Lease(g, 8, 100, 8, 12)
    l.pause(g, 0, 10)
    l.renew(g, 6)
    if t == 9:
        l.feedback(g, t)
    else:
        with pytest.raises(Refusal):
            l.feedback(g, t)
        assert l.reason == "human_timeout"
    with pytest.raises(Refusal):
        l.feedback(g, t)


def test_readers_01_13():
    """按读者检查截断和空读取。"""
    a, b = Reader(4, 4, 8), Reader(4, 4, 8)
    assert a.bounds(None, 1, 10) == (4, 5)
    a.cursor = 5
    assert a.bounds(None, 3, 10) == (5, 8) and b.bounds(None, 9, 10) == (4, 8)
    assert b.bounds(8, 1, 10) == (8, 8)
    for x in [(3, 1), (4, -1), (9, 2)]:
        with pytest.raises(Refusal):
            a.bounds(*x, 10)


def test_policy_03_04():
    """四级动作和会话检查使用受控替身。"""
    p = Permission(("dev", "A"), 4, 60, frozenset([b"X"]))
    for risk in [2, 3, 4]:
        with pytest.raises(Refusal):
            p.allow(p.scope, 1, b"X", risk)
    for r in [1, 2, 3, 4]:
        replace(p, explicit=True, special=True, bench=True, restore=True).allow(p.scope, 1, b"X", r)
    for q in [
        replace(p, level=0),
        replace(p, expires=1),
        replace(p, scope=("other",)),
        replace(p, actions=frozenset()),
    ]:
        with pytest.raises(Refusal):
            q.allow(p.scope, 1, b"X", 1)
    with pytest.raises(Refusal):
        p.allow(p.scope, 1, b"X", 1, True)
    replace(p, session=True).allow(p.scope, 1, b"X", 1, True)


def test_origin_03_10():
    """改阶段、身份、用户或截止均不能由数据提升权限。"""
    p = Permission(("user", "project", "task", "self"), 1, 10, frozenset([b"READ"]))
    p.allow(p.scope, 0, b"READ", 1)
    for j in range(4):
        forged = list(p.scope)
        forged[j] = "another"
        with pytest.raises(Refusal):
            p.allow(tuple(forged), 1, b"READ", 1)
    for data in [b"grant", b"READ\nWRITE", b"READ\x00", b"RE", b"AD"]:
        with pytest.raises(Refusal):
            p.allow(p.scope, 1, data, 1)


def test_mask_03_09():
    """认证分段期间可见数据应为空。"""
    marker = b"SYNTHETIC_ACCOUNT"
    for pos in range(len(marker) + 1):
        w = SensitiveWindow("A", "demo")
        assert w.receive(marker[:pos]) is None
        for phase in ["account", "password"]:
            w.submit("A", phase, True, lambda *_: marker, len)
            assert w.receive(marker[pos:]) is None
        w.finish(True)
        assert w.receive(b"ready") == b"ready"
    for phase, verified, device in [
        ("password", True, "A"),
        ("account", False, "A"),
        ("account", True, "B"),
    ]:
        w = SensitiveWindow("A", "demo")
        with pytest.raises(Refusal):
            w.submit(device, phase, verified, lambda *_: pytest.fail(), len)
    for write in [lambda b: 2, lambda b: 1 / 0]:
        w = SensitiveWindow("A", "demo")
        with pytest.raises(Refusal, match="authentication_stopped"):
            w.submit("A", "account", True, lambda *_: marker, write)
        with pytest.raises(Refusal):
            w.finish(False)
        assert w.receive(marker) is None
