---
name: my-skill
description: <做什么 + 什么时候用。第一句放最关键的触发场景，Claude 靠这段决定要不要加载。>
---

# <标题>

<一句话：这个 skill 解决什么问题。>

## 步骤

1. <第一步做什么>
2. <第二步做什么>
3. <怎么回报结果>

## 注意

- <边界条件、不该做什么>

<!--
可选 frontmatter（按需添加，别默认全写）：
  when_to_use: 额外触发短语
  argument-hint: [param]
  arguments: [a, b]            # 正文用 $a / $b
  allowed-tools: Read, Glob
  disallowed-tools: Write
  disable-model-invocation: true
  user-invocable: false
  model: inherit
  effort: medium
  context: fork
  paths: ["src/**/*.ts"]

长参考资料放同目录 reference.md，脚本放 scripts/ 并用 ${CLAUDE_SKILL_DIR} 引用。
完整字段见 docs/authoring-reference.md
-->
