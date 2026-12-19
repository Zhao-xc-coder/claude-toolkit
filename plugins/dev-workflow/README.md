# dev-workflow · 从需求到独立验证

每一阶段都可以单独使用。评审通过的范围交给下一阶段，未决定的问题保留编号。确认设计后，先单独评审用例，再按用户授权开始实现。

| 技能 | 交接内容 |
|---|---|
| [idea-to-prd](skills/idea-to-prd/SKILL.md) | 产品行为、使用场景、需求 R、验收 A、未决问题 Q |
| [prd-to-design](skills/prd-to-design/SKILL.md) | 总体架构图、各模块流程图、关键时序图，以及设计 D 与验收的对应关系 |
| [test-case-design](skills/test-case-design/SKILL.md) | 编码前设计和独立评审测试用例，维护统一模板，分析测试深度、覆盖缺口和变更影响 |
| [design-to-code](skills/design-to-code/SKILL.md) | 编码前核对用例评审结论，按确认范围实现并按原编号记录开发自测 |
| [code-to-test](skills/code-to-test/SKILL.md) | 实现后按已评审的用例独立验证，记录实板、集成与回归结果 |

Claude Code 的插件入口形如 `/dev-workflow:idea-to-prd`。Codex 使用 `$idea-to-prd`、`$prd-to-design`、`$test-case-design`、`$design-to-code`、`$code-to-test`。

技术设计确认后，先用 `$test-case-design` 编制当前模块的测试用例，单独交给用户评审。评审通过后，`$design-to-code` 核对用例版本及覆盖范围，再按用户授权实现并自测。实现后由 `$code-to-test` 按评审通过的用例独立验证。

`$test-case-design` 维护[单条用例](skills/test-case-design/assets/test-case.md)、[模块报告](skills/test-case-design/assets/module-report.md)和[项目总览](skills/test-case-design/assets/test-overview.md)三份模板。每个模块使用一份测试报告，分开记录“测试用例”“开发自测”和“独立验证”。用例沿用稳定编号，执行时关联用例版本和被测版本。“测试用例”中记录评审范围、意见和结论，已有报告保留原记录。用例评审通过后，尚未执行的测试仍标为“未执行”。

[测试深度](skills/test-case-design/SKILL.md)按功能风险分基础级、增强级、关键级，逐级增加适用检查项。同一模块可以有多个等级。开发自测与独立验证按已评审的分工分别记录证据，标明未覆盖的功能、等级和影响。等级不决定是否必须上板，实物行为按验收依据取证。

共享驱动按调用方最高风险等级确定测试深度和两项覆盖率门槛。驱动报告统一统计共享逻辑，各调用方引用驱动报告并分别验证自己的业务路径。总览中共享逻辑只计一次，自测和独立验证分别保留证据。

全部自研业务及驱动逻辑纳入单元测试覆盖率统计，包括通用驱动、BSP 判断与转换和生成文件中的手写逻辑。排除 HAL 库、第三方库、自动生成代码和测试代码。纯硬件读写关联实板用例，模块报告按职责记录范围、依据和证据。

单元测试按功能等级分别核对语句覆盖率、分支覆盖率下限，并逐条验证重要路径。用例设计时列出下限、依据和路径，开发自测记录原始计数及断言，独立验证复核统计口径、数据和路径证据。两阶段共用 [test-case-design 的分级门槛表](skills/test-case-design/SKILL.md)，按未舍入的比率分别判定。达到下限即达标，重要路径缺少证据时仍保留待验证。

必测项尚未执行或受阻时，在原模块报告中保留用例状态、证据、影响范围和续测条件。核对实际依赖后，无依赖的模块可按原有评审和授权流程继续。条件就绪时按原用例编号补测，保留原记录。

每个项目维护一份统一测试总览及同名离线 HTML。先更新各模块报告，再由 `$test-case-design` 同步用例评审与覆盖分析，`$design-to-code` 同步开发自测，`$code-to-test` 同步独立验证，实板测试注明证据来源。总览按模块列出版本和进度，页首汇集失败、受阻和待测用例。总览与模块报告通过相对链接双向导航。

