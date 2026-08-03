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
    seams_path = seams if os.path.isabs(seams) else os.path.join(repo, seams)
    if os.path.isfile(seams_path):
        return {"ok": True, "path": seams_path}
    return {
        "ok": False,
        "expected": seams_path,
        "how_to_fix": (
            "缺少缝清单。运行 /seams-init 生成。"
            "缺它时影响传播没有终止条件，会退化成全闭包。"
        ),
    }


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
    missing = [name for name, res in checks.items() if not res.get("ok")]

    emit(
        {
            "ok": not missing,
            "repo": repo,
            "checks": checks,
            "missing": missing,
            "next_step": (
                "全部通过，继续第 2 步。"
                if not missing
                else "停下来，把 missing 与各自的 how_to_fix 告诉用户，"
                "由用户选择补齐后重跑还是降级运行。选降级时记住降级项，"
                "第 6 步要写进产出文件顶部。"
            ),
        }
    )


if __name__ == "__main__":
    main()
