# 报告数据格式

你产出 **JSON**，[render_report.py](scripts/render_report.py) 渲染成 Markdown + HTML。

不要自己排版。排版是确定性的，交给脚本；你负责判断内容。这样每次跑出来的报告结构一致，可以横向对比，MD 与 HTML 也不会内容不同步。

```bash
python ${CLAUDE_SKILL_DIR}/scripts/render_report.py \
    --data report.json --out-dir <仓库根>/impact-reports
python ${CLAUDE_SKILL_DIR}/scripts/render_report.py --print-schema   # 查必填项
```

## 顶层结构

```json
{
  "title": "代码改动影响评估 — feat/alarm-timing",
  "meta": {
    "skill": "code-impact",
    "skill_version": "0.2.0",
    "input_label": "feat/alarm-timing",
    "input_detail": "87cb5c7..8899164",
    "platform": "stm32（high）",
    "run_count": 2,
    "previous_run": "2026-08-04 18:30"
  },
  "degraded": [{"item": "缺 SEAMS.md", "consequence": "传播退到目录边界，未收敛路径偏多"}],
  "brief": {"verdict": "可以合并，但需先补一项黑盒凭证", "level": "warn", "text": "..."},
  "sections": [ ... ],
  "gaps": [ ... ]
}
```

`meta.skill` 决定必填 section 与输出子目录。`brief.level` 取 `ok` / `warn` / `block`，决定顶部结论块的配色。

`degraded` 无降级时给空数组。`meta.input_label` 会被转成文件名（`/` 转 `-`）。

## section 的五种 kind

| kind | 字段 | 用于 |
| :--- | :--- | :--- |
| `table` | `columns[]`、`rows[][]` | 对照表、判定表、边的增删 |
| `checklist` | `groups[]` | 验证项、待确认问题 |
| `keyvalue` | `pairs[[k,v]]` | 覆盖度、计数类 |
| `prose` | `text` | 叙述段落 |
| `callout` | `text` | 需要突出的提醒 |

加 `"collapsed": true` 则 HTML 里默认折叠 —— 明细类章节都该加，评审人不必先趟过原始数据。**打印时 CSS 会自动展开**，台架上拿到的是完整清单。

`checklist` 的 group：

```json
{"level": "must", "label": "必测", "note": "可选说明",
 "items": [{"text": "验证项标题", "meta": {"缝": "...", "观察方式": "...", "判据": "..."}}]}
```

`level` 取 `must` / `should` / `skip`。**`skip` 类不会渲染勾选框** —— 它们是记录不是待办，给勾选框会让人以为要去做。

`meta` 是有序键值对，渲染成缩进的属性列表。验证项的 `meta` 至少要有"怎么做"和"怎么观察"，否则拿到清单的人还得再问一轮。

## gaps —— 框架必填

```json
"gaps": [
  {"kind": "枢纽剪枝截断的传播", "why": "可选：为什么无法收敛", "items": ["..."]},
  {"kind": "未收敛到已登记缝的路径", "items": []}
]
```

六类"没做"都要出现，**无内容时给空数组，不要省略整个条目**。空数组渲染出来是"本项为空"，省略则读的人不知道你查过没有。

`render_report.py` 校验 `gaps` 存在，但不校验六类齐全 —— 那是你的责任。

## 校验

必填项缺失时脚本**报错并且不生成任何文件**，不会留下半成品。内容为空时给空的 `rows` / `groups` / `items`，让读的人看到"本项为空"，而不是让整节消失。

## 输出

```
<仓库根>/impact-reports/
├── code/<分支名>.md     ← 进 git，随 PR 走，评审人直接读
├── code/<分支名>.html   ← 不进 git，本地看 / 转发
└── change/<日期>-<标识>.{md,html}
```

同一分支重跑**覆盖**，一个分支一份。分支合并后删掉对应的 `.md`，跟分支同生命周期。

`.html` 必须在 `.gitignore` 里 —— 体积大、diff 无意义，进 git 只会让 PR 变脏。
