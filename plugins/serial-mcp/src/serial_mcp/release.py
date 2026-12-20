"""隔离安装目录的候选切换逻辑。调用者持有维护窗口，运行入口不提供切换工具。"""

from hashlib import sha256
from pathlib import Path

from .contract import TOOLS
from .runtime import ensure
from .storage import atom


def check_package(manifest, payload):
    """@brief 核对候选清单、完整性和同批组件。@param payload 本地已构建的 Wheel。"""
    required = {"service", "client", "entry", "manager"}
    versions = manifest.get("components", {})
    ensure(
        required == versions.keys() and set(versions.values()) == {manifest.get("product")},
        "components",
    )
    ensure(
        manifest.get("source") and manifest.get("dependencies") and manifest.get("migration"),
        "metadata",
    )
    ensure(manifest.get("checksum") == sha256(payload).hexdigest(), "checksum")
    names = manifest["tools"]
    ensure(len(names) == len(TOOLS) and set(names) == {"serial_" + n for n in TOOLS}, "tools")


def check_delivery(folder, source, lock, expected, *, adapter_protocol=2):
    """@brief 交付前独立核对本地副本。@param source 来自已核实基线，不能取自待核清单自身。"""
    import json
    from zipfile import ZipFile

    meta = json.loads((folder / "package.json").read_text(encoding="utf8"))
    ensure(meta.get("source") == source and meta.get("product") == expected, "source_conflict")
    ensure(
        meta.get("target") == "serial-mcp-v0.1.0" and meta.get("lock") == sha256(lock).hexdigest(),
        "baseline",
    )
    ensure(
        meta.get("api") == 1 and meta.get("evidence") == 1 and meta.get("protocol") == adapter_protocol,
        "compatibility",
    )
    wheel = folder / ("serial_mcp-" + expected + "-py3-none-any.whl")
    allowed = {".gitignore", "requirements.txt", "package.json", wheel.name}
    ensure(
        all(p.name in allowed and p.is_file() and not p.is_symlink() for p in folder.iterdir()),
        "unexpected_files",
    )
    check_package(meta, wheel.read_bytes())
    ensure(
        meta["dependencies"] == sha256((folder / "requirements.txt").read_bytes()).hexdigest(),
        "dependencies",
    )
    with ZipFile(wheel) as package:
        files = {name: "serial_mcp/" + name for name in meta["files"]}
        ensure(all(Path(f).name == f and f.endswith(".py") for f in files), "invalid_source")
        ensure(
            {x for x in package.namelist() if ".dist-info/" not in x} == set(files.values()),
            "source_set",
        )
        ensure(
            all(
                sha256(package.read(path)).hexdigest() == meta["files"][name]
                for name, path in files.items()
            ),
            "file_mismatch",
        )
    return meta["checksum"]


def activate(service, home, version, selfcheck, migrate, verify):
    """@brief 在受管安装区试切换。@pre 与申请控制使用同一事件循环。@param home 隔离安装根。"""
    ensure(
        version and all(c.isalnum() or c in ".-" for c in version) and version not in (".", ".."),
        "version",
    )
    folder = Path(home) / "versions" / version
    ensure(folder.is_dir() and not folder.is_symlink() and not folder.is_junction(), "candidate")
    # 自检期间旧任务继续工作。切换时禁止新的端口申请。
    ensure(selfcheck(folder), "selfcheck")
    ensure(service.enabled and not service.tasks, "active")
    pointer = Path(home) / "current.json"
    import json

    previous = json.loads(pointer.read_text(encoding="utf8")) if pointer.exists() else None
    service.enabled = False
    try:
        candidate = migrate(folder)
        ensure(candidate and not service.tasks, "migration")
        atom(pointer, {"version": version, "config": candidate})
        try:
            ensure(verify(folder), "verification")
            if previous is not None and previous.get("version") != version:
                atom(Path(home) / "previous.json", previous)
        except BaseException:
            # 只恢复指针，历史证据和配置原件始终保持原位。
            if previous is None:
                pointer.unlink()
            else:
                atom(pointer, previous)
            raise
    finally:
        service.enabled = True


def verify_installed(manifest):
    """@brief 检查同批版本和工具发现。导入驱动不调用枚举、打开或凭据。"""
    import json
    from importlib.metadata import version

    import serial

    from . import __version__
    from .contract import definitions, info
    from .entry import create
    from .transport import SerialPort

    data = json.loads(manifest.read_text(encoding="utf8"))
    ensure(serial.VERSION == "3.5" and callable(create) and callable(SerialPort), "dependencies")
    ensure(data["product"] == __version__ == version("serial-mcp"), "product")
    ensure(
        len(data["tools"]) == 19 and sorted(data["tools"]) == sorted(i["name"] for i in definitions()),
        "tools",
    )
    ensure(info("verify", ["physical"])["ok"], "driver")
    ensure(
        set(data["components"]) == {"service", "manager", "entry", "client"}
        and set(data["components"].values()) == {__version__},
        "components",
    )
    if manifest.name != "package.json":
        check_package(
            data, manifest.with_name("serial_mcp-" + __version__ + "-py3-none-any.whl").read_bytes()
        )
    for name, sha in data["files"].items():
        ensure(
            Path(name).name == name
            and sha256((Path(__file__).parent / name).read_bytes()).hexdigest() == sha,
            "file_mismatch",
        )
    ensure(set(data["files"]) == {p.name for p in Path(__file__).parent.glob("*.py")}, "source_set")
    return True


def switch_version(root):
    """@brief 与管道冷启动共用互斥量，存在后台时拒绝切换。"""
    import sys
    from contextlib import closing
    from types import SimpleNamespace

    import pywintypes
    import win32event
    import win32pipe

    from . import __version__
    from .pipe import base_dir, endpoint

    home = base_dir()
    address = endpoint(home)
    candidate = root / "versions" / __version__
    ensure(Path(sys.prefix).resolve() == candidate.resolve(), "candidate")
    mutex = "Local\\serial-start-" + address.split("-")[-1]
    with closing(win32event.CreateMutex(None, False, mutex)) as lock:
        ensure(win32event.WaitForSingleObject(lock, 8000) in (0, 128), "maintenance_busy")
        try:
            try:
                win32pipe.WaitNamedPipe(address, 1)
            except pywintypes.error as exc:
                ensure(exc.winerror == 2, "service_active")
            else:
                raise RuntimeError("service_active")

            # 配置和证据不随程序目录迁移。遇到未知格式不能擅自修改。
            def migrate(path):
                """@brief 仅接受当前可读索引格式。"""
                import json

                idx = home / "storage-index.json"
                if idx.exists():
                    ensure(
                        json.loads(idx.read_text(encoding="utf8")).get("format") == 1, "index_version"
                    )
                return {"config": 1, "evidence": 1}

            def check(path):
                """@brief 切换前后分别核对实际安装内容。"""
                return verify_installed(path / "package.json")

            activate(SimpleNamespace(tasks={}, enabled=True), root, __version__, check, migrate, check)
        finally:
            win32event.ReleaseMutex(lock)


def main(args):
    """@brief 子进程仅接受核验和切换两个固定动作，不接受额外参数。"""
    if len(args) != 2:
        raise SystemExit(2)
    if args[0] == "verify":
        verify_installed(Path(args[1]))
    elif args[0] == "activate":
        switch_version(Path(args[1]))
    else:
        raise SystemExit(2)


if __name__ == "__main__":
    import sys

    main(sys.argv[1:])
