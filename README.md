# zxc-claude-toolkit

个人 Claude Code 扩展集合 —— Skills、Agents，以 [plugin marketplace](https://code.claude.com/docs/en/plugin-marketplaces) 形式分发。

## 安装

```bash
claude plugin marketplace add Zhao-xc-coder/claude-toolkit
```

```bash
claude plugin install starter-kit@zxc-claude-toolkit
```

也可以在会话里用 `/plugin` 界面浏览安装。

## 内容

| 插件 | 组件 | 说明 |
| :--- | :--- | :--- |
| `starter-kit` | skill `new-skill` | 在本仓库中脚手架一个新 Skill |
| | agent `skill-reviewer` | 审查 SKILL.md / agent 定义的规范性 |
| [`dev-workflow`](plugins/dev-workflow/README.md) | `idea-to-prd`、`prd-to-design`、`test-case-design`、`design-to-code`、`code-to-test` | 需求访谈、技术设计评审、测试用例设计与覆盖分析、分步实现与自测、独立验证 |

## 仓库结构

```text
.
├── .claude-plugin/
│   └── marketplace.json      # 市场清单，列出所有插件
├── plugins/
│   └── starter-kit/
│       ├── .claude-plugin/
│       │   └── plugin.json   # 插件清单
│       ├── skills/
│       │   └── new-skill/SKILL.md
│       └── agents/
│           └── skill-reviewer.md
├── docs/
│   └── authoring-reference.md  # frontmatter / 清单字段速查
└── templates/
    ├── SKILL.template.md
    └── agent.template.md
```

## 加一个新 Skill

```bash
mkdir -p plugins/starter-kit/skills/my-skill
```

把 [templates/SKILL.template.md](templates/SKILL.template.md) 复制成 `plugins/starter-kit/skills/my-skill/SKILL.md` 再改；或者装上本插件后直接 `/starter-kit:new-skill my-skill`。

字段含义查 [docs/authoring-reference.md](docs/authoring-reference.md)。

## 加一个新插件

在 `plugins/` 下建目录，写 `.claude-plugin/plugin.json`，然后在 `.claude-plugin/marketplace.json` 的 `plugins` 数组里加一条：

```json
{ "name": "新插件名", "source": "./plugins/新插件名", "description": "..." }
```

`source` 写从仓库根算起的完整相对路径。不要依赖 `metadata.pluginRoot` —— 实测它不会作用于 `./` 开头的路径。

## 本地开发

从仓库根添加为本地市场，改完即可测试：

```bash
claude plugin marketplace add ./
```

提交前校验：

```bash
claude plugin validate ./plugins/starter-kit --strict
```

生效规则：改 `SKILL.md` 立即生效；改 `agents/`、`hooks/`、`.mcp.json` 需要 `/reload-plugins` 或重启会话。

## 首次推送

```bash
git remote add origin https://github.com/Zhao-xc-coder/claude-toolkit.git
```

```bash
git push -u origin main
```

## License

MIT
