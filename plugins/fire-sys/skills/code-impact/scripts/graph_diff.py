"""双图差分 + 反向依赖闭包 + 划簇。这是影响分析的核心算法，固化在这里保证可复现。

影响集 = base 图上的反向依赖 ∪ head 图上的反向依赖。
两张图缺一不可：被删除的调用关系只在 base 图里，新增的节点只在 head 图里。

传播规则：沿反向边（谁调用了我）向上，遇到「缝」停，遇到「枢纽」剪枝并记录。

用法:
    python graph_diff.py --base <base/graph.json> --head <head/graph.json> \
        --changed-files a.c,b.c [--seams SEAMS.md] [--hub-percentile 95]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import (  # noqa: E402
    emit,
    fan_in_counts,
    load_graph,
    percentile,
    reverse_adjacency,
)

SEAM_HEADING = re.compile(r"^##\s+(.+?)\s*$")
SEAM_NODES = re.compile(r"^\s*[-*]\s*\*\*节点\*\*\s*[:：]\s*(.+)$")
SEAM_LEVEL = re.compile(r"^\s*[-*]\s*\*\*安全等级\*\*\s*[:：]\s*(.+)$")
BACKTICKED = re.compile(r"`([^`]+)`")


def parse_seams(path: str) -> list:
    """解析 SEAMS.md。格式见 SEAMS-FORMAT.md。"""
    if not path or not os.path.isfile(path):
        return []
    seams = []
    current = None
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            heading = SEAM_HEADING.match(line)
            if heading:
                if current:
                    seams.append(current)
                current = {"name": heading.group(1), "nodes": [], "safety": "一般"}
                continue
            if not current:
                continue
            nodes = SEAM_NODES.match(line)
            if nodes:
                current["nodes"] = BACKTICKED.findall(nodes.group(1)) or [
                    part.strip() for part in nodes.group(1).split(",") if part.strip()
                ]
                continue
            level = SEAM_LEVEL.match(line)
            if level:
                current["safety"] = level.group(1).strip()
    if current:
        seams.append(current)
    return seams


def resolve_node(spec: str, node_ids: set) -> list:
    """把 SEAMS.md 里的节点写法映射到图上的真实 id。宽容匹配：先精确，再后缀。"""
    if spec in node_ids:
        return [spec]
    tail = spec.split("::")[-1].strip()
    matches = [
        nid
        for nid in node_ids
        if nid == tail or nid.endswith("::" + tail) or nid.endswith("/" + tail)
    ]
    return sorted(matches)


def seed_nodes(nodes: dict, changed_files: list) -> list:
    """改动文件 → 图上的种子节点。source_file 用后缀匹配，规避绝对/相对路径差异。"""
    if not changed_files:
        return []
    normalized = {f.replace("\\", "/").lstrip("./") for f in changed_files}
    seeds = []
    for nid, attrs in nodes.items():
        src = attrs.get("source_file") or attrs.get("file") or attrs.get("path")
        if not src:
            continue
        src_norm = str(src).replace("\\", "/").lstrip("./")
        for changed in normalized:
            if src_norm == changed or src_norm.endswith("/" + changed) or changed.endswith("/" + src_norm):
                seeds.append(nid)
                break
    return sorted(set(seeds))


def propagate(seeds: list, rev_adj: dict, seam_nodes: set, hubs: set) -> tuple[set, list]:
    """沿反向边向上传播。遇缝停、遇枢纽剪枝。返回 (影响集, 剪枝记录)。"""
    impact = set()
    pruned = []
    frontier = list(seeds)
    visited = set(seeds)

    while frontier:
        node = frontier.pop()
        impact.add(node)
        if node in seam_nodes and node not in seeds:
            continue  # 到缝就停，缝本身计入影响集
        for caller in rev_adj.get(node, []):
            if caller in visited:
                continue
            visited.add(caller)
            if caller in hubs:
                impact.add(caller)
                pruned.append({"from": node, "hub": caller, "reason": "枢纽剪枝"})
                continue
            frontier.append(caller)
    return impact, pruned


def cluster(impact: set, edges: list) -> list:
    """在影响子图上做连通分量。按簇内 id 字典序最小值排序，保证重跑结果稳定。"""
    adj: dict = {}
    for src, dst in edges:
        if src in impact and dst in impact:
            adj.setdefault(src, set()).add(dst)
            adj.setdefault(dst, set()).add(src)

    seen = set()
    components = []
    for node in sorted(impact):
        if node in seen:
            continue
        stack = [node]
        seen.add(node)
        group = []
        while stack:
            cur = stack.pop()
            group.append(cur)
            for nxt in sorted(adj.get(cur, ())):
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        components.append(sorted(group))

    components.sort(key=lambda g: g[0])
    return [
        {"cluster_id": idx + 1, "size": len(group), "nodes": group}
        for idx, group in enumerate(components)
    ]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True, help="base 侧 graph.json")
    parser.add_argument("--head", required=True, help="head 侧 graph.json")
    parser.add_argument("--changed-files", default="",
                        help="逗号分隔，或 @文件名（每行一个）")
    parser.add_argument("--seams", default="")
    parser.add_argument("--hub-percentile", type=float, default=95.0)
    parser.add_argument("--hub-threshold", type=int, default=0,
                        help="给定则覆盖分位数计算")
    args = parser.parse_args()

    changed = []
    if args.changed_files.startswith("@"):
        with open(args.changed_files[1:], encoding="utf-8") as fh:
            changed = [line.strip() for line in fh if line.strip()]
    elif args.changed_files:
        changed = [p.strip() for p in args.changed_files.split(",") if p.strip()]

    base_nodes, base_edges = load_graph(args.base)
    head_nodes, head_edges = load_graph(args.head)

    base_ids, head_ids = set(base_nodes), set(head_nodes)
    base_edge_set = set(base_edges)
    head_edge_set = set(head_edges)

    added_edges = sorted(head_edge_set - base_edge_set)
    removed_edges = sorted(base_edge_set - head_edge_set)

    # 枢纽阈值按 head 图的扇入分布定，不用固定数字
    counts = fan_in_counts(head_edges)
    values = list(counts.values())
    threshold = args.hub_threshold or max(2, int(round(percentile(values, args.hub_percentile))))
    hubs = {nid for nid, cnt in counts.items() if cnt >= threshold}

    seams = parse_seams(args.seams)
    seam_nodes: set = set()
    seam_index: dict = {}
    unresolved_seams = []
    for seam in seams:
        resolved = []
        for spec in seam["nodes"]:
            hits = resolve_node(spec, head_ids | base_ids)
            if hits:
                resolved.extend(hits)
            else:
                unresolved_seams.append({"seam": seam["name"], "spec": spec})
        for nid in resolved:
            seam_nodes.add(nid)
            seam_index[nid] = {"seam": seam["name"], "safety": seam["safety"]}

    seeds_head = seed_nodes(head_nodes, changed)
    seeds_base = seed_nodes(base_nodes, changed)
    seeds = sorted(set(seeds_head) | set(seeds_base))

    impact_head, pruned_head = propagate(
        seeds_head, reverse_adjacency(head_edges), seam_nodes, hubs
    )
    impact_base, pruned_base = propagate(
        seeds_base, reverse_adjacency(base_edges), seam_nodes, hubs
    )
    impact = impact_head | impact_base

    # base/head 各传播一遍，同一条剪枝会记录两次 —— 去重后按 (from, hub) 排序
    pruned = [
        {"from": frm, "hub": hub, "reason": reason}
        for frm, hub, reason in sorted(
            {(p["from"], p["hub"], p["reason"]) for p in pruned_head + pruned_base}
        )
    ]

    touched_seams = sorted(
        (
            {
                "node": nid,
                "seam": seam_index[nid]["seam"],
                "safety": seam_index[nid]["safety"],
                "directly_changed": nid in seeds,
            }
            for nid in impact
            if nid in seam_index
        ),
        key=lambda s: (s["seam"], s["node"]),
    )

    emit(
        {
            "ok": True,
            "seeds": seeds,
            "seed_count": len(seeds),
            "impact_nodes": sorted(impact),
            "impact_count": len(impact),
            "nodes_added": sorted(head_ids - base_ids),
            "nodes_removed": sorted(base_ids - head_ids),
            "edges_added": [list(e) for e in added_edges],
            "edges_removed": [list(e) for e in removed_edges],
            "hub_threshold": threshold,
            "hub_percentile": args.hub_percentile,
            "hubs_hit": sorted({p["hub"] for p in pruned}),
            "pruned": pruned,
            "touched_seams": touched_seams,
            "seams_parsed": len(seams),
            "unresolved_seam_specs": unresolved_seams,
            "clusters": cluster(impact, head_edges + base_edges),
            "next_step": (
                "clusters 是结构边界。再按凭证（issue/bug 号）切语义边界："
                "一簇里出现多个不同单号就再切一层。"
                "pruned 与 unresolved_seam_specs 都要写进产出物 —— 前者是无法收敛的传播，"
                "后者说明 SEAMS.md 里的节点在图上找不到，缝清单可能已过期。"
            ),
        }
    )


if __name__ == "__main__":
    main()
