"""从 Markdown 生成同名 HTML 评审页。需要 Pandoc 3，--check 只检查是否同步。"""

import argparse
from hashlib import sha256
from html import escape, unescape
from pathlib import Path
import re
import subprocess
import sys
from string import Template
from urllib.parse import quote


def digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


def plain(fragment):
    """从 Pandoc 的行内 HTML 提取文本，转义后可安全用于目录和属性。"""
    return escape(unescape(re.sub(r"<[^>]*>", "", fragment))).strip()


def document_type(source, title):
    """仅用于页眉。评审状态、结果与版本均以原稿为准。"""
    for pattern, label in [
        (r"测试总览", "测试总览"), (r"测试报告", "测试报告"),
        (r"测试用例", "测试用例"), (r"PRD|产品需求", "产品需求"),
        (r"设计|架构|软件分层", "技术设计"),
    ]:
        if re.search(pattern, title, re.I):
            return label
    return {"prd": "产品需求", "design": "技术设计"}.get(source.parent.name.lower(), "文档")


def navigation(body):
    """沿用真实锚点，测试用例可从目录直达。"""
    links = []
    for anchor, level, heading in re.findall(
        r'<section id="([^"]+)" class="level([23])">\s*<h\2>(.*?)</h\2>', body, re.S
    ):
        label = plain(heading)
        if level == "3" and not re.fullmatch(r"TC-[A-Za-z0-9_.-]+", label):
            continue
        css = ' class="case"' if level == "3" else ""
        label = re.sub(r"^([RADQ]-[A-Z0-9.]+)\s+(?:·\s*)?", r'<span>\1</span> ', label)
        links.append(f'<a{css} href="#{anchor}">{label}</a>')
    return "\n".join(links)


def format_table(match):
    """只对标准 GFM 表格加样式。窄屏步骤按原表头逐行展示。"""
    table = match[0]
    heads = [plain(t) for t in re.findall(r"<th(?: [^>]*)?>(.*?)</th>", table, re.S)]
    classes = ["scroll"]
    if heads and heads[0] in {"步骤", "行", "数据行", "序号", "步号"}:
        classes.append("steps")

        def label_row(row):
            # 保留对齐属性、链接及代码。表头和单元格一一对应才加标签。
            if len(re.findall(r"<td(?: |>)", row[0])) != len(heads):
                return row[0]
            labels = iter(heads)
            return re.sub(
                r"<td([^>]*)>(.*?)</td>",
                lambda m: f'<td data-label="{next(labels)}"{m[1]}><span>{m[2]}</span></td>',
                row[0], flags=re.S,
            )

        table = re.sub(r"<tr>.*?</tr>", label_row, table, flags=re.S)
    elif len(heads) == 2 and heads[0] in {"用例信息", "基线", "项", "项目", "字段", "属性", "执行信息", "本轮信息"}:
        classes.append("fields")
    elif len(heads) >= 5:
        classes.append("wide")
    table = re.sub(r"<th(?=[ >])", '<th scope="col"', table)
    return f'<div class="{" ".join(classes)}" tabindex="0">{table}</div>'


def render(source):
    # 正文由 Pandoc 转换，保留表格、相对链接与标题层次。原稿中的 HTML 按文字处理。
    text = source.read_text(encoding="utf-8-sig")
    result = subprocess.run(
        ["pandoc", "-f", "gfm-raw_html", "-t", "html5", "--section-divs", "--wrap=none",
         "--lua-filter", str(Path(__file__).with_name("review.lua"))],
        input=text, capture_output=True, encoding="utf-8", check=True,
    )
    if result.stderr.strip():
        print(result.stderr.strip(), file=sys.stderr)
    body = result.stdout
    title = re.search(r"<h1>(.*?)</h1>", body, re.S)
    if not title:
        raise ValueError("原稿需要一级标题，例如 # 设计评审")

    name = plain(title[1])
    toc = navigation(body)
    # 只标记标题下的一行版本信息，普通首段和正文中的结论保留原有强调。
    body = re.sub(
        r'(<h1>.*?</h1>\s*)<p>(?=(?:<strong>)?(?:(?:报告|设计|版本|需求|PRD)\s*)?[vV]\d)',
        r'\1<p class="meta">', body, count=1,
    )
    body = re.sub(r"<table>.*?</table>", format_table, body, flags=re.S)
    template = Path(__file__).with_name("review.html").read_text(encoding="utf-8")
    meta = re.search(r'<p class="meta">(.*?)</p>', body)
    kind = document_type(source, name + (" " + plain(meta[1]) if meta else ""))
    page = Template(template).substitute(
        title=name, kind=kind, body=body, toc=toc,
        navigation="with-toc" if toc else "no-toc",
        source=escape(quote(source.name)), fingerprint=digest(text),
    )
    # 文件末尾的校验值用于保护尚未回写的人工批注。
    return page + f"<!-- dev-workflow {digest(page)} -->\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Markdown 原稿")
    parser.add_argument("--check", action="store_true", help="只检查原稿和评审页是否一致")
    args = parser.parse_args()
    if args.source.suffix.lower() != ".md":
        parser.error("输入应为 .md 原稿")
    output = args.source.with_suffix(".html")
    if output.is_symlink():
        raise ValueError(f"请先核实目标链接 {output}")
    expected = render(args.source)
    current = output.read_text(encoding="utf-8") if output.exists() else ""
    if current == expected:
        print(f"已同步 {output}")
        return 0
    if args.check:
        print(f"评审页缺失或内容有差异 {output}")
        return 1
    if output.exists():
        page, marker, tail = current.rpartition("<!-- dev-workflow ")
        if not marker or tail != f"{digest(page)} -->\n":
            raise ValueError(f"已有页面包含外部改动，请先核对批注并保留原页面 {output}")
    output.write_bytes(expected.encode("utf-8"))
    print(f"已生成 {output}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except subprocess.CalledProcessError as error:
        print(error.stderr, file=sys.stderr)
        sys.exit(2)
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        sys.exit(2)
