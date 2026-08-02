---
name: new-skill
description: 在本仓库中新建一个 Skill（生成 skills/<name>/SKILL.md 骨架并填好 frontmatter）。当用户说"新建 skill""加一个技能""scaffold a skill"时使用。
argument-hint: [skill-name]
allowed-tools: Read, Write, Glob
---

# 新建 Skill

目标：在本仓库的插件里创建一个结构正确、frontmatter 合规的新 Skill。

## 步骤

1. **确定名称**。取 `$0` 作为 skill 名；没给就问用户。必须是 kebab-case，无空格、无路径分隔符。目录名决定调用命令（`/starter-kit:<name>`）。

2. **确定归属插件**。用 Glob 找 `plugins/*/.claude-plugin/plugin.json`。只有一个就用它；多个则问用户放哪个。

3. **确认不重名**。检查 `plugins/<plugin>/skills/<name>/` 是否已存在，存在就停下来问。

4. **写 `plugins/<plugin>/skills/<name>/SKILL.md`**，用下面的模板。

5. **回报**：给出文件路径、调用方式（`/<plugin>:<name>`），并提示改动 `skills/` 以外的组件需要 `/reload-plugins`。

## 模板

```markdown
---
name: <kebab-case-name>
description: <做什么 + 什么时候用。第一句放最关键的触发场景。>
---

# <标题>

<一句话说明这个 skill 解决什么问题。>

## 步骤

1. ...
2. ...

## 注意

- ...
```

## 写 description 的规则

`description` 是 Claude 决定要不要自动加载这个 skill 的唯一依据，一直占着上下文，所以：

- **前置关键触发词**：`description` + `when_to_use` 合并后超过 1536 字符会被截断。
- **写"什么时候用"，不只是"是什么"**。`"审查 SKILL.md"` 不如 `"当用户要求检查/审查 skill 定义、或提交前校验 frontmatter 时使用"`。
- **需要更多触发例句**就加 `when_to_use` 字段，别把 `description` 撑长。

## 何时拆分文件

SKILL.md 只放"怎么做"。长参考资料（API 表、规范条文、示例集）放同目录的 `reference.md`，在正文里指路即可 —— 正文按需加载，附件只在真正需要时才读，省上下文。可执行脚本放 `scripts/`，用 `${CLAUDE_SKILL_DIR}` 引用，路径与 cwd 无关。

## 常用可选 frontmatter

只在确实需要时才加，不要默认全写上：

| 字段 | 用途 |
| :--- | :--- |
| `when_to_use` | 额外的触发短语/示例请求，追加在 description 后 |
| `argument-hint` | 自动补全时的参数提示，如 `[issue-number]` |
| `arguments` | 具名参数，正文中用 `$name` 引用 |
| `allowed-tools` | 本轮免权限询问的工具 |
| `disallowed-tools` | 本 skill 激活期间禁用的工具 |
| `disable-model-invocation` | `true` = 只能手动 `/name` 调用，不进 Claude 上下文 |
| `user-invocable` | `false` = 不出现在 `/` 菜单，仅供 Claude 自动加载 |
| `model` / `effort` | 该 skill 激活时的模型/思考强度 |
| `context: fork` | 在独立 subagent 上下文里跑 |
| `paths` | glob，限定只在处理匹配文件时自动激活 |

完整字段见 [docs/authoring-reference.md](../../../../docs/authoring-reference.md)。
