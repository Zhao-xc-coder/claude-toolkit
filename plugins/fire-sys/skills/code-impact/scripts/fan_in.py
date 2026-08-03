"""扇入度统计与枢纽节点识别。

阈值默认取扇入度分布的 95 分位数，而不是固定数字 —— 不同规模的项目固定数字会失准。
阈值与实际扇入度都要写进产出物，让人能判断这个截断合不合理。

用法:
    python fan_in.py --graph <graph.json> [--percentile 95] [--top 30]
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import emit, fan_in_counts, load_graph, percentile  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--graph", required=True)
    parser.add_argument("--percentile", type=float, default=95.0)
    parser.add_argument("--top", type=int, default=30)
    parser.add_argument("--threshold", type=int, default=0,
                        help="给定则覆盖分位数计算")
    args = parser.parse_args()

    _nodes, edges = load_graph(args.graph)
    counts = fan_in_counts(edges)
    if not counts:
        emit(
            {
                "ok": False,
                "error": "图中没有边 —— 无法计算扇入度",
                "hint": "建图时是否漏了 --directed？无向图分不清调用方向。",
            }
        )

    values = list(counts.values())
    threshold = args.threshold or max(2, int(round(percentile(values, args.percentile))))
    hubs = sorted(
        ({"node": nid, "fan_in": cnt} for nid, cnt in counts.items() if cnt >= threshold),
        key=lambda h: (-h["fan_in"], h["node"]),
    )
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[: args.top]

    emit(
        {
            "ok": True,
            "graph": os.path.abspath(args.graph),
            "edge_count": len(edges),
            "nodes_with_incoming": len(counts),
            "threshold": threshold,
            "percentile": args.percentile,
            "hub_count": len(hubs),
            "hubs": hubs,
            "top_fan_in": [{"node": n, "fan_in": c} for n, c in ranked],
            "distribution": {
                "max": max(values),
                "p50": round(percentile(values, 50), 2),
                "p90": round(percentile(values, 90), 2),
                "p95": round(percentile(values, 95), 2),
                "p99": round(percentile(values, 99), 2),
            },
            "note": (
                "命中枢纽的传播不再向上展开，改为标记「广播式改动」。"
                "输出时要问：改动是否改变了该函数的对外契约"
                "（返回值、副作用、耗时、可重入性）？契约未变按局部改动处理，已变视同全局。"
            ),
        }
    )


if __name__ == "__main__":
    main()
