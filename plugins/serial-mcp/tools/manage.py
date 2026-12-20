"""独立本机版本管理器。只安装经核实的本地 Wheel，不更改任何客户端配置。"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile


def run(*args):
    """@brief 直接启动固定命令，子进程失败时不更新活动入口。"""
    subprocess.run([str(x) for x in args], check=True, shell=False)


def check(condition, message):
    """@brief 条件不满足时保留原指针并说明原因。"""
    if not condition:
        raise SystemExit(message)


def digest(file):
    """@brief 核实本机文件与发布方交付的摘要。"""
    return hashlib.sha256(file.read_bytes()).hexdigest()


def folder(root, version):
    """@brief 版本号只允许单层目录名，避免依赖工作区绝对路径。"""
    check(re.fullmatch(r"\d+\.\d+\.\d+(?:\.dev\d+)?", version), "版本号无效")
    target = root / "versions" / version
    check(
        all(not p.is_symlink() and not p.is_junction() for p in (target, *target.parents)),
        "禁止目录重定向",
    )
    return target


def python(root, version):
    """@brief 返回固定候选中的解释器路径。"""
    return folder(root, version) / "Scripts" / "python.exe"


def current(root, which="current"):
    """@brief 只读取已经发布的指针，禁止自动选择最新目录。"""
    return json.loads((root / (which + ".json")).read_text(encoding="utf8"))["version"]


def prepare(home, manifest, offline, preview):
    """@brief 校验、预览或创建独立候选。缺少离线依赖时失败，不回退联网。"""
    meta = json.loads(manifest.read_text(encoding="utf8"))
    version = meta["product"]
    directory = folder(home, version)
    wheel = manifest.with_name("serial_mcp-" + version + "-py3-none-any.whl")
    req = manifest.with_name("requirements.txt")
    check(digest(wheel) == meta["checksum"] and digest(req) == meta["dependencies"], "交付包校验失败")
    check(meta.get("source") and meta.get("migration"), "交付清单不完整")
    with ZipFile(wheel) as archive:
        check(not archive.testzip() and "serial_mcp/transport.py" in archive.namelist(), "缺少串口实现")
        check(
            all("/hostsim" not in n and "Tests/" not in n for n in archive.namelist()),
            "不得包含测试入口",
        )
    print("候选", version, directory, "离线", offline, "已启用版本不变", flush=True)
    if preview:
        return
    if directory.exists() and (directory / "package.json").is_file():
        check(digest(directory / "package.json") == digest(manifest), "版本已占用且清单不同")
        run(python(home, version), "-I", "-m", "serial_mcp.release", "verify", manifest)
        print("同版已核验，无需覆盖")
        return
    check(not directory.exists(), "残留候选目录，须核实并移走后重试")
    directory.parent.mkdir(parents=True, exist_ok=True)
    exe = python(home, version)
    flags = ["--offline"] if offline else []
    # 离线缺包时提前报错，避免留下无法重试的空环境。
    if offline:
        local = (
            ["--no-index", "--find-links", manifest.parent / "wheelhouse"]
            if (manifest.parent / "wheelhouse").is_dir()
            else []
        )
        run(
            "uv",
            "pip",
            "install",
            "--dry-run",
            "--reinstall",
            "--python",
            sys.executable,
            "--offline",
            *local,
            "--require-hashes",
            "-r",
            req,
        )
    run("uv", "venv", "--no-project", "--python", "3.13", *flags, directory)
    install = ["uv", "pip", "install", "--python", exe, "--link-mode", "copy", *flags]
    wheels = manifest.parent / "wheelhouse"
    if wheels.is_dir():
        install.extend(["--no-index", "--find-links", wheels])
    run(*install, "--require-hashes", "-r", req)
    run(*install, "--no-deps", wheel)
    run("uv", "pip", "check", "--python", exe, *flags)
    run(exe, "-I", "-m", "serial_mcp.release", "verify", manifest)
    # 固定入口与版本目录解耦。候选准备失败不会重写入口。
    entry = home / "bin" / "manage.py"
    entry.parent.mkdir(exist_ok=True)
    if not entry.exists():
        shutil.copyfile(__file__, entry)
    shutil.copyfile(manifest, directory / "package.json")


def main():
    """@brief 分离准备、启用、回退和 stdio 启动。@pre 只使用经确认的本地安装材料。"""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "command", choices=("plan", "install", "activate", "rollback", "run", "admin", "show")
    )
    parser.add_argument("value", nargs="?")
    parser.add_argument("--home", type=Path)
    parser.add_argument("--offline", action="store_true")
    args, extra = parser.parse_known_args()
    here = Path(__file__).resolve()
    default = (
        here.parent.parent
        if here.parent.name == "bin"
        else Path(os.environ["LOCALAPPDATA"]) / "serial-mcp"
    )
    base = (args.home or default).absolute()
    check(not str(base).startswith("\\\\") and ".." not in base.parts, "仅允许本地安装目录")
    cmd = args.command
    if cmd in ("install", "plan"):
        prepare(base, Path(args.value).resolve(), args.offline, cmd == "plan")
    elif cmd in ("activate", "rollback"):
        selected = current(base, "previous") if cmd == "rollback" else args.value
        run(python(base, selected), "-I", "-m", "serial_mcp.release", "activate", base)
    elif cmd == "show":
        print(current(base))
    else:
        exe = python(base, current(base))
        # 直接继承标准流，启动器不向协议输出写入额外文字。
        params = ["serial_mcp"] if cmd == "run" else ["serial_mcp.approval", args.value, *extra]
        raise SystemExit(subprocess.call([str(exe), "-I", "-m", *params]))


if __name__ == "__main__":
    main()
