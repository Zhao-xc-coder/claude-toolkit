# dev-workflow · 从需求到代码

每一阶段都可以单独使用。评审通过的范围交给下一阶段，未决定的问题保留编号。确认设计后，等用户要求实现再开始改代码。

| 技能 | 交接内容 |
|---|---|
| [idea-to-prd](skills/idea-to-prd/SKILL.md) | 产品行为、使用场景、需求 R、验收 A、未决问题 Q |
| [prd-to-design](skills/prd-to-design/SKILL.md) | 模块职责、设计 D、调用关系、异常与验收对应 |
| [design-to-code](skills/design-to-code/SKILL.md) | 一个可观察的行为、改动范围、取舍、验证结果 |

Claude Code 的插件入口形如 `/dev-workflow:idea-to-prd`。Codex 使用 `$idea-to-prd`、`$prd-to-design`、`$design-to-code`。

## 在 Codex 中使用指定版本

在插件目录使用 Git 和 Python 3.9 或更高版本。先比较差异，再按需安装。回退时指定较早的标签，工作区和 Git 历史保持不变。

```sh
git tag --list "dev-workflow-v*"
python sync.py dev-workflow-v0.1.0
python sync.py dev-workflow-v0.1.0 --apply
```

默认检查三个技能。可加 `--only design-to-code` 单独处理一个。目标为 `$CODEX_HOME/skills`，未设置时用 `~/.codex/skills`。只处理这三个目录的 `SKILL.md` 和 `agents/openai.yaml`。修改前检查标签里是否保存了原文件，遇到未知内容先停下。每个文件单独写入和校验，中途失败可排查后重试。退出码 0 表示一致，1 表示预览发现差异，2 表示错误。

## 怎样迭代

1. 记录一个实际问题，用去掉项目细节的例子说明原行为、希望看到的行为和应保持的行为。项目专有要求留在项目里。
2. 只调整负责这一行为的技能。拿原例和一个反例分别检查，再确认相邻阶段能继续使用交接内容。
3. 同步插件清单和市场清单中的版本，更新[变更记录](CHANGELOG.md)。修复和小改动递增末位。改变交接语义时说明旧文档的兼容办法。
4. 每次本地版本用 `dev-workflow-v主.次.修订` 标签固定三个技能的组合。保留旧标签。要了解单项演进，可从本目录执行 `git log -- skills/design-to-code`。本地标签和向远端发布分开处理。
