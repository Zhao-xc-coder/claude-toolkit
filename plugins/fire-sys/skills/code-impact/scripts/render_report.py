"""把结构化报告数据渲染成 Markdown + HTML。

排版是确定性的，所以固化在这里 —— 模型只负责判断内容，不负责记排版细节。
MD 与 HTML 从同一份数据渲染，内容必然一致，不会出现「HTML 版少了一节」。

必填 section 缺失时直接报错，不静默降级 —— 一份缺了「缝覆盖度」的报告，
读的人无从判断它的可信边界。

用法:
    python render_report.py --data report.json --out-dir <仓库根>/impact-reports
    python render_report.py --data - --out-dir ...      # 从 stdin 读
    python render_report.py --print-schema              # 打印 schema 说明
"""
from __future__ import annotations

import argparse
import datetime
import html
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import emit  # noqa: E402

# 各 skill 的必填 section，顺序即渲染顺序
REQUIRED = {
    "code-impact": ["brief", "whitebox", "blackbox", "clusters",
                    "graph_delta", "coverage", "seam_backlog"],
    "change-impact": ["brief", "delta_table", "verdicts", "questions", "timeline"],
}
SUBDIR = {"code-impact": "code", "change-impact": "change"}

LEVEL_LABEL = {"must": "必测", "should": "建议测", "skip": "未覆盖",
               "block": "硬阻断", "warn": "提示", "ok": "通过"}
LEVEL_MARK = {"must": "🔴", "should": "🟡", "skip": "⚪",
              "block": "🔴", "warn": "🟡", "ok": "🟢"}


def slugify(text: str) -> str:
    """分支名等转成安全的文件名。feat/rnd-workflow → feat-rnd-workflow"""
    text = re.sub(r"[\\/:*?\"<>|\s]+", "-", str(text).strip())
    text = re.sub(r"-{2,}", "-", text).strip("-.")
    return text[:120] or "report"


# ------------------------------------------------------------------ Markdown

def md_escape_cell(value) -> str:
    return str(value if value is not None else "").replace("|", "\\|").replace("\n", "<br>")


def md_section(sec: dict) -> list:
    kind = sec.get("kind", "prose")
    out = [f"\n## {sec.get('title', sec.get('id', ''))}\n"]
    if sec.get("intro"):
        out.append(f"\n{sec['intro']}\n")

    if kind == "table":
        cols = sec.get("columns", [])
        rows = sec.get("rows", [])
        if not rows:
            out.append("\n_（无）_\n")
        else:
            out.append("\n| " + " | ".join(cols) + " |\n")
            out.append("| " + " | ".join("---" for _ in cols) + " |\n")
            for row in rows:
                out.append("| " + " | ".join(md_escape_cell(c) for c in row) + " |\n")

    elif kind == "checklist":
        groups = sec.get("groups", [])
        if not any(g.get("items") for g in groups):
            out.append("\n_（无）_\n")
        for group in groups:
            items = group.get("items", [])
            level = group.get("level", "")
            label = group.get("label") or LEVEL_LABEL.get(level, level)
            mark = LEVEL_MARK.get(level, "")
            out.append(f"\n### {mark} {label}（{len(items)}）\n\n")
            if group.get("note"):
                out.append(f"> {group['note']}\n\n")
            # skip 类是记录不是待办 —— 不给勾选框，避免测试工程师以为要去做
            box = "" if group.get("checkbox") is False or level == "skip" else "[ ] "
            for item in items:
                out.append(f"- {box}**{item.get('text', '')}**\n")
                for key, val in (item.get("meta") or {}).items():
                    out.append(f"  - {key}：{val}\n")

    elif kind == "keyvalue":
        for key, val in sec.get("pairs", []):
            out.append(f"\n- **{key}**：{val}")
        out.append("\n")

    elif kind == "callout":
        for line in str(sec.get("text", "")).splitlines():
            out.append(f"> {line}\n")

    else:  # prose
        out.append(f"\n{sec.get('text', '')}\n")
    return out


