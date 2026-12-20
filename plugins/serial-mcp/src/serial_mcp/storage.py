"""本机证据目录。只跟踪本实例登记的文件，不扫描或删除任意用户路径。"""

import gzip
import json
import os
import shutil
import time
from datetime import UTC, datetime
from pathlib import Path

from .runtime import Refusal, ensure, identity


def stamp():
    """@brief 记录带 UTC 偏移的展示时间，不能用于通信截止。"""
    # 事件另有单调时间及轮次。
    return datetime.now(UTC).isoformat()


def atom(path, obj):
    """@brief 同卷替换索引，失败时继续保留上一有效版本。"""
    # 临时文件通过独立名称创建，避免跟随同名链接。
    tmp = path.with_name(identity() + ".tmp")
    with tmp.open("x", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def safe_dir(root):
    """@brief 仅接受本地绝对目录，排除链接与目录联接。"""
    # 清理时再次逐级确认，不能仅依赖登记时的路径。
    path = Path(root)
    ensure(
        path.is_absolute() and not str(path).startswith("\\\\") and ".." not in path.parts,
        "unsafe_path",
    )
    for p in (path, *path.parents):
        ensure(not (p.is_symlink() or p.is_junction()), "unsafe_path")
    return path


def fingerprint(path):
    """@brief 保存文件身份、内容大小和最后写入时间，供预览复核。"""
    # 预览不允许将重定向目标和其他硬链接列为可删项。
    safe_dir(path.parent)
    ensure(path.is_file() and not path.is_symlink(), "unsafe_path")
    st = path.stat()
    ensure(st.st_nlink == 1, "shared_file")
    return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns]


class Store:
    """索引仅由后台事件循环写入。保护标志不进入工具可写字段。"""

    def __init__(
        self,
        home,
        *,
        quota=10_000_000_000,
        reserve=1_000_000_000,
        retention=30 * 86400,
        segment=64_000_000,
        period=3600,
        allow_cleanup=False,
        clock=time.time,
    ):
        """@brief 初始化受管区。容量单位字节，周期及保留期单位秒。"""
        self.home = safe_dir(home)
        self.home.mkdir(parents=True, exist_ok=True)
        self.index = self.home / "storage-index.json"
        self.quota, self.reserve, self.retention = quota, reserve, retention
        self.segment, self.period, self.allow_cleanup = segment, period, allow_cleanup
        self.clock = clock
        self.previews = {}
        self.data = {"format": 1, "roots": [], "files": {}}
        if self.index.exists():
            self.data = json.loads(self.index.read_text(encoding="utf-8"))
            ensure(self.data.get("format") == 1, "index_version")
        self.files = self.data["files"]
        # 上次进程意外退出的活动记录保持保护，不拼接新轮次。
        for entry in self.files.values():
            if "active" in entry["reasons"]:
                entry["reasons"].append("interrupted")
                entry["reasons"].remove("active")
        if not self.data["roots"]:
            self.switch(self.home / "logs")
        self.root = safe_dir(self.data["current"])
        self.save()

    def save(self):
        """@brief 状态变更先同步登记，未登记的文件不参加自动清理。"""
        # 没有可恢复索引时由调用者报告证据不完整。
        atom(self.index, self.data)

    def switch(self, root):
        """@brief 仅本地管理端更换保存位置，旧根和已有文件保持原位。"""
        path = safe_dir(root)
        path.mkdir(parents=True, exist_ok=True)
        if str(path) not in self.data["roots"]:
            self.data["roots"].append(str(path))
        self.root = path
        self.data["current"] = str(path)
        self.save()

    def register(self, path, run, reasons):
        """@brief 仅登记本轮刚创建的受管样本，初始保护原因由服务给定。"""
        # 项目正式证据不允许出现在清理范围。
        ensure(path.parent == self.root and path.name.startswith("run-"), "not_managed")
        self.files[str(path)] = {
            "run": run,
            "reasons": sorted(set(reasons)),
            "time": self.clock(),
            "id": fingerprint(path),
        }
        self.save()

    def status(self):
        """@brief 返回各根实际内容字节、保护原因和无法访问的项。"""
        unknown = []
        free = None
        total = protected = eligible = 0
        details = []
        for root in self.data["roots"]:
            try:
                if not safe_dir(root).is_dir():
                    unknown.append(root)
                elif Path(root) == self.root:
                    free = shutil.disk_usage(root).free
            except (OSError, Refusal):
                unknown.append(root)
        for name, entry in self.files.items():
            path = Path(name)
            reasons = list(entry["reasons"])
            try:
                ensure(
                    str(path.parent) in self.data["roots"] and path.name.startswith("run-"),
                    "not_managed",
                )
                fp = fingerprint(path)
            except (OSError, Refusal):
                unknown.append(name)
                continue
            size = fp[2]
            total += size
            if "active" not in reasons and fp != entry["id"]:
                reasons.append("changed")
            if reasons:
                protected += size
            if self.clock() - entry["time"] < self.retention:
                reasons.append("retained")
            if not reasons:
                eligible += size
            details.append(
                {"path": name, "run": entry["run"], "size": size, "reasons": reasons, "identity": fp}
            )
        # 未知根不得作为零占用，禁止依赖不完整预览做删除。
        level = sum(total * 100 >= self.quota * n for n in (80, 90, 100))
        return {
            "directory": str(self.root),
            "roots": self.data["roots"].copy(),
            "known_bytes": total,
            "total_bytes": None if unknown else total,
            "protected_bytes": protected,
            "eligible_bytes": eligible,
            "unavailable": unknown,
            "level": level,
            "details": details,
            "free_bytes": free,
            "cleanup_tool": "serial_storage_cleanup",
        }

    def preflight(self, expected=0):
        """@brief 对新采集检查容量和卷余量，不能借用保护文件的占用。"""
        s = self.status()
        # 估算本轮新增量，不推断将来一定有可回收空间。
        ensure(
            s["total_bytes"] is not None
            and s["level"] < 3
            and s["known_bytes"] + expected <= self.quota,
            "budget",
        )
        ensure(s["free_bytes"] is not None and s["free_bytes"] - expected >= self.reserve, "low_space")

    def cleanup(self, owner, preview_id=None):
        """@brief 预览仅绑定当前入口。复查全部候选后按本机策略执行，失效须重新预览。"""
        s = self.status()
        rows = [item for item in s["details"] if not item["reasons"]]
        if preview_id is None:
            key = identity()
            # 同一入口的新预览废弃旧授权引用。
            self.previews[owner] = (key, self.clock(), rows)
            return {
                "preview_id": key,
                "count": len(rows),
                "bytes": s["eligible_bytes"],
                "details": s["details"],
                "unavailable": s["unavailable"],
                "execution_allowed": self.allow_cleanup,
            }
        ensure(self.allow_cleanup and not s["unavailable"], "cleanup_denied")
        old = self.previews.pop(owner, None)
        ensure(
            old and old[0] == preview_id and 0 <= self.clock() - old[1] < 60 and old[2] == rows,
            "preview_changed",
        )
        removed = 0
        failed = []
        for row in rows:
            path = Path(row["path"])
            try:
                # 仅接受受管根的直接子文件，逐件复核，禁止递归删除。
                ensure(
                    not self.files[str(path)]["reasons"] and fingerprint(path) == row["identity"],
                    "changed",
                )
                path.unlink()
            except (Refusal, OSError):
                failed.append(str(path))
            else:
                removed += row["size"]
                del self.files[str(path)]
        self.save()
        return {"removed_bytes": removed, "failed": failed, "skipped": len(s["details"]) - len(rows)}


