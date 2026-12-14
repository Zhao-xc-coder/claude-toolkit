# dev-workflow · 从需求到代码

每一阶段都可以单独使用。评审通过的范围交给下一阶段，未决定的问题保留编号。确认设计后，等用户要求实现再开始改代码。

| 技能 | 交接内容 |
|---|---|
| [idea-to-prd](skills/idea-to-prd/SKILL.md) | 产品行为、使用场景、需求 R、验收 A、未决问题 Q |
| [prd-to-design](skills/prd-to-design/SKILL.md) | 模块职责、设计 D、调用关系、异常与验收对应 |
| [design-to-code](skills/design-to-code/SKILL.md) | 一个可观察的行为、改动范围、取舍、验证结果 |

Claude Code 的插件入口形如 `/dev-workflow:idea-to-prd`。Codex 使用 `$idea-to-prd`、`$prd-to-design`、`$design-to-code`。

## 阅读与评审

Markdown 便于查编号、看 Git 差异和逐条更新。HTML 便于导航、读表格和打印。两者都可以供 AI 阅读。把关键结论放在正文和表格中，图示附上文字说明。只拿到 HTML 时，可以通过 `main` 定位正文。编号和确认状态比表现样式更重要。

使用插件目录下的可选工具和 Pandoc 3 处理带一级标题的 Markdown。输出与原稿同目录，保留相对链接。脚本只生成评审页，原稿有变更后重新运行。修改评审意见时先改原稿。

```sh
python review.py path/to/design.md
python review.py path/to/design.md --check
```

使用普通 Markdown 表格与文字，不要依赖内嵌 HTML 或浏览器脚本。图片用本地相对路径，传阅时连同引用的图片一起交付。只有三个独立技能时，也可以用项目自己的生成工具遵循相同规则。

## 在 Codex 中使用指定版本

在插件目录使用 Git 和 Python 3.9 或更高版本。先比较差异，再按需安装。回退时指定较早的标签，工作区和 Git 历史保持不变。

```sh
git tag --list "dev-workflow-v*"
python sync.py dev-workflow-v0.1.3
python sync.py dev-workflow-v0.1.3 --apply
```

如需只回退本次访谈规则，执行 `python sync.py dev-workflow-v0.1.2 --only idea-to-prd --apply`。重新运行预览可核对安装文件与目标标签是否一致。

默认检查三个技能。可加 `--only design-to-code` 单独处理一个。目标为 `$CODEX_HOME/skills`，未设置时用 `~/.codex/skills`。只处理这三个目录的 `SKILL.md` 和 `agents/openai.yaml`。修改前检查标签里是否保存了原文件，遇到未知内容先停下。每个文件单独写入和校验，中途失败可排查后重试。退出码 0 表示一致，1 表示预览发现差异，2 表示错误。

## 怎样迭代

1. 记录一个实际问题，用去掉项目细节的例子说明原行为、希望看到的行为和应保持的行为。项目专有要求留在项目里。
2. 只调整负责这一行为的技能。拿原例和一个反例分别检查，再确认相邻阶段能继续使用交接内容。
3. 只给有改动的技能更新 `metadata.version`。同步插件清单和市场清单中的组合版本，更新[变更记录](CHANGELOG.md)。修复和小改动递增末位。改变交接语义时说明旧文档的兼容办法。
4. 每次本地版本用 `dev-workflow-v主.次.修订` 标签固定三个技能的组合。保留旧标签。要了解单项演进，可从本目录执行 `git log -- skills/design-to-code`。本地标签和向远端发布分开处理。
