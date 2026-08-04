---
name: review-impact
description: 评估一个分支的改动影响，产出评审 Brief 与台架验证项清单。
disable-model-invocation: true
argument-hint: [分支|SHA|PR号]
---

Run a `/code-impact` assessment on `$0`（未给则用当前分支）。
