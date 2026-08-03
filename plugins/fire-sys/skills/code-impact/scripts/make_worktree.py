"""临时 worktree 的建立与清理。base 图在这里建，主工作区永不改动。

用法:
    python make_worktree.py --repo <路径> --sha <base_sha> --create
    python make_worktree.py --repo <路径> --path <worktree路径> --remove
    python make_worktree.py --repo <路径> --cleanup        # 清理本工具留下的所有残留

--create 之后必须 --remove，异常路径也要删。--cleanup 是兜底：上一次跑崩了留下的残留，
下一次开跑前清掉，避免 `git worktree list` 里堆积僵尸条目。
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import emit, git, git_try  # noqa: E402

PREFIX = "code-impact-base-"


def create(repo: str, sha: str) -> None:
    git_try(repo, "worktree", "prune")
    path = tempfile.mkdtemp(prefix=PREFIX)
    # mkdtemp 已经建了目录，git worktree add 需要目录不存在
    os.rmdir(path)
    code, _, err = git_try(repo, "worktree", "add", "--detach", path, sha)
    if code != 0:
        emit(
            {
                "ok": False,
                "error": "worktree 创建失败",
                "detail": err.strip(),
                "hint": "确认 git 版本 >= 2.5，且 sha 可解析。",
            }
        )
    emit(
        {
            "ok": True,
            "worktree": path,
            "sha": sha,
            "next_step": (
                f"在 {path} 里建 base 图：graphify {path} --directed。"
                "建完务必 --remove。"
            ),
        }
    )


def remove(repo: str, path: str) -> None:
    code, _, err = git_try(repo, "worktree", "remove", "--force", path)
    removed_by_git = code == 0
    leftover = os.path.isdir(path)
    if leftover:
        # git 拒绝时强制清目录，再 prune 掉登记项
        shutil.rmtree(path, ignore_errors=True)
    git_try(repo, "worktree", "prune")
    emit(
        {
            "ok": not os.path.isdir(path),
            "path": path,
            "removed_by_git": removed_by_git,
            "forced_rmtree": leftover,
            "detail": err.strip(),
        }
    )


def cleanup(repo: str) -> None:
    git_try(repo, "worktree", "prune")
    listing = git(repo, "worktree", "list", "--porcelain")
    removed = []
    current = None
    for line in listing.splitlines():
        if line.startswith("worktree "):
            current = line[len("worktree "):].strip()
            base = os.path.basename(current)
            if base.startswith(PREFIX):
                git_try(repo, "worktree", "remove", "--force", current)
                if os.path.isdir(current):
                    shutil.rmtree(current, ignore_errors=True)
                removed.append(current)
    git_try(repo, "worktree", "prune")

    # 临时目录里可能还有 git 已经不认识的残骸
    tmp_root = tempfile.gettempdir()
    orphans = []
    try:
        for name in os.listdir(tmp_root):
            if name.startswith(PREFIX):
                full = os.path.join(tmp_root, name)
                shutil.rmtree(full, ignore_errors=True)
                orphans.append(full)
    except OSError:
        pass

    emit({"ok": True, "removed": removed, "orphans_cleared": orphans})


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    parser.add_argument("--sha")
    parser.add_argument("--path")
    parser.add_argument("--create", action="store_true")
    parser.add_argument("--remove", action="store_true")
    parser.add_argument("--cleanup", action="store_true")
    args = parser.parse_args()

    repo = os.path.abspath(args.repo)

    if args.cleanup:
        cleanup(repo)
    elif args.create:
        if not args.sha:
            emit({"ok": False, "error": "--create 需要 --sha"})
        create(repo, args.sha)
    elif args.remove:
        if not args.path:
            emit({"ok": False, "error": "--remove 需要 --path"})
        remove(repo, os.path.abspath(args.path))
    else:
        emit({"ok": False, "error": "需要 --create / --remove / --cleanup 之一"})


if __name__ == "__main__":
    main()