class Journal:
    """每个采集任务的连续分段。暂存异常停止后不继续伪装完整。"""

    def __init__(self, store, run, mode):
        """@brief 创建采集生命周期，空闲时不建空段。"""
        ensure(mode in {"continuous", "formal", "fault"}, "capture_mode")
        store.preflight()
        self.store, self.run, self.mode = store, run, mode
        self.path = None
        self.count = 0
        self.last = None
        self.error = None
        self.files = []
        self.root = store.root

    def seal(self):
        """@brief 结束当前分段，最后写入时间作为保留期基点。"""
        if self.path is None:
            return
        # 最后一个写入完成后才移除活动保护。
        entry = self.store.files[str(self.path)]
        entry["id"] = fingerprint(self.path)
        entry["time"] = self.store.clock()
        if self.error and "interrupted" not in entry["reasons"]:
            entry["reasons"].append("interrupted")
        entry["reasons"].remove("active")
        self.path = None
        self.store.save()

    def append(self, event):
        """@brief 以完整事件为单位轮转。写入失败后保留最后成功事件编号。"""
        if self.error:
            return
        try:
            line = (json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
            self.store.preflight(len(line))
            if self.path and (
                self.count + len(line) > self.store.segment
                or self.store.clock() - self.opened >= self.store.period
            ):
                self.seal()
            if not self.path:
                ensure(self.store.root == self.root, "root_changed")
                path = self.root / ("run-" + identity() + ".jsonl")
                path.touch(exist_ok=False)
                reasons = ["active"]
                if self.mode != "continuous":
                    reasons.append(self.mode)
                self.store.register(path, self.run, reasons)
                self.path = path
                self.files.append(path)
                self.count = 0
                self.opened = self.store.clock()
            current = fingerprint(self.path)
            ensure(
                current[:2] == self.store.files[str(self.path)]["id"][:2] and current[2] == self.count,
                "changed",
            )
            with self.path.open("ab") as f:
                ensure(f.write(line) == len(line), "short_write")
            self.count += len(line)
            self.last = event["seq"]
        except (OSError, Refusal):
            # 不把底层异常原文写回，防止泄露外部输入。
            self.error = "incomplete_capture"

    def compress(self, path):
        """@brief 压缩已封存段，解压复核成功后才切换索引。"""
        ensure(path in self.files and path != self.path and path.suffix == ".jsonl", "active")
        dest = path.with_suffix(".jsonl.gz")
        entry = self.store.files[str(path)]
        ensure(fingerprint(path) == entry["id"], "changed")
        raw = path.read_bytes()
        with dest.open("xb") as out:
            out.write(gzip.compress(raw))
        ensure(gzip.decompress(dest.read_bytes()) == raw, "compression")
        # 故障时原始文件仍在；先保留登记再删除原件。
        self.store.files[str(dest)] = {**entry, "id": fingerprint(dest)}
        self.store.save()
        path.unlink()
        del self.store.files[str(path)]
        self.store.save()
        self.files[self.files.index(path)] = dest
        return dest
