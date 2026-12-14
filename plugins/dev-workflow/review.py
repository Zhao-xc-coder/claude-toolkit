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


def render(source):
    # 正文由 Pandoc 转换，保留表格、相对链接与标题层次。原稿中的 HTML 按文字处理。
    text = source.read_text(encoding="utf-8-sig")
    result = subprocess.run(
        ["pandoc", "-f", "gfm-raw_html", "-t", "html5", "--section-divs", "--wrap=none"],
        input=text, capture_output=True, encoding="utf-8", check=True,
    )
    if result.stderr.strip():
        print(result.stderr.strip(), file=sys.stderr)
    body = result.stdout
    title = re.search(r"<h1>(.*?)</h1>", body)
    if not title:
        raise ValueError("原稿需要一级标题，例如 # 设计评审")

    # 目录复用 Pandoc 已生成的锚点。去掉内联样式，避免目录中嵌套链接。
    def plain(fragment):
        return escape(unescape(re.sub(r"<[^>]*>", "", fragment)))

    headings = re.findall(r'<section id="([^"]+)" class="level2">\s*<h2>(.*?)</h2>', body)
    links = [f'<a href="#{anchor}">{plain(label)}</a>' for anchor, label in headings]
    body = body.replace("<table>", '<div class="scroll" tabindex="0"><table>')
    body = body.replace("</table>", "</table></div>")

    # 只突出单元格开头的条目编号，保持正文可复制、可搜索。
    body = re.sub(r"<td>([RADQ]-[0-9]+)(?=\s)", r'<td><b class="key">\1</b>', body)
    template = Path(__file__).with_name("review.html").read_text(encoding="utf-8")
    page = Template(template).substitute(
        title=plain(title[1]), toc="\n".join(links), body=body,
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
