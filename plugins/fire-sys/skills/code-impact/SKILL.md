---
name: code-impact
description: 评估一段代码改动的影响范围，产出评审 Brief 与台架验证项清单。当用户要评审一个分支/PR、要圈定回归测试范围、问"这次改动影响了什么"、"要测哪些东西"、或提到 EVT 自测范围时使用。依赖 graphify 知识图谱。
allowed-tools: Read, Glob, Grep, Bash(python ${CLAUDE_SKILL_DIR}/scripts/:*), Bash(git log:*), Bash(git show:*)
---

# 代码改动影响评估

产出一份文件、三个区块：Brief 给评审人，白盒清单给开发自测，黑盒清单给测试台架。

判定规则分散在三份参考里：
[TRAVERSAL.md](TRAVERSAL.md) 划簇与传播 · [EVIDENCE.md](EVIDENCE.md) 凭证纪律 · [SEAMS-FORMAT.md](SEAMS-FORMAT.md) 缝的格式

**贯穿全程的一条规则：每一处"没做"，都在产出物里留下一条记录。** 被剪枝的传播、未收敛的路径、不可达的白盒分支、凭证不足的黑盒项、降级运行、被豁免的硬阻断 —— 六类都要显名。一份看起来很干净、实则静默砍掉一整块的清单，比没有清单更危险。

`SEAMS.md` 靠使用增量长起来，缺失或很短都属正常。不要因为它短就拒绝分析 —— 短的时候把覆盖度如实报出来即可。

## 1. 前置与输入

```bash
python ${CLAUDE_SKILL_DIR}/scripts/precheck.py --repo <仓库路径>
python ${CLAUDE_SKILL_DIR}/scripts/resolve_ref.py --repo <仓库路径> --ref <分支|SHA|PR号> --trunk <主干分支>
```

`precheck.py` 查两道硬门槛（graphify 可用、目标仓库已建图）和一道软门槛（`SEAMS.md`）。

**硬门槛**不过就停下来，告诉用户缺什么、怎么补、大概要多久，然后**让用户选**：补齐后重跑，还是降级运行。不要替用户决定。选了降级就记住降级项，第 6 步要写进产出文件顶部——写清楚缺了什么、后果是什么，不要只写"精度降低"。

**`SEAMS.md` 缺失或很短是正常的**，不要挡路。缝清单靠使用增量长起来：第 3 步遇到未登记的边界时当场问，问一条长一条。

**Done when** 你手上有 `{base_sha, head_sha}` 两个确定的 commit，以及一份明确的降级项清单（可以为空）。

## 2. 双图与差分

```bash
python ${CLAUDE_SKILL_DIR}/scripts/make_worktree.py --repo <path> --sha <base_sha> --create
# 在临时 worktree 里建 base 图：graphify <worktree路径> --update --directed
# head 图同理，在主工作区
python ${CLAUDE_SKILL_DIR}/scripts/graph_diff.py --base <base graph.json> --head <head graph.json>
python ${CLAUDE_SKILL_DIR}/scripts/collect_diff.py --repo <path> --base <base_sha> --head <head_sha>
python ${CLAUDE_SKILL_DIR}/scripts/fan_in.py --graph <head graph.json> --threshold <阈值>
make_worktree.py --remove   # 必删，异常路径也要删
```

主工作区永不改动。允许的写操作只有 `fetch` 和临时 `worktree`。

影响集 = base 图反向依赖 ∪ head 图反向依赖。两张图缺一不可：**被删除的调用关系只在 base 图里，新增的节点只在 head 图里**。

传播三段式停止（详见 [TRAVERSAL.md](TRAVERSAL.md)）：**已登记的缝** → **高置信候选**（第 3 步当场问）→ **顶层目录边界**兜底。枢纽节点全程剪枝。

**Done when** 你能列出：改动直接触及的节点、影响集、三类停止点各自的清单（已登记缝 / 待确认候选 / 未收敛边界）、被枢纽剪枝截断的路径含扇入度数值、新增与删除的边。

## 3. 补缝与划簇

### 3a. 当场补缝（限 3 条）

`graph_diff.py` 的 `candidates_to_confirm` 是传播中撞上的**高置信候选** —— 未登记但强规则命中的边界。按重要性取前 3 条问用户，**每条给填好的完整猜测，用户回"对"或直接改**：

```
路径 evaluate_zone → alarm_task → hal/led.c::set_alarm_led 未收敛到已登记的缝。
该节点命中强规则（人机输出 + 向下调用 HAL_GPIO_WritePin），推测是缝：
  观察方式 : 肉眼看面板红灯
  安全等级 : 安全相关
  标准条款 : GB 4717-2024 火警响应 10s（推测）
是缝吗？以上三项对吗？
```

