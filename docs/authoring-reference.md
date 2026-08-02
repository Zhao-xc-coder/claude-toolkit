# 编写参考

Claude Code 插件 / Skill / Agent 的字段速查。来源：官方文档
[plugins-reference](https://code.claude.com/docs/en/plugins-reference)、
[plugin-marketplaces](https://code.claude.com/docs/en/plugin-marketplaces)、
[skills](https://code.claude.com/docs/en/skills)。

---

## 1. 插件目录结构

```text
plugins/<plugin-name>/
├── .claude-plugin/
│   └── plugin.json          # 清单（可选；省略则按默认位置自动发现，名字取目录名）
├── skills/                  # Skills：<name>/SKILL.md
│   └── my-skill/
│       ├── SKILL.md
│       ├── reference.md     # 可选，长参考资料
│       └── scripts/         # 可选，脚本
├── agents/                  # Subagent 定义，扁平 .md
├── commands/                # 扁平 .md 形式的 skill（旧形式，新插件用 skills/）
├── workflows/               # Workflow 脚本
├── hooks/hooks.json
├── .mcp.json
├── .lsp.json
├── bin/                     # 会被加入 Bash 工具的 PATH
├── settings.json            # 仅支持 agent / subagentStatusLine 两个键
└── output-styles/
```

> **最常见的错误**：把 `skills/`、`agents/` 等放进了 `.claude-plugin/`。
> `.claude-plugin/` 里只放 `plugin.json`，其余全部在插件根目录。

插件根的 `CLAUDE.md` **不会**被加载为项目上下文。要注入指令，写成 skill。

---

## 2. `plugin.json`

唯一必填字段是 `name`（kebab-case）。

```json
{
  "$schema": "https://json.schemastore.org/claude-code-plugin-manifest.json",
  "name": "plugin-name",
  "displayName": "Plugin Name",
  "version": "1.2.0",
  "description": "简短描述",
  "author": { "name": "...", "email": "...", "url": "..." },
  "homepage": "https://...",
  "repository": "https://github.com/...",
  "license": "MIT",
  "keywords": ["a", "b"],
  "defaultEnabled": true,

  "skills": "./custom/skills/",
  "commands": ["./custom/commands/x.md"],
  "agents": ["./custom/agents/y.md"],
  "workflows": "./custom/workflows/",
  "hooks": "./config/hooks.json",
  "mcpServers": "./mcp-config.json",
  "lspServers": "./.lsp.json",
  "outputStyles": "./styles/",
  "experimental": { "themes": "./themes/", "monitors": "./monitors.json" },
  "dependencies": ["helper-lib", { "name": "secrets-vault", "version": "~2.1.0" }]
}
```

要点：

- `version` 设了就锁定在该字符串，用户只有在你 bump 版本时才收到更新；不设则回退到 git commit SHA（每次提交都算新版本）。
- `skills` 是**追加**到默认的 `skills/` 扫描；`commands` / `agents` / `outputStyles` 是**替换**默认目录。
- 无法识别的顶层字段会被忽略（`validate` 只报 warning），所以一份清单可以同时兼容别的生态。用 `--strict` 让 warning 变 error。
- 字段**类型**错了才是硬失败（比如 `keywords` 写成字符串）。

---

## 3. `marketplace.json`

放在仓库根的 `.claude-plugin/marketplace.json`。必填：`name`、`owner`、`plugins`。

```json
{
  "name": "my-marketplace",
  "description": "...",
  "owner": { "name": "...", "email": "...", "url": "..." },
  "metadata": { "pluginRoot": "./plugins" },
  "plugins": [
    { "name": "local-plugin", "source": "./plugins/local-plugin", "version": "1.0.0" },
    { "name": "gh-plugin",    "source": { "source": "github", "repo": "owner/repo", "ref": "main" } }
  ]
}
```

**plugin source 的几种形式：**

| 类型 | 写法 | 说明 |
| :--- | :--- | :--- |
| 相对路径 | `"./plugins/x"` | 同仓库内。必须 `./` 开头，基准是仓库根，禁止 `../` |
| `github` | `{ "source": "github", "repo": "owner/repo", "ref": "main", "sha": "..." }` | |
| `url` | `{ "source": "url", "url": "https://...", "ref": "..." }` | 任意 git URL |
| `git-subdir` | `{ "source": "git-subdir", "url": "...", "path": "sub/dir" }` | monorepo，稀疏克隆 |
| `npm` | `{ "source": "npm", "package": "...", "version": "..." }` | |

同时给 `ref` 和 `sha` 时，`sha` 生效。

**注意**：相对路径依赖本地的仓库副本。如果用户是通过直接指向 `marketplace.json` 的 URL 添加市场，只会下载那一个文件，相对路径解析不了 —— 那种分发方式必须用 `github` / `url` / `npm` source。

**保留名**：`claude-code-marketplace`、`anthropic-plugins`、`agent-skills` 等官方名不能用，仿冒名（`official-claude-plugins` 之类）也会被拒。每个用户同名市场只能注册一个。

改名或删除插件时用顶层 `renames` 字段（`{"旧名": "新名"}`，删除写 `null`）做平滑迁移。

---

## 4. `SKILL.md` frontmatter

全部可选，但 `description` 强烈建议写 —— 它是 Claude 判断要不要自动加载的唯一依据。

| 字段 | 说明 |
| :--- | :--- |
| `name` | 显示名。插件 skill 里它替换命令的最后一段（`/plugin:name`）；个人/项目 skill 里只影响显示，命令仍取目录名 |
| `description` | 做什么 + 什么时候用。与 `when_to_use` 合并后 **1536 字符**截断 |
| `when_to_use` | 额外触发短语/示例请求，追加在 description 后，计入同一上限 |
| `argument-hint` | 补全提示，如 `[issue-number]` |
| `arguments` | 具名位置参数，正文用 `$name` 引用 |
| `allowed-tools` | 调用该 skill 的这一轮内免权限询问的工具；下一条消息即失效 |
| `disallowed-tools` | 该 skill 激活期间从工具池移除的工具 |
| `disable-model-invocation` | `true` = 不进 Claude 上下文，只能手动 `/name` |
| `user-invocable` | `false` = 不出现在 `/` 菜单，仅供 Claude 自动加载 |
| `model` | 激活期间的模型，或 `inherit` |
| `effort` | `low` / `medium` / `high` / `xhigh` / `max` |
| `context` | `fork` = 在独立 subagent 上下文里跑 |
| `agent` | 配合 `context: fork`，指定 subagent 类型 |
| `background` | 配合 `context: fork`，`false` = 当轮等结果 |
| `hooks` | 该 skill 生命周期内的 hooks |
| `paths` | glob，限定只在处理匹配文件时自动激活 |
| `shell` | `bash`（默认）或 `powershell`，作用于正文中的 `` !`cmd` `` 注入 |

插件 skill 的布尔字段接受 `yes`/`no`/`on`/`off`/`1`/`0`（任意大小写），不止 `true`/`false`。

**正文可用的替换变量：**

| 变量 | 含义 |
| :--- | :--- |
| `$ARGUMENTS` | 全部参数。正文没有它时，参数以 `ARGUMENTS: <值>` 追加 |
| `$0` / `$1` / `$ARGUMENTS[N]` | 按 0 起始下标取参数 |
| `$name` | `arguments` 里声明的具名参数 |
| `${CLAUDE_SKILL_DIR}` | 本 SKILL.md 所在目录（插件里是 skill 子目录，不是插件根） |
| `${CLAUDE_PROJECT_DIR}` | 项目根 |
| `${CLAUDE_SESSION_ID}` | 当前会话 ID |
| `${CLAUDE_EFFORT}` | 当前 effort 等级 |

`${CLAUDE_SKILL_DIR}` 在正文和 `allowed-tools` 的 Bash 规则里都会被替换 —— 这样可以让 skill 免询问地运行自带脚本。

> frontmatter YAML 写坏时，skill 会以空元数据加载：`/name` 仍可用，但 Claude 拿不到 description，永远不会自动调用。用 `claude --debug` 看解析错误。

---

## 5. Agent frontmatter

放在 `agents/<name>.md`。

```markdown
---
name: agent-name
description: 擅长什么、Claude 什么时候该调它
model: sonnet
effort: medium
maxTurns: 20
tools: Read, Glob, Grep
disallowedTools: Write, Edit
isolation: worktree
---

详细的 system prompt：角色、专长、行为准则。
```

支持字段：`name`、`description`、`model`、`effort`、`maxTurns`、`tools`、`disallowedTools`、`skills`、`memory`、`background`、`isolation`。

- `isolation` 唯一合法值是 `"worktree"`。
- **插件内的 agent 不支持** `hooks`、`mcpServers`、`permissionMode`（安全限制）。
- 启用插件后，agent 以 `插件名:agent名` 出现在 `@` 提示中。

---

## 6. 本地开发与校验

```bash
claude plugin validate ./plugins/starter-kit --strict
```

其他常用命令：

```bash
claude plugin marketplace add ./            # 把当前仓库当作市场添加（本地测试）
claude plugin install starter-kit@zxc-claude-toolkit
claude plugin list
claude plugin marketplace update zxc-claude-toolkit
```

会话内改动生效规则：

- 改 `SKILL.md` **立即**生效。
- 改 `agents/`、`hooks/`、`.mcp.json`、`output-styles/` **不会**自动生效 —— 需要 `/reload-plugins` 或重启。
