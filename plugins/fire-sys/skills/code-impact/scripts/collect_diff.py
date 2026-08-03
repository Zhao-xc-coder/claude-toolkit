"""收集 range 内的改动事实：文件级/行级 diff、重命名、commit message、issue 号。

diff 选项固化在这里，不要每次临时决定 —— 同一个 range 重跑必须得到同样的结果，
否则评审人质疑某条结论时无法复现。

用法:
    python collect_diff.py --repo <路径> --base <sha> --head <sha> [--issue-pattern <regex>]
"""
from __future__ import annotations

import argparse
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import emit, git  # noqa: E402

# 覆盖常见形态：GitHub #123、Jira ABC-123、禅道/TAPD 的 "缺陷 12345" 与 "#12345"
DEFAULT_ISSUE_PATTERN = r"(?:#(\d+)|\b([A-Z][A-Z0-9]+-\d+)\b|(?:缺陷|需求|任务|bug|BUG)\s*#?\s*(\d+))"

RENAME_RE = re.compile(r"^R(\d+)$")


def parse_name_status(raw: str) -> list:
    """git diff --name-status -M 的输出。重命名行是 R100\told\tnew。"""
    entries = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        status = parts[0].strip()
        rename = RENAME_RE.match(status)
        if rename and len(parts) >= 3:
            entries.append(
                {
                    "status": "renamed",
                    "similarity": int(rename.group(1)),
                    "path": parts[2],
                    "old_path": parts[1],
                }
            )
        elif len(parts) >= 2:
            entries.append({"status": status, "path": parts[1]})
    return entries


def parse_numstat(raw: str) -> dict:
    stats = {}
    for line in raw.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        added, removed, path = parts[0], parts[1], parts[2]
        stats[path] = {
            "added": None if added == "-" else int(added),
            "removed": None if removed == "-" else int(removed),
            "binary": added == "-",
        }
    return stats


def parse_hunks(raw: str) -> dict:
    """从 unified=0 的 diff 里抽出每个文件被改动的行区间。"""
    hunk_re = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
    result: dict = {}
    current = None
    for line in raw.splitlines():
        if line.startswith("+++ b/"):
            current = line[len("+++ b/"):].strip()
            result.setdefault(current, [])
        elif line.startswith("+++ ") and line.endswith("/dev/null"):
            current = None
        elif current and line.startswith("@@"):
            match = hunk_re.match(line)
            if match:
                start = int(match.group(1))
                count = int(match.group(2) or 1)
                if count > 0:
                    result[current].append([start, start + count - 1])
    return result


def collect_commits(repo: str, base: str, head: str, pattern: str) -> tuple[list, dict]:
    sep = "\x1e"
    fmt = f"%H{sep}%an{sep}%aI{sep}%s{sep}%b"
    raw = git(repo, "log", "--no-merges", f"--format={fmt}%x00", f"{base}..{head}")
    issue_re = re.compile(pattern)

    commits = []
    issue_to_files: dict = {}
    for record in raw.split("\x00"):
        record = record.strip("\n")
        if not record.strip():
            continue
        fields = record.split(sep)
        if len(fields) < 4:
            continue
        sha, author, date, subject = fields[0], fields[1], fields[2], fields[3]
        body = fields[4] if len(fields) > 4 else ""
        text = f"{subject}\n{body}"
        refs = sorted(
            {next(g for g in m.groups() if g) for m in issue_re.finditer(text)}
        )
        files = [
            line.strip()
            for line in git(repo, "show", "--name-only", "--format=", sha).splitlines()
            if line.strip()
        ]
        commits.append(
            {
                "sha": sha,
                "short": sha[:8],
                "author": author,
                "date": date,
                "subject": subject,
                "body": body.strip(),
                "issue_refs": refs,
                "files": files,
            }
        )
        for ref in refs:
            issue_to_files.setdefault(ref, set()).update(files)

    return commits, {k: sorted(v) for k, v in issue_to_files.items()}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--issue-pattern", default=DEFAULT_ISSUE_PATTERN)
    args = parser.parse_args()

    repo = os.path.abspath(args.repo)
    rng = f"{args.base}..{args.head}"

    # -M 开重命名检测；固定选项保证可复现
    name_status = parse_name_status(
        git(repo, "diff", "--name-status", "-M", "--no-color", rng)
    )
    numstat = parse_numstat(git(repo, "diff", "--numstat", "-M", "--no-color", rng))
    hunks = parse_hunks(
        git(repo, "diff", "--unified=0", "-M", "--no-color", rng)
    )
    commits, issue_to_files = collect_commits(
        repo, args.base, args.head, args.issue_pattern
    )

    files = []
    for entry in name_status:
        path = entry["path"]
        files.append(
            {
                **entry,
                **numstat.get(path, {}),
                "changed_line_ranges": hunks.get(path, []),
            }
        )

    all_refs = sorted(issue_to_files.keys())
    emit(
        {
            "ok": True,
            "repo": repo,
            "range": rng,
            "files": files,
            "file_count": len(files),
            "commits": commits,
            "commit_count": len(commits),
            "issue_refs": all_refs,
            "issue_to_files": issue_to_files,
            "commits_without_issue_ref": [
                c["short"] for c in commits if not c["issue_refs"]
            ],
            "next_step": (
                "issue_refs 里的每个单子都要向用户取正文（外部系统读不到）。"
                "commits_without_issue_ref 非空意味着有改动没有可追溯的凭证 —— "
                "这些落到哪个簇，哪个簇就是溢出候选。"
            ),
        }
    )


if __name__ == "__main__":
    main()
