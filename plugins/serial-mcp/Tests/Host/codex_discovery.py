"""隔离的 Codex 本机工具发现，默认只做发现。可选模拟调用使用一次性上下文，不发起模型请求或串口访问。"""

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory


def discover(manager, base, simulated=False, peer=None):
    """@brief 在空白 CODEX_HOME 用本机 app-server 列出已安装的固定入口。"""
    codex = shutil.which("codex.exe")
    if not codex or not manager.is_file():
        raise RuntimeError("missing Codex or launcher")
    config = base / "config.toml"
    config.write_text(
        "[mcp_servers.serial_review]\ncommand = "
        + json.dumps(sys.executable)
        + "\nargs = "
        + json.dumps(["-m", "hostsim"] if simulated else ["-I", str(manager), "run"])
        + "\n[mcp_servers.serial_review.env]\nSERIAL_MCP_HOME = "
        + json.dumps(str(peer[0] if peer else base / "local"))
        + '\nSERIAL_MCP_IDLE_MS = "1100"\n'
        + (
            "PYTHONPATH = " + json.dumps(str(Path(__file__).resolve().parent)) + "\n"
            if simulated
            else ""
        ),
        encoding="utf8",
    )
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in (
            "SYSTEMROOT",
            "WINDIR",
            "USERPROFILE",
            "LOCALAPPDATA",
            "APPDATA",
            "PATH",
            "PATHEXT",
            "TEMP",
            "TMP",
            "COMSPEC",
            "PROGRAMDATA",
        )
    }
    env.update(CODEX_HOME=str(base), HTTP_PROXY="http://127.0.0.1:1", HTTPS_PROXY="http://127.0.0.1:1")
    with subprocess.Popen(
        [codex, "app-server"],
        cwd=base,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf8",
        creationflags=subprocess.CREATE_NO_WINDOW,
    ) as child:

        def rpc(request):
            child.stdin.write(json.dumps(request) + "\n")
            child.stdin.flush()
            if "id" not in request:
                return
            for line in child.stdout:
                reply = json.loads(line)
                if reply.get("id") == request["id"]:
                    if "error" in reply:
                        raise RuntimeError(reply["error"]["code"])
                    return reply["result"]
            raise RuntimeError("server stopped")

        try:
            rpc(
                {
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "clientInfo": {"name": "host_check", "version": "1"},
                        "capabilities": {"experimentalApi": True},
                    },
                }
            )
            rpc({"method": "initialized", "params": {}})
            for i in range(12):
                data = rpc(
                    {
                        "id": 2 + i,
                        "method": "mcpServerStatus/list",
                        "params": {"serverName": "serial_review"},
                    }
                )
                row = next(d for d in data["data"] if d["name"] == "serial_review")
                names = sorted(row["tools"])
                if names:
                    break
                time.sleep(0.4)
            print(json.dumps(names), flush=True)
            from serial_mcp.contract import definitions

            if names != sorted(x["name"] for x in definitions()):
                raise RuntimeError("discovery mismatch")
            if simulated:
                # 只建空白临时上下文，没有模型轮次，所有调用都由测试明确列出。
                thread = rpc(
                    {
                        "id": 30,
                        "method": "thread/start",
                        "params": {"ephemeral": True, "cwd": str(base)},
                    }
                )

                def tool(i, name, **kw):
                    reply = rpc(
                        {
                            "id": i,
                            "method": "mcpServer/tool/call",
                            "params": {
                                "threadId": thread["thread"]["id"],
                                "server": "serial_review",
                                "tool": "serial_" + name,
                                "arguments": kw,
                            },
                        }
                    )
                    return reply.get("structuredContent") or json.loads(reply["content"][0]["text"])

                meta = tool(31, "info")
                if meta.get("physical") is not False or meta.get("backend") != "simulation":
                    raise RuntimeError("simulation required")
                if peer:
                    assert meta["instance"] == peer[1]
                    assert tool(32, "info", require=["binary"])["ok"]
                    check = tool(33, "info", require=["authorization_mode"])
                    assert check["ok"] == peer[2]
                    if not peer[2]:
                        assert check["code"] == "missing_capability"
                    print("same live worker", flush=True)
                    return
                assert len(tool(32, "list")["devices"]) == 2 and not tool(33, "tasks")["tasks"]
                task = tool(34, "acquire", device="SIM-A", duration_ms=2500)["task"]
                rec = tool(35, "capture", task=task, duration_ms=900)
                assert rec["ready"] and tool(36, "status", task=task)["capture_until"] == rec["until"]
                assert tool(37, "release", task=task)["retained"]
                time.sleep(1.1)
                assert not tool(38, "tasks")["tasks"]
                task = tool(39, "acquire", device="SIM-A", duration_ms=6000)["task"]
                target = {"kind": "line", "value": "PONG"}
                reply = tool(40, "exchange", task=task, data="PING", match=target)
                assert reply["text"] == "PONG\r\n" and reply["written"] == 4
                rec = tool(41, "capture", task=task, duration_ms=3000)
                timed = tool(42, "wait", task=task, match=target, total_ms=60, first_ms=1000)
                assert (
                    timed["code"] == "total_timeout"
                    and tool(43, "status", task=task)["capture_until"] == rec["until"]
                )
                assert tool(44, "cancel", task=task, capture=True)["last_saved"]
                assert tool(45, "release", task=task)["ok"]
                print("simulated calls 15", flush=True)
        finally:
            child.stdin.close()
            try:
                child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                child.terminate()


if __name__ == "__main__":
    with TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        peer = (
            (Path(sys.argv[3]), sys.argv[4], sys.argv[5] == "new")
            if len(sys.argv) == 6 and sys.argv[2] == "--peer"
            else None
        )
        discover(
            Path(sys.argv[1]).resolve(),
            Path(folder),
            peer is not None or "--simulated" in sys.argv,
            peer,
        )
