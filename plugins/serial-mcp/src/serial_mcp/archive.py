"""只读回放已登记、可核实的本轮原始分段。空洞和遮蔽各自保留坐标。"""

import gzip
import json
from itertools import groupby
from pathlib import Path

from .runtime import Refusal, ensure
from .storage import fingerprint


def restore(store, task, epoch, start, end):
    """@brief 由读者的已授权区间反查封存段。@return 定长工作区及逐字节来源，不返回任意文件内容。"""
    data = bytearray(end - start)
    quality = bytearray(end - start)
    with store.lock:
        for name, meta in store.files.items():
            if meta["run"] != task or "active" in meta["reasons"]:
                continue
            path = Path(name)
            if path.suffix == ".log":
                continue
            try:
                ensure(
                    str(path.parent) in store.data["roots"] and path.name.startswith("run-"),
                    "not_managed",
                )
                ensure(fingerprint(path) == meta["id"], "changed")
                reader = gzip.open if path.suffix == ".gz" else open
                # 解压、校验整段后才可采用任何一条记录。范围限定防止大文件挤占内存。
                with reader(path, "rb") as stream:
                    entries = extract(stream, task, epoch, start, end)
                ensure(fingerprint(path) == meta["id"], "changed")
            except (OSError, EOFError, ValueError, TypeError, KeyError, Refusal):
                continue
            for a, b, part in entries:
                for i in range(a - start, b - start):
                    if part is None or quality[i] == 2:
                        quality[i] = 2
                    elif quality[i] and (quality[i] != 1 or data[i] != part[start + i - a]):
                        quality[i] = 3
                    else:
                        quality[i] = 1
                        data[i] = part[start + i - a]
    return data, quality


def extract(stream, task, epoch, start, end):
    """@brief 仅提取目标 RX，忽略发端及其他应用轮次。"""
    result = []
    count = 0
    for line in stream:
        row = json.loads(line)
        if (
            row.get("task") != task
            or row.get("epoch") != epoch
            or row.get("kind") not in ("rx", "masked")
        ):
            continue
        lo, hi = row["start"], row["end"]
        a, b = max(start, lo), min(end, hi)
        if b <= a:
            continue
        count += b - a
        ensure(count <= end - start, "overlap")
        part = None
        if row["kind"] == "rx":
            raw = bytes.fromhex(row["hex"])
            ensure(len(raw) == hi - lo, "length")
            part = raw[a - lo : b - lo]
        result.append((a, b, part))
    return result


def view(ring, start, end, archived=None):
    """@brief 合并内存和已封存原文。禁止把不连续片段拼成一条可匹配的响应。"""
    offset = max(start, min(end, ring.start))
    data, flags = (
        archived if archived is not None else (bytearray(offset - start), bytearray(offset - start))
    )
    chunk, _ = ring.slice(offset, end)
    data.extend(chunk)
    flags.extend(b"\x04" * len(chunk))
    for a, b in ring.hidden(offset, end):
        flags[a - start : b - start] = b"\x02" * (b - a)
    parts = []
    missing = []
    masked = []
    pos = 0
    for flag, run in groupby(flags):
        limit = pos + sum(1 for _ in run)
        bounds = [start + pos, start + limit]
        if flag in (1, 4):
            parts.append(
                {
                    "start": bounds[0],
                    "end": bounds[1],
                    "source": "archive" if flag == 1 else "memory",
                    "hex": data[pos:limit].hex(),
                }
            )
        elif flag == 2:
            masked.append(bounds)
        else:
            missing.append(bounds)
        pos = limit
        ensure(len(parts) + len(missing) + len(masked) <= 512, "reduce_page")
    continuous = not masked and (not missing or (len(missing) == 1 and missing[0][0] == start))
    return {
        "parts": parts,
        "masked": masked,
        "gaps": missing,
        "missing": missing[0] if missing else [],
        "hex": "".join(item["hex"] for item in parts) if continuous else "",
        "data_start": parts[0]["start"] if parts else end,
        "complete": not missing and not masked,
    }