def render_md(data: dict) -> str:
    meta = data.get("meta", {})
    brief = data.get("brief", {})
    out = [f"# {data.get('title') or meta.get('skill', '影响评估报告')}\n"]

    if data.get("degraded"):
        out.append("\n> ⚠️ **本次为降级运行**\n>\n")
        for item in data["degraded"]:
            out.append(f"> - 缺：{item.get('item')} → 后果：{item.get('consequence')}\n")
        out.append(">\n> 下面的结论建立在不完整的输入上，按此理解可信边界。\n")

    out.append("\n| | |\n| --- | --- |\n")
    for key, val in [
        ("skill", f"`{meta.get('skill', '')}` {meta.get('skill_version', '')}"),
        ("生成时间", meta.get("generated_at", "")),
        ("输入", meta.get("input_label", "")),
        ("范围", f"`{meta.get('input_detail', '')}`" if meta.get("input_detail") else ""),
        ("平台", meta.get("platform", "")),
        ("生成次数", f"第 {meta.get('run_count', 1)} 次"
                     + (f"（上次 {meta['previous_run']}）" if meta.get("previous_run") else "")),
    ]:
        if val:
            out.append(f"| **{key}** | {val} |\n")

    level = brief.get("level", "ok")
    out.append(f"\n## {LEVEL_MARK.get(level, '')} 结论：{brief.get('verdict', '')}\n")
    out.append(f"\n{brief.get('text', '')}\n")

    stats = tally(data)
    out.append("\n| " + " | ".join(label for label, _n, _l in stats) + " |\n")
    out.append("| " + " | ".join(":-:" for _ in stats) + " |\n")
    out.append("| " + " | ".join(f"**{n}**" for _l, n, _lv in stats) + " |\n")

    for sec in data.get("sections", []):
        if sec.get("id") == "brief":
            continue
        out.extend(md_section(sec))

    out.append("\n## 未覆盖的部分\n")
    out.append("\n下面每一项都是本次**没有做**的事。清单看起来干净但砍掉一整块，"
               "比没有清单更危险 —— 所以它们必须显名。\n")
    gaps = data.get("gaps", [])
    if not any(g.get("items") for g in gaps):
        out.append("\n_本次无未覆盖项。_\n")
    for gap in gaps:
        items = gap.get("items", [])
        if not items:
            continue
        out.append(f"\n### {gap.get('kind', '')}（{len(items)}）\n\n")
        if gap.get("why"):
            out.append(f"> {gap['why']}\n\n")
        for item in items:
            out.append(f"- {item}\n")
    return "".join(out)


# ---------------------------------------------------------------------- HTML