开发自测和独立验证是两个测试阶段。每个阶段都可做单元、实板功能和集成测试，并逐步选择自动执行、人机协同或人工观察。纯逻辑优先用主机测试框架。实板测试按可用条件自动采集串口或仪器数据，仅把需要人工参与的操作交给用户。报告保留执行方式和证据，总览分别汇总阶段结果与类型覆盖。

自动化测试代码按职责分工。`$design-to-code` 维护主机单元测试框架、开发自测和必要测试接口，`$code-to-test` 维护独立验证脚本和流程。两者共用运行器、通信与仪器适配、日志和报告工具。独立验证从已评审用例确定判据。执行阶段发现缺口时，将对应的验收编号、用例版本和证据交回 `$test-case-design`。沿用原评审结论，仅新增或受实质变更影响的用例需要复审。按验收项分别统计已设计覆盖与已评审覆盖，单列执行结果和代码覆盖率。

## 阅读与评审

Markdown 便于查编号、看 Git 差异和逐条更新。HTML 便于导航、读表格和打印。两者都可以供 AI 阅读。把关键结论放在正文和表格中，图示附上文字说明。只拿到 HTML 时，可以通过 `main` 定位正文。编号和确认状态比表现样式更重要。

使用插件目录下的可选工具和 Pandoc 3 处理带一级标题的 Markdown。输出与原稿同目录，保留相对链接。脚本只生成评审页，原稿有变更后重新运行。修改评审意见时先改原稿。

```sh
python review.py path/to/design.md
python review.py path/to/design.md --check
```

使用普通 Markdown 表格与文字，不要依赖内嵌 HTML 或浏览器脚本。图片用本地相对路径，传阅时连同引用的图片一起交付。单独使用技能时，也可以用项目自己的生成工具遵循相同规则。

## 在 Codex 中使用指定版本

在插件目录使用 Git 和 Python 3.9 或更高版本。先比较差异，再按需安装。回退时指定较早的标签，工作区和 Git 历史保持不变。

```sh
git tag --list "dev-workflow-v*"
python sync.py dev-workflow-v0.1.3
python sync.py dev-workflow-v0.1.3 --apply
```

如需只回退本次访谈规则，执行 `python sync.py dev-workflow-v0.1.2 --only idea-to-prd --apply`。重新运行预览可核对安装文件与目标标签是否一致。

当前 `sync.py` 只处理 `idea-to-prd`、`prd-to-design` 和 `design-to-code`。可加 `--only design-to-code` 单独处理一个。目标为 `$CODEX_HOME/skills`，未设置时用 `~/.codex/skills`。只处理这三个目录的 `SKILL.md` 和 `agents/openai.yaml`。修改前检查标签里是否保存了原文件，遇到未知内容先停下。每个文件单独写入和校验，中途失败可排查后重试。退出码 0 表示一致，1 表示预览发现差异，2 表示错误。

`test-case-design` 和 `code-to-test` 目前独立安装。将 `skills/` 下这两个目录的 `SKILL.md`、`agents/openai.yaml` 以及 `test-case-design/assets/` 中的三份 Markdown 模板按原相对路径同步到 Codex 的同名技能目录。已有文件先比对差异。旧标签的同步操作不会改动这两个目录。

## 怎样迭代

1. 记录一个实际问题，用去掉项目细节的例子说明原行为、希望看到的行为和应保持的行为。项目专有要求留在项目里。
2. 只调整负责这一行为的技能。拿原例和一个反例分别检查，再确认相邻阶段能继续使用交接内容。
3. 只给有改动的技能更新 `metadata.version`。同步插件清单和市场清单中的组合版本，更新[变更记录](CHANGELOG.md)。修复和小改动递增末位。改变交接语义时说明旧文档的兼容办法。
4. 每次本地版本用 `dev-workflow-v主.次.修订` 标签固定该版本的技能组合。保留旧标签。要了解单项演进，可从本目录执行 `git log -- skills/design-to-code`。本地标签和向远端发布分开处理。
