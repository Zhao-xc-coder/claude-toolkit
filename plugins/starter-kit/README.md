# starter-kit

编写 Skill / Agent 的脚手架与审查工具。

## 组件

### `/starter-kit:new-skill [name]`

在本仓库的插件里创建一个新的 Skill 目录和合规的 `SKILL.md` 骨架，包含写 `description` 的要点和常用可选字段说明。

### `@starter-kit:skill-reviewer`

只读的审查 agent。检查：

- 目录结构（`skills/`、`agents/` 是否误放进 `.claude-plugin/`）
- `SKILL.md` frontmatter 合规性、`description` 是否写清触发条件、是否超 1536 字符上限
- agent frontmatter 是否用了插件内禁用的 `hooks` / `mcpServers` / `permissionMode`
- `marketplace.json` 相对路径写法

报告问题，不改文件。

## 安装

```bash
claude plugin install starter-kit@zxc-claude-toolkit
```
