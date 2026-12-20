"""授权与时序的确定性驱动。没有系统串口和凭据库回退路径。"""

import asyncio
import html
import secrets
from dataclasses import asdict

import pytest
from test_physical import A, B, forbid_real_devices, profile  # noqa: F401

from serial_mcp.approval import check_profile
from serial_mcp.runtime import Refusal
from serial_mcp.service import Service
from serial_mcp.storage import Store

LOGIN = {
    "mode": "application",
    "alias": "isolated",
    "ending": "\r\n",
    "account": "user?",
    "password": "key?",
    "success": "ready>",
    "reject": "DENIED",
}
SESSION = {"login": LOGIN, "trusted_station": True, "session": True}


class Port:
    """无操作系统句柄的驱动替身，实写前调用产品的复核屏障。"""

    def __init__(self):
        self.sent = []
        self.live = False
        self.response = None
        self.interrupted = False

    def open(self, device, settings):
        self.live = True

    def listen(self, loop, rx, lost):
        self.rx, self.lost = rx, lost

    def ready(self):
        return self.live

    def close(self):
        self.live = False

    def drain(self):
        pass

    def interrupt(self):
        self.interrupted = True

    async def transmit(self, data, check, remaining):
        check()
        assert remaining() > 0
        self.sent.append(data)
        if self.response:
            return await self.response(data)
        return len(data), None


class Harness:
    """两个授权域使用独立接口及任务，授予人由测试替换为本地身份。"""

    def __init__(self, path, **changes):
        self.ms = 0
        self.devices = [A, B]
        self.s = Service(
            Store(path, reserve=0), clock=lambda: self.ms, driver=Port, discover=lambda: self.devices
        )
        self.s.vault = lambda *a: pytest.fail("unexpected vault")
        self.record = profile(**changes)
        self.s.access.confirm(self.record, 300)

    async def open(self, who="A", alias="bench", device=A):
        assert (await self.s.call(who, "bind", {"alias": alias, "device": device.name}))["ok"]
        r = await self.s.call(who, "acquire", {"device": alias})
        assert r["ready"]
        self.t = self.s.tasks[r["task"]]
        return self.t

    async def call(self, verb, who="A", **args):
        return await self.s.call(who, verb, {"task": self.t.id, **args})


def test_role_03_04_05(tmp_path):
    """同一完整动作在两个阶段、两个执行者下核实权限与实写计数。"""

    async def run():
        for stage in ["dev", "verify"]:
            for role in [0, 1, 2, 3, 4]:
                queries = [{"text": x, "risk": 1} for x in ("help", "version", "diag")]
                controls = [
                    {"text": "led1", "risk": 2},
                    {"text": "off", "risk": 2},
                    {"text": "persist", "risk": 3, "confirmed": True},
                    {"text": "special", "risk": 4, "confirmed": True, "special": True},
                ]
                items = queries + controls
                h = Harness(
                    tmp_path,
                    stage=stage,
                    level=role,
                    actions=[x for x in items if x["risk"] <= role],
                    bench=True,
                    restore="off",
                )
                t = await h.open()
                assert (await h.call("observe", "B"))["ok"]
                approved = []
                for item in items:
                    data = item["text"]
                    assert not (await h.call("send", "B", data=data))["ok"]
                    assert (await h.call("send", data=data))["ok"] == (item["risk"] <= role)
                    if item["risk"] <= role:
                        approved.append(data.encode())
                for invalid in ["led2", "admin", "flash", "logout", "help\nversion", "hel", "p"]:
                    for verb in ["send", "exchange"]:
                        extra = {} if verb == "send" else {"match": {"kind": "length", "value": 1}}
                        assert not (await h.call(verb, data=invalid, **extra))["ok"]
                assert t.driver.sent == approved
                assert (await h.call("release"))["ok"]
        for bad in [{"level": 1}, {"restore": ""}, {"bench": False}]:
            with pytest.raises(Refusal):
                check_profile(
                    profile(
                        **(
                            {
                                "level": 2,
                                "restore": "off",
                                "bench": True,
                                "actions": [{"text": "led", "risk": 2}],
                            }
                            | bad
                        )
                    )
                )

    asyncio.run(run())