一条缝 = 一个问题。确认后**立刻写入 `SEAMS.md` 并用于本次分析**。

超出 3 条的、以及目录边界截断处的节点，默默进产出物末尾的**补缝候选清单**，不打断。

### 3b. 划簇

用 `graph_diff.py` 的连通分量做结构边界，用凭证做语义边界，**取交集**：一簇里出现多个不同的 issue/bug 号就按凭证再切一层。

簇的编号与命名要稳定 —— 同一个 range 重跑两次，簇的划分和编号应当一致。

**Done when** 当场确认的缝已写入 SEAMS.md；每个被改动的节点都归属于且仅归属于一个簇，没有游离节点。

## 4. 语义评估

对每簇，按 [EVIDENCE.md](EVIDENCE.md) 收集凭证，然后判三条：

| 判据 | 问题 |
| :--- | :--- |
| **覆盖** | 凭证要求的行为，改动都实现了吗？ |
| **溢出** | 改动里有没有凭证没要求的部分？ |
| **契合** | 方式对不对？缺陷修复是命中根因还是掩盖症状？ |

**溢出分级**：溢出触及了缝（改变了可观测行为却没有凭证）→ **硬阻断**；只在内部实现层 → 提示。

无凭证的整簇 = 整簇溢出，按同一规则处理。

**Done when** 每簇三条判据都有结论，硬阻断项已单独列出。

## 5. 生成验证项

白盒与黑盒的凭证来源完全不同，规则见 [EVIDENCE.md](EVIDENCE.md)。

**白盒**（开发自测）—— 凭证是 head 代码。每条指向具体的分支、条件或边界常量。按可达性三分：正常可达 / 需注入（说明注入手段）/ 不可达（**转代码走查，不进台架清单**）。

**黑盒**（测试台架）—— 凭证是代码之外的东西。每条能回答"谁会这么用，依据在哪"。凭证达不到完整度门槛的，**不生成**，改为列出缺什么。

两者共用分级：通向安全缝的 ∪ 改动直接触及的 = **必测**，其余 = 建议测。

**Done when** 每簇都有白盒项与黑盒项，或有明确的"不生成"记录及原因；每条验证项都带观察方式与预期。

## 6. 交付

**产出 JSON，不要自己排版。** 格式见 [REPORT-FORMAT.md](REPORT-FORMAT.md)。

```bash
python ${CLAUDE_SKILL_DIR}/scripts/render_report.py \
    --data <报告数据>.json --out-dir <仓库根>/impact-reports
```

必填 section，顺序固定：

| id | kind | 内容 |
| :--- | :--- | :--- |
| `brief` | 顶层字段 | 能不能合、风险在哪、硬阻断数。**30 秒读完** |
| `whitebox` | checklist | 白盒：必测 / 建议测 / 不可达转走查 |
| `blackbox` | checklist | 黑盒：必测 / 建议测 / 凭证不足未生成 |
| `clusters` | table `collapsed` | 改动簇 + 三判据结论 |
| `graph_delta` | table `collapsed` | 新增 / 删除的边 |
| `coverage` | keyvalue | 缝覆盖度四个数 |
| `seam_backlog` | table | 补缝候选清单 |

**`coverage` 不能省。** 增量模式最大的风险是用了半年只有 3 条缝，而报告看起来一切正常。四个数摆出来，读的人才知道这份分析的可信边界在哪；未收敛路径长期居高不下就说明该跑一次 `/seams-init` 批量补了。

验证项的 `meta` 至少要有**怎么做**和**怎么观察** —— 缺了它，拿到清单的人还得再问一轮。

`gaps` 六类都要出现，无内容时给空数组，不要省略条目。

**Done when** 脚本返回 `ok: true` 且列出了写入的文件路径。它校验失败时不生成任何文件 —— 别绕过校验手写报告。

## 完成条件

- [ ] 每个簇都有：影响集、三判据结论、白盒项、黑盒项（或"不生成"记录及原因）
- [ ] 六类"没做"全部显名：剪枝的传播、**未收敛的路径**、不可达的白盒分支、凭证不足的黑盒项、降级项、被豁免的硬阻断
- [ ] 当场确认的缝已写入 SEAMS.md；未问到的候选已进补缝清单
- [ ] 缝覆盖度已给出
- [ ] 每个硬阻断项要么已解决，要么记录了豁免理由
- [ ] 临时 worktree 已删除
- [ ] 产出文件已写入

## It's working if

- 开发看完白盒清单后**改了代码**（发现了自己没想到的分支）
- 黑盒清单里没有"理论上如果用户先 A 再 B 再 C"这类推演出来的场景
- 评审人凭 Brief 就能决定合不合，不需要往下翻
- 遇到凭证不足时，输出的是"缺复现步骤，请补充"，而不是一条编出来的 case
