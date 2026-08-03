"""把任意形式的 ref 规范化成 {base_sha, head_sha}。

接受：分支名、tag、完整或缩写 SHA、`#123` / `pr/123` / `pull/123` 形式的 PR 号。
本地找不到时自动 fetch —— fetch 只增加 remote-tracking ref，不改工作区、不改本地分支。
pull / merge / rebase / reset / checkout 一律不做。

用法:
    python resolve_ref.py --repo <路径> --ref <分支|SHA|PR号> [--trunk main] [--remote origin]
"""
from __future__ import annotations

import argparse
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import emit, git, git_try  # noqa: E402

PR_PATTERNS = (
    re.compile(r"^#(\d+)$"),
    re.compile(r"^(?:pr|pull)[/#-](\d+)$", re.IGNORECASE),
    re.compile(r"^(\d+)$"),
)


def as_pr_number(ref: str) -> str | None:
    for pattern in PR_PATTERNS:
        match = pattern.match(ref.strip())
        if match:
            return match.group(1)
    return None


def rev_parse(repo: str, rev: str) -> str | None:
    code, out, _ = git_try(repo, "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}")
    sha = out.strip()
    return sha if code == 0 and sha else None


def resolve_head(repo: str, ref: str, remote: str) -> tuple[str, list]:
    """返回 (head_sha, 做过的 fetch 动作列表)。"""
    actions: list = []

    pr_num = as_pr_number(ref)
    if pr_num:
        local_ref = f"refs/remotes/{remote}/pr/{pr_num}"
        code, _, err = git_try(
            repo, "fetch", remote, f"pull/{pr_num}/head:{local_ref}", "--force"
        )
        actions.append(
            {
                "action": "fetch",
                "target": f"pull/{pr_num}/head",
                "ok": code == 0,
                "detail": err.strip(),
            }
        )
        sha = rev_parse(repo, local_ref)
        if sha:
            return sha, actions
        emit(
            {
                "ok": False,
                "error": f"无法取到 PR #{pr_num}",
                "hint": "确认远端是 GitHub 且 PR 号正确；GitLab 的合并请求用 merge-requests/<n>/head。",
                "actions": actions,
            }
        )

    sha = rev_parse(repo, ref)
    if sha:
        actions.append({"action": "local-hit", "target": ref, "ok": True})
        return sha, actions

    # 本地没有 —— fetch 后再试
    code, _, err = git_try(repo, "fetch", remote, "--tags", "--prune")
    actions.append({"action": "fetch", "target": remote, "ok": code == 0,
                    "detail": err.strip()})

    for candidate in (ref, f"{remote}/{ref}", f"refs/tags/{ref}"):
        sha = rev_parse(repo, candidate)
        if sha:
            actions.append({"action": "resolved-after-fetch", "target": candidate,
                            "ok": True})
            return sha, actions

    # 可能是一个只存在于远端的裸 SHA
    if re.fullmatch(r"[0-9a-fA-F]{7,40}", ref):
        code, _, err = git_try(repo, "fetch", remote, ref)
        actions.append({"action": "fetch-sha", "target": ref, "ok": code == 0,
                        "detail": err.strip()})
        sha = rev_parse(repo, ref) or rev_parse(repo, "FETCH_HEAD")
        if sha:
            return sha, actions

    emit(
        {
            "ok": False,
            "error": f"无法解析 ref: {ref}",
            "hint": "检查分支名/SHA 拼写，或确认该提交已推送到远端。",
            "actions": actions,
        }
    )
    raise AssertionError("unreachable")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    parser.add_argument("--ref", default="HEAD", help="分支 / SHA / PR 号；默认 HEAD")
    parser.add_argument("--trunk", default="main", help="主干分支名")
    parser.add_argument("--remote", default="origin")
    args = parser.parse_args()

    repo = os.path.abspath(args.repo)
    head_sha, actions = resolve_head(repo, args.ref, args.remote)

    trunk_sha = None
    for candidate in (args.trunk, f"{args.remote}/{args.trunk}"):
        trunk_sha = rev_parse(repo, candidate)
        if trunk_sha:
            trunk_used = candidate
            break
    if not trunk_sha:
        emit(
            {
                "ok": False,
                "error": f"找不到主干分支: {args.trunk}",
                "hint": "用 --trunk 指定实际的主干分支名（master / develop / release 等）。",
                "actions": actions,
            }
        )

    merge_base = git(repo, "merge-base", trunk_sha, head_sha).strip()
    if not merge_base:
        emit(
            {
                "ok": False,
                "error": "merge-base 为空 —— 两个 commit 没有共同祖先",
                "head": head_sha,
                "trunk": trunk_sha,
            }
        )

    ahead = git(repo, "rev-list", "--count", f"{merge_base}..{head_sha}").strip()

    emit(
        {
            "ok": True,
            "repo": repo,
            "base_sha": merge_base,
            "head_sha": head_sha,
            "trunk_ref": trunk_used,
            "trunk_sha": trunk_sha,
            "commits_ahead": int(ahead or 0),
            "range": f"{merge_base}..{head_sha}",
            "actions": actions,
            "note": "base 取的是 merge-base，不是主干 tip —— 主干上别人的提交不会被算进这次改动。",
        }
    )


if __name__ == "__main__":
    main()
