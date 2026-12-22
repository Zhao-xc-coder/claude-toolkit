"""本机证据目录。只跟踪本实例登记的文件，不扫描或删除任意用户路径。"""

import gzip
import json
import os
import queue
import shutil
import tempfile
import threading
import time
from datetime import UTC, datetime
from functools import wraps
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


def log_settings(home):
    """@brief 普通用户共享配置放在 AppData 外。显式隔离的数据域保留独立配置。"""
    default = Path(os.environ["LOCALAPPDATA"]) / "serial-mcp" / "local"
    if home == default or home.resolve() == default.resolve():
        return safe_dir(Path.home() / "SerialMCP")
    return safe_dir(home)


def physical_root(root):
    """@brief 通过实际写入的临时文件句柄核对 Windows 重定向。绝不返回推断的包路径。"""
    root = safe_dir(root)
    root.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        return safe_dir(root.resolve(strict=True))
    import msvcrt

    import win32file

    with tempfile.TemporaryFile(dir=root) as probe:
        name = win32file.GetFinalPathNameByHandle(msvcrt.get_osfhandle(probe.fileno()), 0)
        path = Path(name.removeprefix("\\\\?\\"))
        ensure(path.drive.endswith(":") and path.is_absolute(), "unsafe_path")
        actual = safe_dir(path.parent)
        ensure(os.path.samestat(os.fstat(probe.fileno()), path.stat()), "log_path_mismatch")
    return actual


def locked(method):
    """@brief 后台归档与索引查询共用可重入锁，避免清理和轮转交错。"""

    @wraps(method)
    def call(self, *args, **kwargs):
        """@brief 同一次索引操作必须读到相同的保护集合。"""
        with self.lock:
            return method(self, *args, **kwargs)

    return call


