# fire-sys

火灾报警控制器（FACP）多认证访谈 skill。

## 状态：⏸ 暂停中

决策树设计稿已完成 → [DESIGN.md](DESIGN.md)

**在等以下材料到位后再继续：**

1. **GB 4717-2024 正版原文** —— 备电报警部位比例（20% 还是 1/15）直接决定电池选型，二手来源互相冲突；全部条款号与数值目前只有单一第三方 wiki 作来源，无第二个独立来源可印证
2. **EN 54-2 正版原文** —— 特别是 Table 1（哪些 Type 属于 options with requirements）
3. **UL 864 Ed.11** —— 章节编号是否相对 Ed.10 重排未知
4. **产品现状** —— 现有认证、硬件平台冻结程度、变更窗口安排

材料到位后的下一步：填 `schemes/{ccc,ul864,en54}.md`，然后落 SKILL.md。

## 计划结构

```text
plugins/fire-sys/
├── DESIGN.md                   决策树设计稿（已完成）
├── research/                   原始研究数据，未经采信
└── skills/                     ← 待建
    ├── cert-frontier/          primitive，model-invoked
    │   ├── SKILL.md            前沿重算 + 三分路由 + 一手来源纪律
    │   ├── DECISION-TREE.md    节点与先决条件
    │   ├── CONFLICTS.md        冲突登记册 + 触发条件
    │   ├── BASELINE.md         默认基线 + 覆盖优先级 + 强度标签
    │   └── schemes/            各体系事实性参考 ← 需正版标准填充
    ├── facp-cert/              wrapper，user-invoked
    └── cert-questionnaire/     把"须问第三方"的问题打包成可转发文档
```

## 最紧急的一件事（与本 skill 的进度无关）

**UL 864 Ed.11 生效日 2026-10-09。** Ed.10 的报告到期未完成完整评估会被撤销。
但 Ed.11 目前处于「已发布但被认定有错、UL 暂停测试、勘误尚在流程中」的状态。

行动：先向 UL / Intertek 书面确认 —— 现在是否受理 Ed.11 评估、勘误发布时间表、生效日是否顺延。
**拿到答复前不要把 Ed.11 当作架构冻结的输入。**

详见 [DESIGN.md 第 3 节](DESIGN.md#3-时间线警报不是冲突但会打乱排期)。