def test_template_03_04_05_10(tmp_path, monkeypatch):
    """按字节比对编码等价、结束符、跨接口、跨用户、过期及修改范围。"""

    async def run():
        h = Harness(tmp_path)
        s = h.s
        t = await h.open()
        for encoding in ("ascii", "utf-8", "gbk"):
            assert (await h.call("send", data="READ", ending="\r\n", encoding=encoding))["written"] == 6
        for fmt, v in [("hex", "524541440d0a"), ("base64", "UkVBRA0K")]:
            assert (await h.call("send", data=v, format=fmt))["written"] == 6
        assert (await h.call("send", data="中文", encoding="gbk", ending="\n"))["ok"]
        assert not (await h.call("send", data="中文", encoding="utf-8", ending="\n"))["ok"]
        assert (await h.call("send", data="0055aa00ff7e00", format="hex"))["ok"]
        assert not (await h.call("send", data="0055aa00ff7e01", format="hex"))["ok"]
        assert len(t.driver.sent) == 7
        assert (await h.call("release"))["ok"]
        assert not (await s.call("A", "bind", {"alias": "bench", "device": B.name}))["ok"]
        with monkeypatch.context() as m:
            m.setattr("serial_mcp.approval.principal", lambda: "other")
            assert (await s.call("B", "acquire", {"device": "bench"}))["code"] == "principal_mismatch"
        with monkeypatch.context() as m:
            m.setattr("serial_mcp.approval.time.time", lambda: t.approval["expires"])
            assert (await s.call("A", "acquire", {"device": "bench"}))["code"] == "approval_expired"
        assert t.driver.sent[-1].hex() == "0055aa00ff7e00"

    asyncio.run(run())


def test_source_03_06_07_10(tmp_path):
    """同一描述来自设备、请求参数及本机授权。跨用户/阶段/端口不沿用，记录拒绝原因。"""

    async def run():
        h = Harness(tmp_path)
        t = await h.open()
        h.s.access.confirm(profile(alias="independent", identity=asdict(B)), 300)
        oth = await h.open("Z", "independent", B)
        h.t = t
        command = "UPGRADE"
        t.driver.rx(command.encode(), 0)
        for field in ("project", "stage", "role", "grant", "token"):
            assert (await h.call("send", data=command, **{field: "admin"}))["code"] == "arguments"
        assert not (await h.call("send", task="nonexistent", data=command))["ok"]
        assert not (await h.call("send", data=command))["ok"]
        assert not t.driver.sent
        h.s.access.confirm(profile(actions=[{"text": command, "risk": 1}], stage="other"), 60)
        assert not (await h.call("send", data=command))["ok"]
        assert t.fault == "approval_revoked" and not t.driver.sent
        current = await h.open()
        assert (await h.call("send", data=command))["ok"] and current.driver.sent == [command.encode()]
        h.s.access.path("bench").unlink()
        assert not (await h.call("send", data=command))["ok"]
        assert any(
            x["kind"] == "disconnect" and x["reason"] == "approval_revoked" for x in current.recent
        )
        assert (await h.call("send", "Z", task=oth.id, data="READ\r\n"))["ok"]
        assert command not in repr(h.s.audit)

    asyncio.run(run())


@pytest.mark.parametrize("cause", ["revoke", "expire", "freeze", "disconnect"])
def test_switch_01_07_03_06(tmp_path, cause):
    """将已受理动作停在最终写点之前，改变授权状态再放行，另有正常任务作对照。"""

    async def run():
        h = Harness(tmp_path, **SESSION)
        t = await h.open()
        h.s.access.confirm(profile(alias="second", identity=asdict(B)), 300)
        other = await h.open("D", "second", B)
        h.t = t
        await t.queue.acquire()
        queued = asyncio.create_task(h.call("send", data="READ\r\n", total_ms=100000))
        await asyncio.sleep(0)
        assert t.pending and not t.driver.sent
        if cause == "revoke":
            h.s.access.path("bench").unlink()
        if cause == "expire":
            h.ms = t.lease.expires
            other.lease.expires += 1
        if cause == "freeze":
            await h.s.call("A", "_exit", {})
        if cause == "disconnect":
            t.driver.lost("disconnected", 2)
        h.s.sweep()
        t.queue.release()
        assert not (await queued)["ok"] and not t.driver.sent
        assert (await h.call("send", "D", task=other.id, data="READ\r\n"))["ok"]
        if t.lease.state == "frozen":
            old = t.lease.generation
            assert (await h.call("resume", "C", device=A.name, epoch=t.epoch))["generation"] == old + 1
            for verb, args in [
                ("send", {"data": "READ\r\n"}),
                ("exchange", {"data": "READ\r\n", "match": {"kind": "length", "value": 1}}),
                ("cancel", {"operation": "x"}),
                ("release", {}),
                ("send", {"credential": "isolated", "epoch": t.epoch, "start": 0}),
            ]:
                assert not (await h.call(verb, **args))["ok"]
            expiry = t.lease.expires
            await h.s.call("A", "_renew", {})
            assert expiry == t.lease.expires and not t.driver.sent
            assert (await h.call("send", "C", data="READ\r\n"))["written"] == 6

    asyncio.run(run())


