"""把本地 Git 标签中的三个技能与个人安装目录比对，显式指定 --apply 才写入。"""

import argparse
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile


PLUGIN = Path(__file__).resolve().parent
SKILLS = ("idea-to-prd", "prd-to-design", "design-to-code")
FILES = ("SKILL.md", "agents/openai.yaml")


def git(*args):
    return subprocess.check_output(["git", *args], cwd=PLUGIN)


def released(tag, relative):
    # 读取标签固定的内容，避免把当前尚未评审的工作区修改装进去。
    data = git("cat-file", "blob", f"refs/tags/{tag}:plugins/dev-workflow/skills/{relative}")
    return data.replace(b"\r\n", b"\n")


def installed(path):
    try:
        return path.read_bytes().replace(b"\r\n", b"\n")
    except FileNotFoundError:
        return None


def check_path(root, relative):
    # 从上往下检查，避免经软链接或 Windows 目录联接写到其他位置。
    path = root
    for part in ("skills", *Path(relative).parts):
        path = path / part
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        attributes = getattr(info, "st_file_attributes", 0)
        if stat.S_ISLNK(info.st_mode) or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"路径包含链接或重解析点，请检查 {path}")
    return path


def replace_file(path, content):
    # 在同目录写好后再替换，单个文件不会因写入中断而残缺。
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with temp:
            temp.write(content.replace(b"\n", os.linesep.encode()))
        os.replace(temp.name, path)
    except OSError:
        Path(temp.name).unlink(missing_ok=True)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag", help="本地版本标签，例如 dev-workflow-v0.1.0")
    parser.add_argument("--only", choices=SKILLS, help="限定为一个技能")
    parser.add_argument("--apply", action="store_true", help="安装或回退到选定标签")
    args = parser.parse_args()

    tags = [
        t for t in git("tag", "--list", "dev-workflow-v*").decode().splitlines()
        if re.fullmatch(r"dev-workflow-v[0-9]+\.[0-9]+\.[0-9]+", t)
    ]
    if args.tag not in tags:
        parser.error(f"找不到发布标签 {args.tag}，可用标签为 {', '.join(tags)}")
    root = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser().absolute()
    print(f"{args.tag} -> {root / 'skills'}")

    # 先核对所有目标。只有能从旧标签找回的内容才允许覆盖，避免丢失个人修改。
    other_tags = [t for t in tags if t != args.tag]
    changes = []
    for skill in ([args.only] if args.only else SKILLS):
        for name in FILES:
            relative = f"{skill}/{name}"
            path = check_path(root, relative)
            current = installed(path)
            target = released(args.tag, relative)
            if current == target:
                continue
            if current is not None and not any(current == released(t, relative) for t in other_tags):
                raise ValueError(f"检测到未知本地修改，请先备份并核对 {path}")
            print("新增" if current is None else "更新", relative)
            changes.append((relative, current, target))

    if changes and not args.apply:
        print("仅预览，尚未写入。确认后可加 --apply。")
        return 1
    for relative, previous, target in changes:
        path = check_path(root, relative)
        if installed(path) != previous:
            raise ValueError(f"预览后文件发生变化，请重新核对 {path}")
        replace_file(path, target)
        if installed(path) != target:
            raise ValueError(f"写入校验未通过 {path}")
    print(f"与标签一致，本次写入 {len(changes)} 个文件。")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(error, file=sys.stderr)
        sys.exit(2)