CSS = """
:root{--bg:#fff;--fg:#1a1d21;--mut:#5b6472;--line:#e2e6ea;--card:#f7f8fa;
--acc:#0b62d6;--red:#c8342b;--amber:#a86a00;--green:#1a7f4b;--code:#f2f4f7}
@media(prefers-color-scheme:dark){:root{--bg:#14171a;--fg:#e6e9ed;--mut:#9aa4b2;
--line:#2a3038;--card:#1b1f24;--acc:#6ea8ff;--red:#ff7b70;--amber:#e0a53a;
--green:#5cd08e;--code:#1f242a}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.65 -apple-system,
BlinkMacSystemFont,"Segoe UI","Noto Sans SC","Microsoft YaHei",sans-serif}
.wrap{max-width:940px;margin:0 auto;padding:2.5rem 1.25rem 5rem}
h1{font-size:1.85rem;margin:0 0 .4rem;letter-spacing:-.01em}
h2{font-size:1.3rem;margin:2.6rem 0 .8rem;padding-bottom:.4rem;
border-bottom:1px solid var(--line)}
h3{font-size:1.05rem;margin:1.6rem 0 .6rem}
a{color:var(--acc)}
table{border-collapse:collapse;width:100%;margin:.9rem 0;font-size:.93rem;
display:block;overflow-x:auto}
th,td{border:1px solid var(--line);padding:.5rem .7rem;text-align:left;
vertical-align:top}
th{background:var(--card);font-weight:600;white-space:nowrap}
code{background:var(--code);padding:.12em .38em;border-radius:4px;
font-size:.88em;font-family:ui-monospace,SFMono-Regular,Consolas,monospace}
blockquote{margin:.9rem 0;padding:.7rem 1rem;border-left:3px solid var(--acc);
background:var(--card);border-radius:0 6px 6px 0;color:var(--mut)}
.meta{display:grid;grid-template-columns:auto 1fr;gap:.35rem 1.1rem;
font-size:.9rem;color:var(--mut);margin:1.2rem 0 2rem;padding:1rem 1.2rem;
background:var(--card);border:1px solid var(--line);border-radius:8px}
.meta b{color:var(--fg);font-weight:600;white-space:nowrap}
.verdict{padding:1.1rem 1.3rem;border-radius:8px;margin:1.6rem 0;
border:1px solid var(--line);background:var(--card);border-left-width:5px}
.verdict.block{border-left-color:var(--red)}
.verdict.warn{border-left-color:var(--amber)}
.verdict.ok{border-left-color:var(--green)}
.verdict h2{border:0;margin:0 0 .5rem;font-size:1.2rem}
.degraded{border-left-color:var(--amber);background:var(--card)}
ul.chk{list-style:none;padding:0}
ul.chk>li{margin:.55rem 0;padding:.55rem .8rem;border:1px solid var(--line);
border-radius:6px;background:var(--card)}
ul.chk>li>.t{font-weight:600}
ul.chk>li input{margin-right:.5rem}
ul.chk dl{margin:.4rem 0 0;font-size:.88rem;color:var(--mut);
display:grid;grid-template-columns:auto 1fr;gap:.15rem .7rem}
ul.chk dt{font-weight:600}
ul.chk dd{margin:0}
.tag{display:inline-block;font-size:.78rem;padding:.1rem .5rem;border-radius:99px;
border:1px solid currentColor;margin-left:.4rem;vertical-align:.08em}
.must{color:var(--red)}.should{color:var(--amber)}.skip{color:var(--mut)}
.stats{display:flex;flex-wrap:wrap;gap:.6rem;margin:1.4rem 0}
.stat{flex:1 1 6rem;padding:.7rem .9rem;border:1px solid var(--line);
border-left-width:4px;border-radius:8px;background:var(--card)}
.stat b{display:block;font-size:1.5rem;line-height:1.15;font-weight:700}
.stat span{font-size:.82rem;color:var(--mut)}
.stat.must{border-left-color:var(--red)}.stat.must b{color:var(--red)}
.stat.should{border-left-color:var(--amber)}.stat.should b{color:var(--amber)}
.stat.skip{border-left-color:var(--line)}.stat.skip b{color:var(--mut)}
details.toc{margin:1.2rem 0;font-size:.92rem}
details.toc ol{margin:.5rem 0 0;padding-left:1.3rem}
details.toc li{margin:.2rem 0}
details{border:1px solid var(--line);border-radius:8px;padding:.7rem 1rem;
margin:1rem 0;background:var(--card)}
details>summary{cursor:pointer;font-weight:600}
details[open]>summary{margin-bottom:.6rem}
.empty{color:var(--mut);font-style:italic}
footer{margin-top:4rem;padding-top:1.2rem;border-top:1px solid var(--line);
font-size:.85rem;color:var(--mut)}
@media print{
 :root{--bg:#fff;--fg:#000;--mut:#444;--line:#bbb;--card:#fff;--code:#f0f0f0}
 body{font-size:11pt}
 .wrap{max-width:none;padding:0}
 details.toc{display:none}
 .stats{gap:.4rem}
 .stat{flex:1 1 auto;padding:.4rem .6rem}
 .stat b{font-size:1.1rem}
 details{border:0;padding:0;background:none}
 details>summary{list-style:none}
 details:not([open])>*:not(summary){display:revert}
 table{display:table;page-break-inside:auto}
 tr,ul.chk>li{page-break-inside:avoid}
 thead{display:table-header-group}
 h2{page-break-after:avoid}
 a[href^="http"]::after{content:" (" attr(href) ")";font-size:.85em;color:#555}
}
"""


