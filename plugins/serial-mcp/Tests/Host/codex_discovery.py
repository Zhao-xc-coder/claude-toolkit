"""隔离的 Codex 本机工具发现，不发起会话、模型请求或串口访问。"""

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory


def discover(manager, base):
    """@brief 在空白 CODEX_HOME 用本机 app-server 列出已安装的固定入口。"""
    codex = shutil.which("codex.exe")
    if not codex or not manager.is_file():
        raise RuntimeError("missing Codex or launcher")
    config = base / "config.toml"
    config.write_text(
        "[mcp_servers.serial_review]\ncommand = "
        + json.dumps(sys.executable)
        + "\nargs = "
        + json.dumps(["-I", str(manager), "run"])
        + "\n[mcp_servers.serial_review.env]\nSERIAL_MCP_HOME = "
        + json.dumps(str(base / "local"))
        + '\nSERIAL_MCP_IDLE_MS = "1100"\n',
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
        finally:
            child.stdin.close()
            try:
                child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                child.terminate()


if __name__ == "__main__":
    with TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        discover(Path(sys.argv[1]).resolve(), Path(folder))