def interrupted_position(path, entry):
    """@brief 只核对同一个中断文件的末尾完整事件。残行、身份不符或无法确认时返回未知。"""
    try:
        fp = fingerprint(path)
        ensure(fp[:2] == entry["id"][:2] and path.suffix == ".jsonl", "changed")
        with path.open("rb") as source:
            source.seek(max(0, fp[2] - 1048576))
            rows = source.read(1048576).split(b"\n")
        ensure(fingerprint(path) == fp and len(rows) >= 2, "incomplete")
        last = json.loads(rows[-2])
        ensure(
            isinstance(last, dict)
            and last.get("task") == entry["run"]
            and type(last.get("seq")) is int,
            "invalid",
        )
        return last["seq"]
    except (OSError, ValueError, Refusal, RecursionError):
        return None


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
        configured=False,
    ):
        """@brief 初始化受管区。容量单位字节，周期及保留期单位秒。"""
        self.lock = threading.RLock()
        self.home = safe_dir(home)
        self.home.mkdir(parents=True, exist_ok=True)
        self.index = self.home / "storage-index.json"
        self.quota, self.reserve, self.retention = quota, reserve, retention
        self.segment, self.period, self.allow_cleanup = segment, period, allow_cleanup
        self.clock = clock
        self.previews = {}
        self.budget_until = 0
        self.balance = 0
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
        self.configured = configured
        self.setting = None
        if configured:
            self._resolve_history()
            self.refresh_root()
        elif not self.data["roots"]:
            self.switch(self.home / "logs")
        self.root = safe_dir(self.data["current"])
        self.save()

    def _resolve_history(self):
        """@brief 只修正历史索引的地址，不搬移文件。未知根继续阻止不完整清理。"""
        for old in self.data["roots"].copy():
            try:
                parent = safe_dir(old)
                actual = safe_dir(parent.resolve(strict=True))
                if actual == parent or actual.is_relative_to(parent):
                    continue
                changes = {
                    key: str(actual / Path(key).name)
                    for key in self.files
                    if Path(key).parent == parent
                }
                # 仅在同一文件身份得到证实时重映射整个根。不得将同名文件纳入清理。
                if any(
                    new in self.files or fingerprint(Path(new))[:2] != self.files[key]["id"][:2]
                    for key, new in changes.items()
                ):
                    continue
            except (OSError, Refusal):
                continue
            for key, new in changes.items():
                self.files[new] = self.files.pop(key)
            self.data["roots"].remove(old)
            if str(actual) not in self.data["roots"]:
                self.data["roots"].append(str(actual))

    @locked
    def refresh_root(self):
        """@brief 无在途采集时应用用户级设置，旧版显式配置仍有效。"""
        if not self.configured:
            return
        base = log_settings(self.home)
        marker = base / "log-root.json"
        if not marker.exists():
            marker = self.home / "log-root.json"
        ensure(not marker.is_symlink(), "unsafe_path")
        selected = base / "logs"
        if marker.is_file():
            selected = safe_dir(json.loads(marker.read_text(encoding="utf8"))["directory"])
        if selected != self.setting:
            self.switch(physical_root(selected))
            self.setting = selected

    @locked
    def save(self):
        """@brief 状态变更先同步登记，未登记的文件不参加自动清理。"""
        # 没有可恢复索引时由调用者报告证据不完整。
        self.budget_until = 0
        atom(self.index, self.data)

    @locked
    def switch(self, root):
        """@brief 仅本地管理端更换保存位置，旧根和已有文件保持原位。"""
        path = safe_dir(root)
        path.mkdir(parents=True, exist_ok=True)
        if str(path) not in self.data["roots"]:
            self.data["roots"].append(str(path))
        self.root = path
        self.data["current"] = str(path)
        self.save()

    @locked
    def register(self, path, run, reasons, project="", category="continuous"):
        """@brief 仅登记本轮刚创建的受管样本，初始保护原因由服务给定。"""
        # 项目正式证据不允许出现在清理范围。
        ensure(path.parent == self.root and path.name.startswith("run-"), "not_managed")
        self.files[str(path)] = {
            "run": run,
            "category": category,
            "project": project,
            "reasons": sorted(set(reasons)),
            "time": self.clock(),
            "id": fingerprint(path),
        }
        self.save()

    @locked
    def finish(self, path, interrupted):
        """@brief 文本和结构化分段采用同一套保留、保护和回收规则。"""
        entry = self.files[str(path)]
        fp = fingerprint(path)
        ensure(fp[:2] == entry["id"][:2], "changed")
        entry["id"] = fp
        entry["time"] = self.clock()
        if interrupted and "interrupted" not in entry["reasons"]:
            entry["reasons"].append("interrupted")
        entry["reasons"].remove("active")
        self.save()

    @locked
    def status(self, project=None, run=None, root=None, after=None, before=None):
        """@brief 返回各根实际内容字节、保护原因和无法访问的项。"""
        unknown = []
        free = None
        total = protected = eligible = 0
        details = []
        wanted = root
        for registered in self.data["roots"]:
            if wanted and registered != wanted:
                continue
            try:
                if not safe_dir(registered).is_dir():
                    unknown.append(registered)
                elif Path(registered) == self.root:
                    free = shutil.disk_usage(registered).free
            except (OSError, Refusal):
                unknown.append(registered)
        for name, entry in self.files.items():
            path = Path(name)
            if (
                (run and run != entry["run"])
                or (project and project != entry.get("project"))
                or (wanted and wanted != str(path.parent))
                or (after is not None and entry["time"] < after)
                or (before is not None and entry["time"] >= before)
            ):
                continue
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
                {
                    "path": name,
                    "run": entry["run"],
                    **(
                        {
                            "last_saved": interrupted_position(path, entry),
                            "possible_gap": True,
                            "effect": "unknown",
                            "recovery": "review_before_reacquire",
                        }
                        if "interrupted" in reasons
                        else {}
                    ),
                    "project": entry.get("project", ""),
                    "size": size,
                    "reasons": reasons,
                    "identity": fp,
                    "category": entry.get("category", "legacy"),
                }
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
            "budget_remaining": None if unknown else max(0, self.quota - total),
            "action": (
                "check_missing_roots"
                if unknown
                else (
                    "change_root_or_budget"
                    if level == 3
                    else "preview_cleanup"
                    if level == 2
                    else "monitor"
                    if level
                    else "none"
                )
            ),
            "cleanup_tool": "serial_storage_cleanup",
        }

    def _auto_scope(self, project):
        """@brief 只有本机明确给出的项目、根、普通日志和时间窗同时匹配才授予自动清理。"""
        file = self.home / "auto-cleanup.json"
        try:
            ensure(project and file.is_file() and not file.is_symlink(), "auto_disabled")
            scope = json.loads(file.read_text(encoding="utf8"))
            if (
                scope["project"] == project
                and scope["root"] == str(self.root)
                and scope["category"] == "continuous"
                and scope["issued"] <= self.clock() < scope["until"]
            ):
                return scope
        except (OSError, KeyError, ValueError, TypeError, Refusal):
            return None
        return None

    @locked
    def protect(self, path, reason, enabled=True):
        """@brief 独立引用按来源保存。调用者只能改变自己的外部引用，不能解除活动及中断保护。"""
        ensure(
            reason.startswith(("reference/", "defect/", "pin/", "critical/"))
            and len(reason.split("/", 1)[1]) > 0,
            "protection",
        )
        entry = self.files[str(path)]
        reasons = set(entry["reasons"])
        if enabled:
            reasons.add(reason)
        else:
            reasons.discard(reason)
        entry["reasons"] = sorted(reasons)
        self.save()

    @locked
    def charge(self, size, project):
        """@brief 各写线程共享额度。每次写前检查卷余量，按实际新增量扣减，索引变更或一秒后重核全量。"""
        if time.monotonic() >= self.budget_until or size > self.balance:
            used = self.preflight(size, project)
            self.balance = self.quota - used
            self.budget_until = time.monotonic() + 1
        ensure(shutil.disk_usage(self.root).free - size >= self.reserve, "low_space")
        self.balance -= size

    @locked
    def preflight(self, expected=0, project=""):
        """@brief 对新采集检查容量和卷余量，不能借用保护文件的占用。"""
        s = self.status()
        if s["level"] == 3 or s["known_bytes"] + expected > self.quota:
            scope = self._auto_scope(project)
            if scope and not s["unavailable"]:
                eligible = [
                    r
                    for r in s["details"]
                    if not r["reasons"]
                    and r["category"] == "continuous"
                    and r["project"] == project
                    and Path(r["path"]).parent == self.root
                ]
                # 每件删除前重新核实专项授权，撤销即时停止。无需删除时不扩大范围。
                for row in eligible:
                    if self._auto_scope(project) != scope:
                        break
                    self._remove([row])
                    s = self.status()
                    if s["level"] < 3 and s["known_bytes"] + expected <= self.quota:
                        break
        # 估算本轮新增量，不推断将来一定有可回收空间。
        ensure(
            s["total_bytes"] is not None
            and s["level"] < 3
            and s["known_bytes"] + expected <= self.quota,
            "budget",
        )
        ensure(s["free_bytes"] is not None and s["free_bytes"] - expected >= self.reserve, "low_space")

        return s["known_bytes"]

    @locked
    def cleanup(self, owner, preview_id=None, **filters):
        """@brief 预览仅绑定当前入口。复查全部候选后按本机策略执行，失效须重新预览。"""
        s = self.status(**filters)
        rows = [item for item in s["details"] if not item["reasons"]]
        if preview_id is None:
            key = identity()
            # 同一入口的新预览废弃旧授权引用。
            self.previews[owner] = (key, self.clock(), rows, filters)
            return {
                "preview_id": key,
                "count": len(rows),
                "bytes": s["eligible_bytes"],
                "details": s["details"],
                "unavailable": s["unavailable"],
                "execution_allowed": self.allow_cleanup,
            }
        allowed = self.allow_cleanup
        if not allowed:
            # 只有本地交互式管理器可以独立确认本次预览。远程请求不能指定文件路径。
            ensure(len(preview_id) == 32 and preview_id.isalnum(), "cleanup_denied")
            token = self.home / ("confirmed-" + preview_id + ".json")
            if token.is_file() and not token.is_symlink():
                data = json.loads(token.read_text(encoding="utf8"))
                token.unlink()
                allowed = data.get("preview_id") == preview_id and time.time() < data.get("until", 0)
        ensure(allowed and not s["unavailable"], "cleanup_denied")
        old = self.previews.pop(owner, None)
        ensure(
            old
            and old[0] == preview_id
            and 0 <= self.clock() - old[1] < 60
            and old[2] == rows
            and old[3] == filters,
            "preview_changed",
        )
        removed, failed = self._remove(rows)
        free = self.status()["free_bytes"]
        return {
            "removed_bytes": removed,
            "failed": failed,
            "skipped": len(s["details"]) - len(rows),
            "volume_free_delta": free - s["free_bytes"]
            if None not in (free, s["free_bytes"])
            else None,
        }

    def _remove(self, rows):
        """@brief 在索引锁内逐一验证身份。根外文件永远不随父目录递归删除。"""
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
        return removed, failed


