"""共用工具：git 调用、JSON 输出、图加载。纯标准库。"""
from __future__ import annotations

import json
import os
import subprocess
import sys


def _force_utf8_stdout() -> None:
    """Windows 控制台默认 GBK，中文 JSON 会变成乱码。强制 UTF-8。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass


def emit(payload: dict, ok: bool = True) -> None:
    """统一输出：UTF-8 JSON 到 stdout，退出码反映 ok。"""
    _force_utf8_stdout()
    payload.setdefault("ok", ok)
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=1))
    sys.stdout.write("\n")
    sys.stdout.flush()
    sys.exit(0 if payload["ok"] else 1)


def die(reason: str, **extra) -> None:
    emit({"ok": False, "error": reason, **extra})


def git(repo: str, *args: str, check: bool = True) -> str:
    """在 repo 里跑 git，返回 stdout。绝不触碰主工作区状态的命令由调用方保证。"""
    cmd = ["git", "-C", repo, *args]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if check and proc.returncode != 0:
        die(
            "git 命令失败",
            cmd=" ".join(cmd),
            returncode=proc.returncode,
            stderr=proc.stderr.strip(),
        )
    return proc.stdout


def git_try(repo: str, *args: str) -> tuple[int, str, str]:
    """不 die 的版本，返回 (returncode, stdout, stderr)。"""
    proc = subprocess.run(
        ["git", "-C", repo, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return proc.returncode, proc.stdout, proc.stderr


def load_graph(path: str) -> tuple[dict, list]:
    """加载 graphify 的 graph.json。

    容忍两种常见形状：
      {"nodes": [...], "links": [...]}   (networkx node-link)
      {"nodes": [...], "edges": [...]}

    返回 (nodes_by_id, edges) —— edges 是 (source, target) 二元组列表。
    """
    if not os.path.isfile(path):
        die("graph.json 不存在", path=path)
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        die("graph.json 无法解析", path=path, detail=str(exc))

    raw_nodes = data.get("nodes") or []
    nodes: dict = {}
    for node in raw_nodes:
        if isinstance(node, dict):
            nid = node.get("id") or node.get("name") or node.get("label")
            if nid is not None:
                nodes[str(nid)] = node
        else:
            nodes[str(node)] = {"id": str(node)}

    raw_edges = data.get("links")
    if raw_edges is None:
        raw_edges = data.get("edges") or []

    edges = []
    for edge in raw_edges:
        if isinstance(edge, dict):
            src = edge.get("source")
            dst = edge.get("target")
            if src is None or dst is None:
                continue
            # networkx 有时把 source/target 存成节点对象
            if isinstance(src, dict):
                src = src.get("id")
            if isinstance(dst, dict):
                dst = dst.get("id")
            edges.append((str(src), str(dst)))
        elif isinstance(edge, (list, tuple)) and len(edge) >= 2:
            edges.append((str(edge[0]), str(edge[1])))

    return nodes, edges


def reverse_adjacency(edges: list) -> dict:
    """source -> target 的边集，转成 target -> [source]（谁调用了我）。"""
    rev: dict = {}
    for src, dst in edges:
        rev.setdefault(dst, set()).add(src)
    return {k: sorted(v) for k, v in rev.items()}


def fan_in_counts(edges: list) -> dict:
    counts: dict = {}
    for _src, dst in edges:
        counts[dst] = counts.get(dst, 0) + 1
    return counts


def percentile(values: list, pct: float) -> float:
    """线性插值分位数。values 非空。"""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    pos = (len(ordered) - 1) * (pct / 100.0)
    low = int(pos)
    high = min(low + 1, len(ordered) - 1)
    frac = pos - low
    return ordered[low] * (1 - frac) + ordered[high] * frac
