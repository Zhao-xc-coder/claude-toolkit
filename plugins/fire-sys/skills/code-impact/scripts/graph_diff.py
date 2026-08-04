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
import platform_rules  # noqa: E402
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


# 强规则 —— 命中即高置信候选。与 CANDIDATES.md 的 §1/§3/§4/§5/§6 对应
STRONG_RULES = [
    ("§4 人机输出", re.compile(
        r"(^|[_/:])(led|lamp|indicator|lcd|oled|display|screen|backlight"
        r"|buzzer|beep|sounder|horn|relay|actuate|linkage)($|[_/:(])", re.I)),
    ("§5 存储写入", re.compile(
        r"(flash|eeprom|fram|nvs|nvm).*(write|erase|program|save|store)"
        r"|(^|[_/:])(save|store|persist|commit)($|[_/:(])", re.I)),
    ("§3 协议收发", re.compile(
        r"(^|[_/:])(send|recv|receive|transmit|tx|rx)($|[_/:(])", re.I)),
    ("§6 输入入口", re.compile(
        r"(^|[_/:])(key|button|btn|touch)($|[_/:(])"
        r"|(loop|zone|detector|sensor).*(scan|poll|read|sample)", re.I)),
]
# 弱信号 —— 只列清单，不当场问。ISR 的命名模式来自平台预设，这里只放通用部分
WEAK_RULES = re.compile(r"(_task$|encode|decode|crc)", re.I)
# 全大写的叶子函数名，通常是寄存器操作宏或厂商底层 API —— 平台无关
ALLCAPS_LEAF = re.compile(r"^[A-Z][A-Z0-9_]*$")


def func_name(nid: str) -> str:
    """从节点 id 里取函数名。形如 `hal/led.c::set_alarm_led`。"""
    return nid.split("::")[-1].strip()


def node_path(nodes: dict, nid: str) -> str:
    attrs = nodes.get(nid) or {}
    src = attrs.get("source_file") or attrs.get("file") or attrs.get("path") or ""
    if not src and "::" in nid:
        src = nid.split("::")[0]
    return str(src).replace("\\", "/").lstrip("./")


def top_dir(nodes: dict, nid: str) -> str:
    """节点所属的顶层子目录。取不到时返回空串（视作同一目录，不触发边界截断）。"""
    src = node_path(nodes, nid)
    return src.split("/")[0] if "/" in src else ""


def touches_driver(nid: str, nodes: dict, out_adj: dict, rules: dict) -> tuple:
    """这个函数是否直接碰硬件。三条判据，任一成立即可，全部平台无关或来自预设。

    返回 (是否成立, 判据说明)。
    """
    driver_call = rules.get("driver_call") or ""
    driver_dirs = re.compile(rules.get("driver_dirs") or "", re.I)

    for callee in out_adj.get(nid, []):
        # ① 被调用者匹配平台预设的厂商 API 模式
        if driver_call and re.search(driver_call, func_name(callee)):
            return True, f"调用厂商驱动 API（{rules.get('platform')} 预设）"
        # ② 被调用者住在驱动层目录 —— 跨厂商的行业惯例
        callee_path = node_path(nodes, callee)
        if callee_path and driver_dirs.pattern and driver_dirs.match(callee_path):
            return True, "调用驱动层目录下的函数"
        # ③ 被调用者是全大写叶子 —— 通常是寄存器宏或底层 API
        if ALLCAPS_LEAF.match(func_name(callee)) and not out_adj.get(callee):
            return True, "调用全大写叶子（疑似寄存器宏）"
    return False, ""


def classify_candidate(nid: str, nodes: dict, out_adj: dict, rules: dict) -> dict | None:
    """判定是否高置信候选。强规则命中 + 出度≤3 或直接碰硬件。"""
    name = func_name(nid)
    isr_pat = rules.get("isr") or ""
    if WEAK_RULES.search(name) or (isr_pat and re.search(isr_pat, name)):
        return None
    hit = next((rule for rule, pat in STRONG_RULES if pat.search(nid)), None)
    callees = out_adj.get(nid, [])
    is_driver, why = touches_driver(nid, nodes, out_adj, rules)
    if hit is None and is_driver:
        hit = f"§1 寄存器写入（{why}）"
    if hit is None:
        return None
    if len(callees) > 3 and not is_driver:
        return None  # 出度高说明是编排层，真正的缝在它下面
    return {
        "node": nid,
        "rule": hit,
        "out_degree": len(callees),
        "touches_driver": is_driver,
        "driver_evidence": why,
        "source_file": node_path(nodes, nid),
    }


