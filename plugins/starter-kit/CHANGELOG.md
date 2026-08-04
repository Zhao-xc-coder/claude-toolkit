# starter-kit 变更记录

版本号语义：`0.x` 阶段接口未稳定，次版本号变更可能带破坏性改动。
只有 bump 版本号时使用者才会收到更新 —— 行为变化必须记在这里。

## [0.1.0] — 2026-08-02

首个版本。

### 新增

- **`/starter-kit:new-skill`** —— 在本仓库脚手架一个新 Skill，生成合规的 `SKILL.md` 骨架，并说明 `description` 的写法要点与常用可选 frontmatter
- **`@starter-kit:skill-reviewer`** —— 只读审查 agent。检查目录结构（`skills/`、`agents/` 是否误放进 `.claude-plugin/`）、frontmatter 合规性、`description` 是否写清触发条件与是否超 1536 字符上限、agent 是否用了插件内被禁的 `hooks` / `mcpServers` / `permissionMode`、`marketplace.json` 的相对路径写法
