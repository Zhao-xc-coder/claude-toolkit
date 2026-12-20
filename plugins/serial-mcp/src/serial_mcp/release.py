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
        if previous is not None:
            atom(Path(home) / "previous.json", previous)
        candidate = migrate(folder)
        ensure(candidate and not service.tasks, "migration")
        atom(pointer, {"version": version, "config": candidate})
        try:
            ensure(verify(folder), "verification")
        except BaseException:
            # 只恢复指针，历史证据和配置原件始终保持原位。
            if previous is None:
                pointer.unlink()
            else:
                atom(pointer, previous)
            raise
    finally:
        service.enabled = True
