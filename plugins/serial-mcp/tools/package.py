"""在插件根构建可携带的 Windows 安装材料，未发布到外部。"""

import json
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

from serial_mcp import __version__
from serial_mcp.contract import definitions
from serial_mcp.release import check_package


def package(out, source):
    """@brief 使用锁定依赖生成开发验证包和可校验清单。@param source 当前源码基线。"""
    out.mkdir(parents=True, exist_ok=True)
    for command in [
        ["lock", "--check"],
        ["build", "--no-build-isolation", "--wheel", "--out-dir", str(out)],
        [
            "export",
            "--frozen",
            "--no-dev",
            "--no-emit-project",
            "--format",
            "requirements-txt",
            "--no-header",
            "--no-annotate",
            "--output-file",
            str(out / "requirements.txt"),
        ],
    ]:
        subprocess.run(
            ["uv", "--offline", *command, "--python", sys.executable],
            check=True,
            stdout=subprocess.DEVNULL,
        )
    wheel = out / f"serial_mcp-{__version__}-py3-none-any.whl"
    with ZipFile(wheel) as archive:
        names = archive.namelist()
        files = {}
        for path in Path("src/serial_mcp").glob("*.py"):
            data = path.read_bytes()
            if archive.read("serial_mcp/" + path.name) != data:
                raise ValueError(path)
            files[path.name] = sha256(data).hexdigest()
        if any("Tests/" in name or "hostsim" in name for name in names):
            raise ValueError("unexpected fixture")
    payload = wheel.read_bytes()
    meta = {
        "product": __version__,
        "target": "serial-mcp-v0.1.0",
        "protocol": 2,
        "api": 1,
        "evidence": 1,
        "lock": sha256(Path("uv.lock").read_bytes()).hexdigest(),
        "source": source,
        "components": dict.fromkeys(["manager", "client", "entry", "service"], __version__),
        "tools": [x["name"] for x in definitions()],
        "dependencies": sha256((out / "requirements.txt").read_bytes()).hexdigest(),
        "checksum": sha256(payload).hexdigest(),
        "files": files,
        "migration": "protocol 2, config/evidence 1, renew local approvals, rollback via previous installed version",
    }
    check_package(meta, payload)
    (out / "package.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf8", newline="\n")
    print(wheel.name, meta["checksum"])


if __name__ == "__main__":
    package(Path(sys.argv[1]), sys.argv[2])