def propagate(seeds, rev_adj, out_adj, nodes, seam_nodes, hubs, rules) -> tuple:
    """三段式停止：枢纽剪枝 → 已登记缝 → 高置信候选 → 目录边界兜底。

    返回 (影响集, 剪枝记录, 未收敛边界, 待确认候选)。
    """
    impact: set = set()
    pruned, unresolved, candidates = [], [], []
    frontier = list(seeds)
    visited = set(seeds)

    while frontier:
        node = frontier.pop()
        impact.add(node)
        if node in seam_nodes and node not in seeds:
            continue  # 到已登记的缝就停，缝本身计入影响集
        node_dir = top_dir(nodes, node)
        for caller in rev_adj.get(node, []):
            if caller in visited:
                continue
            visited.add(caller)

            if caller in hubs:                                   # 1 枢纽剪枝
                impact.add(caller)
                pruned.append({"from": node, "hub": caller, "reason": "枢纽剪枝"})
                continue
            if caller in seam_nodes:                             # 2 已登记的缝
                frontier.append(caller)
                continue
            cand = classify_candidate(caller, nodes, out_adj, rules)
            if cand:                                             # 3 高置信候选
                impact.add(caller)
                candidates.append({**cand, "from": node})
                continue
            caller_dir = top_dir(nodes, caller)
            if node_dir and caller_dir and caller_dir != node_dir:  # 4 目录边界
                impact.add(caller)
                unresolved.append(
                    {"from": node, "boundary": caller,
                     "from_dir": node_dir, "to_dir": caller_dir,
                     "reason": "跨顶层目录，未收敛到已登记的缝"}
                )
                continue
            frontier.append(caller)                              # 5 继续向上
    return impact, pruned, unresolved, candidates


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
    parser.add_argument("--repo", default="",
                        help="被分析仓库路径，用于自动探测平台；不传则只用平台无关规则")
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

    def forward_adjacency(edges: list) -> dict:
        fwd: dict = {}
        for src, dst in edges:
            fwd.setdefault(src, set()).add(dst)
        return {k: sorted(v) for k, v in fwd.items()}

    rules = platform_rules.resolve(os.path.abspath(args.repo)) if args.repo else {
        "platform": "generic",
        "driver_call": "",
        "driver_dirs": platform_rules.DRIVER_DIRS,
        "isr": platform_rules.PRESETS["generic"]["isr"],
        "detected": {"platform": "generic", "confidence": "none",
                     "note": "未传 --repo，跳过平台探测，只用平台无关规则。"},
    }

    impact_head, pruned_h, unres_h, cand_h = propagate(
        seeds_head, reverse_adjacency(head_edges), forward_adjacency(head_edges),
        head_nodes, seam_nodes, hubs, rules,
    )
    impact_base, pruned_b, unres_b, cand_b = propagate(
        seeds_base, reverse_adjacency(base_edges), forward_adjacency(base_edges),
        base_nodes, seam_nodes, hubs, rules,
    )
    impact = impact_head | impact_base

    # base/head 各传播一遍，同一条记录会出现两次 —— 按主键去重后排序，保证重跑稳定
    def dedupe(records: list, key: tuple) -> list:
        seen, out = set(), []
        for rec in sorted(records, key=lambda r: tuple(str(r.get(k, "")) for k in key)):
            sig = tuple(rec.get(k) for k in key)
            if sig not in seen:
                seen.add(sig)
                out.append(rec)
        return out

    pruned = dedupe(pruned_h + pruned_b, ("from", "hub"))
    unresolved = dedupe(unres_h + unres_b, ("from", "boundary"))
    # 候选按「直接碰硬件 > 出度低」排序，前 3 条当场问
    candidates = sorted(
        dedupe(cand_h + cand_b, ("node",)),
        key=lambda c: (not c["touches_driver"], c["out_degree"], c["node"]),
    )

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
            "platform": rules.get("platform"),
            "platform_detection": rules.get("detected"),
            "hub_threshold": threshold,
            "hub_percentile": args.hub_percentile,
            "hubs_hit": sorted({p["hub"] for p in pruned}),
            "pruned": pruned,
            "touched_seams": touched_seams,
            "unresolved_boundaries": unresolved,
            "candidates_to_confirm": candidates[:3],
            "candidates_backlog": candidates[3:],
            "seams_parsed": len(seams),
            "unresolved_seam_specs": unresolved_seams,
            "coverage": {
                "seams_registered": len(seams),
                "seams_touched": len(touched_seams),
                "unresolved_paths": len(unresolved),
                "candidates_pending": len(candidates),
            },
            "clusters": cluster(impact, head_edges + base_edges),
            "next_step": (
                "① candidates_to_confirm 前 3 条当场问用户，每条给填好的完整猜测"
                "（观察方式/安全等级/标准条款），一条缝一个问题；确认后立即写入 SEAMS.md "
                "并用于本次分析。② candidates_backlog 与 unresolved_boundaries 进产出物末尾的"
                "补缝候选清单，不打断。③ clusters 是结构边界，再按凭证（issue/bug 号）"
                "切语义边界。④ coverage 四个数必须写进产出物 —— 缺了它，基于 3 条缝的分析"
                "和基于 30 条缝的分析看起来一模一样。"
            ),
        }
    )


if __name__ == "__main__":
    main()
