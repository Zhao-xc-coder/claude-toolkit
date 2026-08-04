"""三道前置检查：graphify 可用 / 目标仓库已建图 / SEAMS.md 存在。

任一不过时**不要自行降级** —— 把 missing 清单交给用户，由用户选择补齐还是降级。

用法:
    python precheck.py --repo <仓库路径> [--seams SEAMS.md] [--graph-dir graphify-out]
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import emit, git_try  # noqa: E402

GRAPHIFY_SKILL = os.path.join(
    os.path.expanduser("~"), ".claude", "skills", "graphify"
)


def check_graphify() -> dict:
    """graphify 是否可用。优先找 CLI，其次找已安装的 skill 目录。"""
    cli = shutil.which("graphify")
    if cli:
        version = ""
        try:
            proc = subprocess.run(
                [cli, "--version"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            version = proc.stdout.strip() or proc.stderr.strip()
        except (OSError, subprocess.TimeoutExpired):
            pass
        return {"ok": True, "cli": cli, "version": version}

    if os.path.isdir(GRAPHIFY_SKILL):
        marker = os.path.join(GRAPHIFY_SKILL, ".graphify_version")
        version = ""
        if os.path.isfile(marker):
            try:
                with open(marker, encoding="utf-8") as fh:
                    version = fh.read().strip()
            except OSError:
                pass
        return {
            "ok": False,
            "skill_dir": GRAPHIFY_SKILL,
            "version": version,
            "how_to_fix": (
                "graphify skill 已安装但 CLI 不在 PATH。"
                "先运行一次 /graphify 让它完成解释器探测与安装，"
                "或手动激活 graphify 所在的 Python 环境。"
            ),
        }

    return {
        "ok": False,
        "how_to_fix": "未检测到 graphify。安装后再运行本 skill。",
    }


def check_graph(repo: str, graph_dir: str) -> dict:
    graph_path = os.path.join(repo, graph_dir, "graph.json")
    if os.path.isfile(graph_path):
        size = os.path.getsize(graph_path)
        return {"ok": True, "path": graph_path, "bytes": size}
    return {
        "ok": False,
        "expected": graph_path,
        "how_to_fix": (
            f"目标仓库尚未建图。运行 `/graphify {repo} --directed` 建立首个图。"
            "首次建图对大仓库可能需要几十分钟 —— 先告知用户预估耗时并征求同意，不要自动开跑。"
        ),
    }


def check_seams(repo: str, seams: str) -> dict:
    """软门槛：SEAMS.md 靠使用增量长起来，缺失或很短都是正常起步状态，不挡路。"""
    seams_path = seams if os.path.isabs(seams) else os.path.join(repo, seams)
    if not os.path.isfile(seams_path):
        return {
            "ok": True,
            "soft": True,
            "seam_count": 0,
            "path": seams_path,
            "note": (
                "尚无缝清单 —— 起步状态，不影响本次分析。传播会退到目录边界兜底，"
                "并在撞上高置信边界时当场问用户（限 3 条）。"
                "产出物必须如实报出缝覆盖度。"
            ),
        }
    count = 0
    try:
        with open(seams_path, encoding="utf-8") as fh:
            count = sum(1 for line in fh if line.startswith("## "))
    except OSError:
        pass
    result = {"ok": True, "soft": True, "path": seams_path, "seam_count": count}
    if count < 5:
        result["note"] = (
            f"缝清单只有 {count} 条，仍处于起步阶段。本次分析的未收敛路径会偏多，"
            "这是预期内的 —— 把覆盖度如实写进产出物即可。"
        )
    return result


def check_worktree_clean(repo: str) -> dict:
    code, out, err = git_try(repo, "status", "--porcelain")
    if code != 0:
        return {"ok": False, "error": err.strip() or "git status 失败"}
    dirty = [line for line in out.splitlines() if line.strip()]
    if not dirty:
        return {"ok": True}
    return {
        "ok": False,
        "dirty_entries": dirty[:50],
        "dirty_count": len(dirty),
        "how_to_fix": (
            "工作区有未提交改动。产出物必须对应一个确定的 commit 才能归档与复现，"
            "请先提交或自行 stash。本工具不会替你 stash。"
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    parser.add_argument("--seams", default="SEAMS.md")
    parser.add_argument("--graph-dir", default="graphify-out")
    args = parser.parse_args()

    repo = os.path.abspath(args.repo)
    if not os.path.isdir(os.path.join(repo, ".git")):
        code, out, _ = git_try(repo, "rev-parse", "--git-dir")
        if code != 0:
            emit({"ok": False, "error": "不是 git 仓库", "repo": repo})

    checks = {
        "graphify": check_graphify(),
        "graph": check_graph(repo, args.graph_dir),
        "seams": check_seams(repo, args.seams),
        "worktree_clean": check_worktree_clean(repo),
    }
    # seams 是软门槛，不进 missing —— 缝清单靠使用增量长起来，缺它不该挡路
    missing = [
        name
        for name, res in checks.items()
        if not res.get("ok") and not res.get("soft")
    ]

    emit(
        {
            "ok": not missing,
            "repo": repo,
            "checks": checks,
            "missing": missing,
            "seam_count": checks["seams"].get("seam_count", 0),
            "next_step": (
                "硬门槛全过，继续第 2 步。"
                if not missing
                else "停下来，把 missing 与各自的 how_to_fix 告诉用户，"
                "由用户选择补齐后重跑还是降级运行。选降级时记住降级项，"
                "第 6 步要写进产出文件顶部。"
            ),
        }
    )


if __name__ == "__main__":
    main()
