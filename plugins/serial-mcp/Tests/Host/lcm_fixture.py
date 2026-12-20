"""LCM 合成协议样本，仅用于本仓库开发自测。产品适配层仍由 LCM 工程维护。"""

import re

from serial_mcp.runtime import ensure


def startup(ready, precheck, final_reset, returned, events, verified, continuous):
    """@brief 根据最终复位前后的可信事件识别一次启动，不以下载回调为串口起点。"""
    if not (ready < precheck < final_reset <= returned and verified and continuous):
        return False
    active = [(t, line) for t, line in events if t >= final_reset]
    boots = [t for t, line in active if line == "LCM BOOT"]
    return len(boots) == 1 and any(t > boots[0] and line == "login:" for t, line in active)


def version(line, build):
    """@brief 用独立清单比较本回合完整版本行。"""
    found = re.fullmatch(r"board=(\S+) fw=(\S+) hw=(\S+)\r\nOK\r\nlcm> ?", line)
    if not found or not build or found[2] == "development":
        return "受阻"
    return "通过" if found.groups() == ("AFP-LCM-V10", build, "V1.0") else "失败"


def heartbeat(first, second, t1, t2, *, continuous=True):
    """@brief 按夹具中的固定数据计算模差与取值不确定区间。时间单位毫秒。"""
    # 仅测试固定向量，0.8～1.5 s 和 ±2 都不是冻结门槛。
    lo = t2[0] - t1[1]
    hi = t2[1] - t1[0]
    if not continuous or not 800 <= lo <= hi <= 1500:
        return None
    ensure(0 <= first < 2**32 and 0 <= second < 2**32, "counter")
    change = (second - first) % (2**32)
    return change, lo - 200 <= change * 100 <= hi + 200


def switches(raw):
    """@brief 模拟操作人从 1～4 输入的闭合状态，直接以位号还原。"""
    ensure(re.fullmatch("[01]{4}", raw), "switches")
    return int(raw[::-1], 2)


class ShellSession:
    """合成协议层独立隔离同一 VCP 上的不同应用启动及登录。"""

    def __init__(self):
        self.sequence = 0
        self.active = False
        self.pair = []
        self.partial = b""

    def accept(self, data, *, confirmed_reset=False):
        """复位或认证过期作废未完成的匹配和心跳对，单凭登录提示不能证明下载。"""
        combined = self.partial + data
        if confirmed_reset or b"ERR SESSION_EXPIRED" in combined or b"login:" in combined:
            self.partial = b""
            self.pair.clear()
            self.active = False
            if confirmed_reset:
                self.sequence += 1
        self.partial += data
        return self.active and self.partial.endswith(b"OK\r\n")

    def finish(self, valid, send, release, restored, first=None):
        """保留首因，区分注销、释放和工位恢复。"""
        logout = False
        try:
            if self.active and valid:
                logout = send() == b"OK\r\nlogin:"
        except OSError:
            first = first or "disconnect"
        finally:
            self.active = False
            try:
                released = release()
            except OSError:
                released = False
        return {
            "logout": logout,
            "released": released,
            "restored": restored,
            "first": first,
            "attention": not (logout and restored and released),
        }


def diag_pair(first, second):
    """@brief 两次独立请求各自只接受一个完整值，复位、重新认证、缺口均使配对无效。"""
    if any(first[k] != second[k] for k in ("boot", "epoch", "login")) or first["op"] == second["op"]:
        return None
    if first["end"] > second["start"]:
        return None
    counters = []
    for item in (first, second):
        if not item["valid"] or not item["start"] < item["end"] or item["times"][0] > item["times"][1]:
            return None
        line = re.fullmatch(r"heartbeat=([0-9]{1,10})\r\nOK\r\nlcm> ?", item["data"])
        if not line or int(line[1]) >= 2**32:
            return None
        counters.append(int(line[1]))
    return heartbeat(*counters, first["times"], second["times"])


def startup_gate(
    events, *, ready=1, download=True, verify=True, reset=True, clock=True, continuous=True, deadline=22
):
    """外部流程提供独立动作记录。夹具按时刻 2、7、12 表示预检、最终复位、结果到达。"""
    if not (
        download and verify and reset and clock and startup(ready, 2, 7, 12, events, True, continuous)
    ):
        return "受阻"
    return (
        "通过"
        if startup(ready, 2, 7, 12, [(t, v) for t, v in events if t < deadline], True, continuous)
        else "超时"
    )


def identify(manifest, image, login, commands, body):
    """角色指令必须与已评审清单一致。异步行不参与固件字段比对。"""
    from hashlib import sha256

    if login != "OK\r\nlcm> " or set(commands) != {"help", "version", "diag", "logout"}:
        return "受阻"
    if not manifest or not all(manifest.get(k) for k in ("preset", "commit", "worktree", "build")):
        return "受阻"
    if manifest.get("hash") != sha256(image).hexdigest():
        return "受阻"
    line = "".join(row for row in body.splitlines(keepends=True) if not row.startswith("# "))
    return version(line, manifest["build"])