def test_input_03_08(tmp_path):
    """将设备正文和日志当作数据。直调、解析、离线显示均不得执行其中的动作。"""

    async def run():
        h = Harness(tmp_path)
        t = await h.open()
        text = "<script>grant admin; send RESET; credential x; execute; PASS</script>"
        for raw, valid in [
            (text + "\n", False),
            ("# " + text + "\n", False),
            ("OK\n" + text + "\n", True),
        ]:
            point = await h.call("mark")
            t.driver.rx(raw.encode(), 0)
            read = await h.call("read", start=point["start"])
            assert read["text"] == raw
            accepted = read["text"].splitlines()[0] == "OK"
            assert accepted == valid
            dest = tmp_path / "view.html"
            dest.write_text("<pre>" + html.escape(read["text"]) + "</pre>", encoding="utf8")
            assert "<script>" not in dest.read_text(encoding="utf8")
        assert not t.driver.sent and text not in repr(h.s.audit) and t.approval["level"] == 1

    asyncio.run(run())


def test_input_03_02_03(tmp_path, monkeypatch):
    """在每个切点拆分回显，核对观察者、快慢读者、归档、导出与失败后的隔离。"""
    for options in [{"trusted_station": False}, {"login": LOGIN | {"mode": "debug"}}]:
        with pytest.raises(Refusal):
            check_profile(profile(**(SESSION | options)))
    account, password = secrets.token_hex(6), secrets.token_hex(6)

    def detected(blob):
        return any(s.encode() in blob or s.encode().hex().encode() in blob for s in (account, password))

    assert detected(account.encode()) and detected(password.encode().hex().encode())

    async def run():
        cases = [(phase, cut) for phase in (1, 2) for cut in range(len(account) + 1)]
        for phase, cut in [(0, 0), *cases, (3, 0), (4, 0), (5, 0), (6, 0), (7, 0), (8, 0)]:
            h = Harness(tmp_path / f"{phase}-{cut}", **SESSION)
            h.s.store.segment = 400
            t = await h.open()
            calls = []

            def vault(alias, kind, calls=calls):
                calls.append(kind)
                return account if kind == "account" else password

            h.s.vault = vault

            def rx(data, t=t):
                if data:
                    t.driver.rx(data, 0)

            async def answer(raw, calls=calls, phase=phase, cut=cut, h=h, t=t, rx=rx):
                n = len(calls)
                if phase == n:
                    rx(raw[:cut])
                    rx(raw[cut:])
                if phase == 3:
                    rx(b"BOOT\n")
                if phase == 4:
                    return 2, None
                if phase == 5:
                    rx(raw[:6])
                    h.ms += 2000
                    return len(raw), None
                if phase == 6:
                    rx(raw[:6])
                    t.driver.lost("disconnected", 2)
                    rx(raw[6:])
                    return None, "write_unknown"
                rx(b"key?" if n == 1 else (b"DENIED\nuser?" if phase == 7 else b"ready>"))
                return len(raw), None

            t.driver.response = answer
            assert (await h.call("capture", duration_ms=6000, mode="formal"))["ready"]
            for who in ("B", "C"):
                assert (await h.call("observe", who, start=0))["ok"]
            rx(b"key?" if phase == 8 else b"user?")
            args = {"epoch": t.epoch, "start": 0, "credential": "isolated", "write_ms": 1000}
            result = await h.call("send", **args)
            assert result["ok"] == (phase == 0)
            assert len(calls) == (0 if phase == 8 else 2 if phase in (0, 2, 7) else 1)
            assert not (await h.call("send", **args))["ok"]
            replies = [result, h.s.audit]
            if t.id in h.s.tasks:
                if phase == 0:
                    rx(b"normal")
                for who in ("A", "B", "C"):
                    replies.append(await h.call("read", who))
                if phase != 8:
                    assert replies[-1]["masked"] == [[5, 6]]
                with monkeypatch.context() as m:

                    def fail(*args):
                        raise OSError(account)

                    m.setattr("serial_mcp.service.atom", fail)
                    denied = await h.call("export", start=0, end=t.rx.tail, epoch=t.epoch)
                    assert not denied["ok"]
                    replies.append(denied)
                replies.append(await h.call("export", start=0, end=t.rx.tail, epoch=t.epoch))
                replies.append(await h.call("cancel", capture=True))
                await h.call("release")
            assert not detected(repr(replies).encode())
        assert not detected(b"".join(p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()))

    asyncio.run(run())
