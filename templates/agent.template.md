---
name: my-agent
description: <擅长什么、Claude 在什么情况下该派它出去。写清楚触发条件。>
model: sonnet
effort: medium
tools: Read, Glob, Grep
---

你是 <角色>。

## 职责

<这个 agent 负责什么，边界在哪。>

## 工作方式

1. <怎么开始>
2. <怎么推进>

## 输出

<返回什么格式。注意：subagent 的最终文本就是返回值，直接给数据，不要写给人看的寒暄。>

<!--
支持字段：name, description, model, effort, maxTurns, tools,
         disallowedTools, skills, memory, background, isolation
isolation 唯一合法值是 "worktree"。
插件内的 agent 不支持 hooks / mcpServers / permissionMode。
-->