def esc(text) -> str:
    return html.escape(str(text if text is not None else ""))


def html_inline(text) -> str:
    """极简内联格式：**粗体** 与 `代码`。报告正文不需要完整 Markdown。"""
    out = esc(text)
    out = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", out)
    out = re.sub(r"`([^`]+)`", r"<code>\1</code>", out)
    return out.replace("\n", "<br>")


def html_section(sec: dict) -> str:
    kind = sec.get("kind", "prose")
    sid = esc(sec.get("id", ""))
    parts = [f'<h2 id="{sid}">{esc(sec.get("title", sid))}</h2>']
    if sec.get("intro"):
        parts.append(f"<p>{html_inline(sec['intro'])}</p>")

    if kind == "table":
        rows = sec.get("rows", [])
        if not rows:
            parts.append('<p class="empty">（无）</p>')
        else:
            head = "".join(f"<th>{esc(c)}</th>" for c in sec.get("columns", []))
            body = "".join(
                "<tr>" + "".join(f"<td>{html_inline(c)}</td>" for c in row) + "</tr>"
                for row in rows
            )
            parts.append(f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>")

    elif kind == "checklist":
        groups = sec.get("groups", [])
        if not any(g.get("items") for g in groups):
            parts.append('<p class="empty">（无）</p>')
        for group in groups:
            items = group.get("items", [])
            level = group.get("level", "")
            label = esc(group.get("label") or LEVEL_LABEL.get(level, level))
            parts.append(f'<h3>{label}<span class="tag {esc(level)}">{len(items)}</span></h3>')
            if group.get("note"):
                parts.append(f"<blockquote>{html_inline(group['note'])}</blockquote>")
            box = group.get("checkbox") is not False and level != "skip"
            lis = []
            for item in items:
                meta = item.get("meta") or {}
                dl = "".join(f"<dt>{esc(k)}</dt><dd>{html_inline(v)}</dd>"
                             for k, v in meta.items())
                text = f'<span class="t">{html_inline(item.get("text", ""))}</span>'
                head = (f'<label><input type="checkbox">{text}</label>' if box else text)
                lis.append(f"<li>{head}" + (f"<dl>{dl}</dl>" if dl else "") + "</li>")
            parts.append(f'<ul class="chk">{"".join(lis)}</ul>')

    elif kind == "keyvalue":
        pairs = "".join(f"<b>{esc(k)}</b><span>{html_inline(v)}</span>"
                        for k, v in sec.get("pairs", []))
        parts.append(f'<div class="meta">{pairs}</div>')

    elif kind == "callout":
        parts.append(f"<blockquote>{html_inline(sec.get('text', ''))}</blockquote>")

    else:
        parts.append(f"<p>{html_inline(sec.get('text', ''))}</p>")

    # 明细类默认折叠 —— 评审人不该先趟过原始数据。打印时 CSS 会强制展开。
    # 锚点必须留在 <details> 上，否则目录跳不过来（折叠节曾因此断链）。
    if sec.get("collapsed"):
        inner = "".join(parts[1:])  # 去掉 h2，标题由 summary 承担
        return (f'<details id="{sid}"><summary>{esc(sec.get("title", sid))}</summary>'
                f"{inner}</details>")
    return "".join(parts)


def tally(data: dict) -> list:
    """从 sections / gaps 里数出工作量指标。读者在顶部想知道的是「这次有多少活、
    有多糟」，不是「能跳到哪一节」—— 所以指标条排在目录前面。"""
    counts = {"must": 0, "should": 0, "skip": 0}
    for sec in data.get("sections", []):
        if sec.get("kind") != "checklist":
            continue
        for group in sec.get("groups", []):
            level = group.get("level", "")
            if level in counts:
                counts[level] += len(group.get("items", []))
    gap_total = sum(len(g.get("items", [])) for g in data.get("gaps", []))

    stats = [("必测", counts["must"], "must"), ("建议测", counts["should"], "should")]
    if counts["skip"]:
        stats.append(("记录项", counts["skip"], "skip"))
    stats.append(("未覆盖", gap_total, "skip" if gap_total == 0 else "should"))
    if (data.get("brief") or {}).get("level") == "block":
        stats.insert(0, ("硬阻断", 1, "must"))
    return stats


def render_html(data: dict) -> str:
    meta = data.get("meta", {})
    brief = data.get("brief", {})
    title = data.get("title") or meta.get("skill", "影响评估报告")
    sections = [s for s in data.get("sections", []) if s.get("id") != "brief"]

    head = [f"<h1>{esc(title)}</h1>"]

    if data.get("degraded"):
        lis = "".join(f"<li>缺：{html_inline(d.get('item'))} → 后果："
                      f"{html_inline(d.get('consequence'))}</li>"
                      for d in data["degraded"])
        head.append(f'<div class="verdict degraded"><h2>⚠️ 本次为降级运行</h2>'
                    f"<ul>{lis}</ul><p>下面的结论建立在不完整的输入上，"
                    f"按此理解可信边界。</p></div>")

    rows = [(k, v) for k, v in [
        ("skill", f"<code>{esc(meta.get('skill', ''))}</code> {esc(meta.get('skill_version', ''))}"),
        ("生成时间", esc(meta.get("generated_at", ""))),
        ("输入", esc(meta.get("input_label", ""))),
        ("范围", f"<code>{esc(meta.get('input_detail'))}</code>" if meta.get("input_detail") else ""),
        ("平台", esc(meta.get("platform", ""))),
        ("生成次数", f"第 {meta.get('run_count', 1)} 次" +
         (f"（上次 {esc(meta['previous_run'])}）" if meta.get("previous_run") else "")),
    ] if v]
    head.append('<div class="meta">' +
                "".join(f"<b>{esc(k)}</b><span>{v}</span>" for k, v in rows) + "</div>")

    level = esc(brief.get("level", "ok"))
    head.append(f'<div class="verdict {level}"><h2>结论：{esc(brief.get("verdict", ""))}</h2>'
                f"<p>{html_inline(brief.get('text', ''))}</p></div>")

    head.append('<div class="stats">' + "".join(
        f'<div class="stat {lvl}"><b>{n}</b><span>{esc(label)}</span></div>'
        for label, n, lvl in tally(data)) + "</div>")

    toc = "".join(f'<li><a href="#{esc(s.get("id"))}">{esc(s.get("title"))}</a></li>'
                  for s in sections)
    head.append(f'<details class="toc"><summary>目录</summary><ol>{toc}'
                f'<li><a href="#gaps">未覆盖的部分</a></li></ol></details>')

    body = "".join(html_section(s) for s in sections)

    gap_parts = ['<h2 id="gaps">未覆盖的部分</h2>',
                 "<p>下面每一项都是本次<strong>没有做</strong>的事。清单看起来干净但砍掉"
                 "一整块，比没有清单更危险 —— 所以它们必须显名。</p>"]
    gaps = data.get("gaps", [])
    if not any(g.get("items") for g in gaps):
        gap_parts.append('<p class="empty">本次无未覆盖项。</p>')
    for gap in gaps:
        items = gap.get("items", [])
        if not items:
            continue
        gap_parts.append(f'<h3>{esc(gap.get("kind", ""))}'
                         f'<span class="tag skip">{len(items)}</span></h3>')
        if gap.get("why"):
            gap_parts.append(f"<blockquote>{html_inline(gap['why'])}</blockquote>")
        gap_parts.append("<ul>" + "".join(f"<li>{html_inline(i)}</li>" for i in items) + "</ul>")

    return (
        "<!doctype html>\n"
        f'<html lang="zh-CN"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{esc(title)}</title><style>{CSS}</style></head><body>"
        f'<div class="wrap">{"".join(head)}{body}{"".join(gap_parts)}'
        f"<footer>由 <code>fire-sys / {esc(meta.get('skill', ''))}</code> 生成。"
        f"本报告是自动分析的产物，结论需要人复核。</footer></div></body></html>"
    )


# ---------------------------------------------------------------------- main

def validate(data: dict) -> list:
    skill = (data.get("meta") or {}).get("skill", "")
    problems = []
    if skill not in REQUIRED:
        problems.append(f"meta.skill 必须是 {sorted(REQUIRED)} 之一，收到 {skill!r}")
        return problems
    if not (data.get("brief") or {}).get("verdict"):
        problems.append("brief.verdict 缺失 —— 报告必须给出明确结论")
    present = {s.get("id") for s in data.get("sections", [])}
    for required in REQUIRED[skill]:
        if required != "brief" and required not in present:
            problems.append(f"缺少必填 section: {required}")
    if "gaps" not in data:
        problems.append("gaps 缺失 —— 六类「没做」必须显名，无未覆盖项时给空数组")
    return problems


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", help="JSON 文件路径，或 - 表示 stdin")
    parser.add_argument("--out-dir", help="impact-reports 目录")
    parser.add_argument("--name", default="", help="文件名（不含扩展名），默认取 meta.input_label")
    parser.add_argument("--no-html", action="store_true")
    parser.add_argument("--print-schema", action="store_true")
    args = parser.parse_args()

    if args.print_schema:
        emit({"ok": True, "required_sections": REQUIRED, "subdir": SUBDIR,
              "section_kinds": ["prose", "table", "checklist", "keyvalue", "callout"],
              "note": "table 用 columns/rows；checklist 用 groups[{label,level,note,items[{text,meta}]}]；"
                      "keyvalue 用 pairs[[k,v]]；prose/callout 用 text。"
                      "section 加 collapsed:true 则 HTML 里默认折叠（打印时自动展开）。"})

    if not args.data or not args.out_dir:
        emit({"ok": False, "error": "需要 --data 与 --out-dir（或用 --print-schema）"})

    raw = sys.stdin.read() if args.data == "-" else open(args.data, encoding="utf-8").read()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        emit({"ok": False, "error": f"报告数据不是合法 JSON：{exc}"})

    problems = validate(data)
    if problems:
        emit({"ok": False, "error": "报告数据不合规，未生成任何文件", "problems": problems,
              "hint": "跑 --print-schema 看必填项。缺 section 不要静默跳过，"
                      "内容为空时给空的 rows/groups/items，让读的人看到「本项为空」。"})

    meta = data.setdefault("meta", {})
    meta.setdefault("generated_at", datetime.datetime.now().strftime("%Y-%m-%d %H:%M"))
    skill = meta["skill"]
    out_dir = os.path.join(os.path.abspath(args.out_dir), SUBDIR[skill])
    os.makedirs(out_dir, exist_ok=True)
    stem = slugify(args.name or meta.get("input_label") or skill)

    written = []
    md_path = os.path.join(out_dir, stem + ".md")
    existed = os.path.isfile(md_path)
    with open(md_path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(render_md(data))
    written.append(md_path)

    if not args.no_html:
        html_path = os.path.join(out_dir, stem + ".html")
        with open(html_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(render_html(data))
        written.append(html_path)

    emit({
        "ok": True,
        "written": written,
        "overwrote_existing": existed,
        "next_step": (
            "把 .md 提交进 git 随 PR 走；.html 应在 .gitignore 里（体积大、diff 无意义），"
            "本地打开或转发给不看 GitHub 的人。分支合并后删掉对应的 .md。"
        ),
    })


if __name__ == "__main__":
    main()