class Journal:
    """每个采集任务的连续分段。暂存异常停止后不继续伪装完整。"""

    def __init__(self, store, run, mode, project="", *, log_format="off"):
        """@brief 创建采集生命周期，空闲时不建空段。"""
        ensure(mode in {"continuous", "formal", "fault"}, "capture_mode")
        store.preflight(project=project)
        self.store, self.run, self.mode = store, run, mode
        self.project = project
        self.path = None
        self.count = 0
        self.last = None
        self.error = None
        self.files = []
        self.root = store.root
        self.text = None
        if log_format != "off":
            from .textlog import TextLog

            self.text = TextLog(store, run, mode, project, log_format)

    @property
    def log_files(self):
        """@brief 与既有 files 字段分开，避免旧读者将 .log 当成 JSONL 回放。"""
        return list(self.text.files) if self.text else []

    def finish(self):
        """@brief 仅在整个采集结束时关闭文本日志。JSONL 单段轮转不截断文本行。"""
        if self.text:
            try:
                self.text.close(self.error)
            except (OSError, Refusal, ValueError):
                self.error = self.error or "incomplete_capture"
        self.seal()

    def seal(self):
        """@brief 结束当前分段，最后写入时间作为保留期基点。"""
        if self.path is None:
            return
        # 最后一个写入完成后才移除活动保护。
        self.store.finish(self.path, self.error)
        self.path = None

    def append(self, event):
        """@brief 以完整事件为单位轮转。写入失败后保留最后成功事件编号。"""
        if self.error:
            return
        try:
            line = (json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
            self.store.charge(len(line), self.project)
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
                self.store.register(path, self.run, reasons, self.project, self.mode)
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
            if self.text:
                self.text.append(event)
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
            try:
                out.write(gzip.compress(raw))
                out.flush()
                ensure(gzip.decompress(dest.read_bytes()) == raw, "compression")
            except (OSError, ValueError, EOFError, Refusal):
                out.close()
                dest.unlink(missing_ok=True)
                self.store.files[str(path)]["reasons"].append("compression_failed")
                self.store.save()
                raise
        # 故障时原始文件仍在；先保留登记再删除原件。
        self.store.files[str(dest)] = {**entry, "id": fingerprint(dest)}
        self.store.save()
        path.unlink()
        del self.store.files[str(path)]
        self.store.save()
        self.files[self.files.index(path)] = dest
        return dest


class QueuedJournal:
    """接收侧非阻塞投递。一个工作线程拥有该轮分段，压力超限后明确报告不完整。"""

    def __init__(self, store, run, mode, project, capacity=1024, *, log_format="off"):
        """@brief 初始化受管区。@param capacity 按事件限制未归档队列长度。"""
        self.writer = Journal(store, run, mode, project, log_format=log_format)
        self.root = self.writer.root
        self.jobs = queue.Queue(capacity)
        self.peak = 0
        self.error = None
        self.path = None  # 轮转由后台线程定期检查，无须在服务循环做磁盘写入。
        self.stop = threading.Event()
        self.worker = threading.Thread(target=self._work, name="serial-archive", daemon=True)
        self.worker.start()

    @property
    def files(self):
        """@brief 只返回路径快照。"""
        return list(self.writer.files)

    @property
    def log_files(self):
        return self.writer.log_files

    @property
    def last(self):
        """@brief 最后一项已完成写入的序号，不以提交序号冒充。"""
        return self.writer.last

    def append(self, event):
        """@brief 满队列不再接纳，已接纳的前缀仍然归档。"""
        if self.error or self.stop.is_set():
            return
        try:
            self.jobs.put_nowait(event)
            self.peak = max(self.peak, self.jobs.qsize())
        except queue.Full:
            self.error = "archive_overflow"

    def _work(self):
        """@brief 逐事件轮转，封存后再压缩。始终保留最后可信位置。"""
        w = self.writer
        try:
            while not self.stop.is_set() or not self.jobs.empty():
                try:
                    event = self.jobs.get(timeout=0.05)
                except queue.Empty:
                    event = None
                with w.store.lock:
                    previous = w.path
                    if event is not None:
                        w.append(event)
                    elif w.path and w.store.clock() - w.opened >= w.store.period:
                        w.seal()
                    if w.error:
                        self.error = w.error
                        break
                    if previous and previous != w.path and w.mode == "continuous":
                        w.compress(previous)
        except (OSError, ValueError, Refusal, KeyError):
            self.error = "archive_failed"
        # 分段压缩失败也要封存仍在写入的文本及 JSONL，防止它们长期停留在活动状态。
        try:
            with w.store.lock:
                previous = w.path
                w.error = self.error
                w.finish()
                self.error = w.error
                if previous and w.mode == "continuous" and not self.error:
                    w.compress(previous)
        except (OSError, ValueError, Refusal, KeyError):
            self.error = "archive_failed"

    def seal(self):
        """@brief 限时排空。超时则不签署完整封存。"""
        self.stop.set()
        self.worker.join(3)
        if self.worker.is_alive():
            self.error = "archive_pending"

    def finish(self):
        self.seal()
