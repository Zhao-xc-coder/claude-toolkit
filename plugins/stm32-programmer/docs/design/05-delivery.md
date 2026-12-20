# 05 · 安装与版本管理

**STM32 Programmer　·　v0.1.0 首版　·　设计稿 0.3　·　评审决策已回写**

[技术设计总览](../../DESIGN.html)　/　[输出、日志与协同](04-results.html)　/　[验收计划与交接](06-acceptance.html)

**M05　D01、D03、D10、D12 · R-03～R-05、R-09、R-11 ｜ A01、A03、A05、A08～A10、A12**　为人工与自动化提供统一入口。分别记录 Python 工具与厂商程序的路径、版本及能力证据。首版验收 Windows x64。

## 发布与切换

![先在独立候选环境核对依赖，再切换入口，自检失败时回到旧版本][env]

图 9　M05.1 ｜ A12。入口是本机唯一需要切换的指向。源码更新、已安装版本和已运行任务相互隔离。[图源](figures/env.svg)

| 位置 | 归属与内容 | 发布边界 |
|---|---|---|
| `5_AI_Github/plugins/stm32-programmer/` | 本工具独立源码、设计、依赖声明、测试及变更记录 | Git 独立版本。拟用标签 stm32-programmer-v0.1.0，不随 dev-workflow 或 Serial MCP 同步升级 |
| 用户安装目录 | 每个工具和版本各自的 Python 虚拟环境，稳定入口指向已选版本 | 本地安装与 Git 工作区分开。已运行任务持有原路径至退出 |
| 用户配置区 | 本机 CLI 位置、版本偏好、项目别名与设备选择 | 安装、更新、回退均保留。项目级配置的归属见 [配置与固件选择](01-plan.html) |
| 厂商安装目录 | 用户已安装的 STM32CubeProgrammer CLI 及厂商依赖 | 只读发现与调用，不打包分发 ST 软件，不自动替换已安装版本 |

**切换顺序**　查询源码版本和当前安装版本 → 展示差异 → 以选定标签建立候选环境 → 核对依赖、配置兼容、统一入口、厂商帮助和 JSON → 切换后复检。切换前失败保留旧入口，切换后失败恢复旧入口。首次安装失败报告未安装。安装与诊断不枚举或连接设备。实际烧录能力另行验证。

在同一个虚拟环境内覆盖升级虽然省空间，依赖安装中断却会同时损坏当前可用版本。独立候选环境多占一份磁盘空间，换来可测试的回退路径。安装器只在升级时串行切换入口，不加入常驻后台服务。

## 环境发现

**M05.2 · 一次选定，全程固定。** 将自动发现与 M01 的参数优先级分开。先处理显式路径和本机偏好，项目可约束兼容版本，不应带入另一台电脑的绝对安装路径。

| 查找顺序 | 候选来源 | 行为 |
|---|---|---|
| 1 | 本次明确给出的 CLI 路径 | 校验文件和版本。失效直接报错并给出修正办法 |
| 2 | 本机已确认的路径 | 路径迁移或程序版本变化时报告差异，返回重新确认候选 |
| 3 | PATH、厂商常用安装位置、STM32Cube 工具组件 | 规范化路径、去重，分别读取帮助或版本信息。对照兼容记录，优先已验证组合 |
| 4 | 无唯一合适候选 | 给出候选路径与版本，交用户或上层明确选择。不按目录枚举先后猜测 |

R-05 的 doctor 环境诊断可独立运行，检查解释器、包版本、依赖完整性、统一入口、厂商路径和帮助可用性，逐项列出来源与异常。首次选择经确认后，由安装或配置流程单独保存本机路径与版本偏好。未找到 ST 工具时仍能运行独立 CLI、查询版本和报告诊断，相关硬件操作不可用。日常发现只读本机文件和厂商帮助，不打开设备。未找到 CLI 时提供 [ST 官方下载入口](https://www.st.com/en/development-tools/stm32cubeprog.html)和缺失项。VS Code 所带工具仅是一个候选来源。普通终端和自动化运行环境无需启动 IDE。

**当前证据**　早期独立安装曾为 2.23.0，设计核对时同一路径的 CLI 帮助显示 2.24.0。每次记录实际路径和版本。单次任务锁定后端，版本或行为发生变化时不能带着旧能力记录继续提交。

## 兼容记录

**M05.4 · R-03、R-04、R-09、R-11**　按已验证组合记录能力，不为没有证据的设备或工具版本推断支持。建议将状态分为待验证、已验证和不支持，保留对应样本、验证条件与限制。

| 记录维度 | 至少包含 | 失败或未知时 |
|---|---|---|
| 配置与工具版本 | 可读取的项目和本机配置版本、计划格式、请求记录版本、结果版本、锁目录及会话约定 | 回退前验证旧版可读，不覆盖配置，不允许通过切换版本绕过未决请求或会话占用 |
| 目标与布局 | 芯片型号、容量、Bank 映射、扇区边界、写入对齐、可读区域、UID 读取条件 | 区分未知能力与设备故障。缺布局或实际不一致时停止写入，UID 不可用按 M02 处理 |
| 擦除模式 | 后端版本、目标与接口、ELF / HEX / BIN、传统或增量机制、空洞和填充行为、最大影响范围 | 无法证明满足项目边界的方式不选用。不得整片擦除兜底，不做共享扇区 RMW |
| 证据解析 | 按版本及本地化输出维护退出码、标准输出、错误输出和阶段标记样本，包括非零退出、截断和冲突 | 未知输出保守停止。不能用成功关键词覆盖失败，不将 CLI 能力推断成已通过实板检查 |
| 读取与控制 | 读回上限、分块与对齐、末块、无复位连接、暂停保持、继续及复位后的状态 | 不支持的请求明确返回能力限制，不切换到影响更大的操作 |

[ST 编程与擦除说明](https://dev.st.com/stm32cube-docs/prog/2.24.0/en/docs/markup/CubeProg_Command_Lines.html)区分不同编程方式。首版预留增量写入能力，先在 STM32H533 基准板比较两种方式的尾部与跨洞影响，再选用已验证且符合边界的默认方式。未验证前不能假定任一模式只擦除镜像覆盖的扇区。

## 包与适配边界

| 设计项 | 首版方案 | 取舍与待验证点 |
|---|---|---|
| Python 包 | 以 pyproject.toml 声明标准包和统一入口 `stm32-programmer`，执行依赖与测试依赖分组锁定 | 确认可支持的解释器范围与干净环境复装结果后再公布兼容版本 |
| 基础能力 | 优先使用标准库处理子进程、路径、JSON、日志、时间及摘要 | Windows 锁、取消和进程树回收单独收口，不能让平台判断散入业务逻辑 |
| 配置及镜像 | YAML 为推荐配置格式，限制为普通数据。若采用 PyYAML、pyelftools、IntelHex 等成熟库，分别验证格式边界并锁定版本 | 候选库名称属于选型建议，不代表已安装。ELF 数据初值与稀疏 HEX 是比对重点 |
| 测试 | pytest 作为开发依赖候选。使用厂商输出样本和可控替身覆盖主机逻辑 | 不让模拟测试替代真实连接、写入和断开后控制状态的验证 |
| 后续分发 | 复用同一 CLI 入口与结果模型，保留打包 EXE 及接入 MCP 的可能 | 首版无 EXE、无 MCP 服务、无跨平台兼容声明 |

### M05.3 · 厂商后端

后端接收操作、目标及连接约束、实际私有副本、已冻结段表与地址、有效和潜在范围、校验方式、末尾动作、读回范围及期限。M05 生成可检查的厂商参数和能力依据，M03 在启动前按 R-01 逐项核对。后端返回分通道的原始证据和逐阶段解析结果，M04 按统一规则归并。仅由 M03 提交写入。

| 能力 | 最低可验证语义 | 不支持时 |
|---|---|---|
| 版本、枚举、信息 | 有来源的候选、系列信息和能力证据 | 返回环境或能力错误，不凭空补齐 |
| 连接、控制、读取 | 明确连接副作用、读取长度、复位方式和退出时状态 | 不自动切换到影响更大的模式 |
| 下载与校验 | 提交边界、擦除影响、明确写入、紧随校验和独立读回分开报告。默认成功路径不额外读回整个镜像 | 禁止把无效的独立 -v 当成校验成功，禁止切换后端补写 |
| 清理 | 可取消本任务，回收自己的子进程，留存输出 | 无法确认进程或目标状态时返回缺口，不能重放原请求 |

**实现注意**　首版可直接使用一个后端。不要为尚无实物证据的 J-Link、OpenOCD 预建空实现或通用注册服务。升级厂商版本后，以记录的输出样本和基准板复验受影响的步骤。 首版仍使用 STM32CubeProgrammer CLI，不增加厂商 API 后端。回归样本与真实执行记录按 [M04](04-results.html#输出与归档)脱敏。

## 验收观察点

| 编号 | 验证条件 | 通过时应观察到 |
|---|---|---|
| A12 | 干净环境首次安装、从任意工作目录调用、安装新版、回退旧版 | 同一入口指向指定版本，本机配置内容不变。安装诊断不会调用板卡 |
| A03、A12 | 两套厂商程序共存，配置路径失效，路径含中文、空格及括号 | 记录明确来源，无法唯一确认时给出候选，当前任务不会暗中换版本 |
| A01、A10 | 命令行独立运行，无 VS Code、无串口服务、厂商程序缺失 | 独立入口可返回结构化环境错误。安装失败与设备未连接可区分 |

---

[技术设计总览](../../DESIGN.html)　/　[输出、日志与协同](04-results.html)　/　[验收计划与交接](06-acceptance.html)　·　[返回页首](#top)

[env]: data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHdpZHRoPSI5MjAiIGhlaWdodD0iMzMyIiB2aWV3Qm94PSIwIDAgOTIwIDMzMiIgcm9sZT0iaW1nIiBhcmlhLWxhYmVsbGVkYnk9InRpdGxlIj48dGl0bGUgaWQ9InRpdGxlIj5NMDUgICAvICAg54mI5pys5a6J6KOF44CB6aqM6K+B5LiO5YiH5o2iPC90aXRsZT4KPGRlZnM+PG1hcmtlciBpZD0iYTAiIHJlZlg9IjgiIHJlZlk9IjQiIG1hcmtlcldpZHRoPSI5IiBtYXJrZXJIZWlnaHQ9IjgiIG9yaWVudD0iYXV0byIgbWFya2VyVW5pdHM9InVzZXJTcGFjZU9uVXNlIj48cGF0aCBmaWxsPSIjMjc2MTVmIiBkPSJNMCAwIEw5IDQgTDAgOFoiLz48L21hcmtlcj48bWFya2VyIGlkPSJhMSIgcmVmWD0iOCIgcmVmWT0iNCIgbWFya2VyV2lkdGg9IjkiIG1hcmtlckhlaWdodD0iOCIgb3JpZW50PSJhdXRvIiBtYXJrZXJVbml0cz0idXNlclNwYWNlT25Vc2UiPjxwYXRoIGZpbGw9IiM5ZjUxMTMiIGQ9Ik0wIDAgTDkgNCBMMCA4WiIvPjwvbWFya2VyPjxtYXJrZXIgaWQ9ImEyIiByZWZYPSI4IiByZWZZPSI0IiBtYXJrZXJXaWR0aD0iOSIgbWFya2VySGVpZ2h0PSI4IiBvcmllbnQ9ImF1dG8iIG1hcmtlclVuaXRzPSJ1c2VyU3BhY2VPblVzZSI+PHBhdGggZmlsbD0iIzUzNmY4NyIgZD0iTTAgMCBMOSA0IEwwIDhaIi8+PC9tYXJrZXI+PC9kZWZzPgo8cmVjdCB3aWR0aD0iOTIwIiBoZWlnaHQ9IjMzMiIgZmlsbD0iI2Y1ZjlmYSIgcng9IjE0Ii8+CjxnIGZvbnQtZmFtaWx5PSJNaWNyb3NvZnQgWWFIZWksIFBpbmdGYW5nIFNDLCBOb3RvIFNhbnMgQ0pLIFNDLCBzYW5zLXNlcmlmIj4KPHRleHQgeD0iMjAiIHk9IjI4IiB0ZXh0LWFuY2hvcj0ic3RhcnQiIGZvbnQtc2l6ZT0iMTUiIGZvbnQtd2VpZ2h0PSI3MDAiIGZpbGw9IiMwNTZhNjAiPk0wNSAgIC8gICDniYjmnKzlronoo4XjgIHpqozor4HkuI7liIfmjaI8L3RleHQ+CjxyZWN0IHg9IjIwIiB5PSI0OSIgd2lkdGg9IjI1MCIgaGVpZ2h0PSI3MiIgcng9IjkiIGZpbGw9IiMxNzNkNTAiIHN0cm9rZT0iIzE3M2Q1MCIgc3Ryb2tlLXdpZHRoPSIxLjM1Ii8+Cjx0ZXh0IHg9IjE0NSIgeT0iODAiIHRleHQtYW5jaG9yPSJtaWRkbGUiIGZvbnQtc2l6ZT0iMTciIGZvbnQtd2VpZ2h0PSI3MDAiIGZpbGw9IiNmZmYiPumAieWumuWPkeW4g+eJiOacrDwvdGV4dD4KPHRleHQgeD0iMTQ1IiB5PSIxMDMiIHRleHQtYW5jaG9yPSJtaWRkbGUiIGZvbnQtc2l6ZT0iMTUiIGZvbnQtd2VpZ2h0PSI0MDAiIGZpbGw9IiNkNmVlZWUiPueLrOeri+agh+etviDCtyDmnKzmnLrlronoo4XkvY3nva48L3RleHQ+CjxyZWN0IHg9IjMzNSIgeT0iNDkiIHdpZHRoPSIyNTAiIGhlaWdodD0iNzIiIHJ4PSI5IiBmaWxsPSIjZmZmZmZmIiBzdHJva2U9IiM5NGI5YmMiIHN0cm9rZS13aWR0aD0iMS4zNSIvPgo8dGV4dCB4PSI0NjAiIHk9IjgwIiB0ZXh0LWFuY2hvcj0ibWlkZGxlIiBmb250LXNpemU9IjE3IiBmb250LXdlaWdodD0iNzAwIiBmaWxsPSIjMTMzYTRhIj7mo4Dmn6XmlrDnjq/looM8L3RleHQ+Cjx0ZXh0IHg9IjQ2MCIgeT0iMTAzIiB0ZXh0LWFuY2hvcj0ibWlkZGxlIiBmb250LXNpemU9IjE1IiBmb250LXdlaWdodD0iNDAwIiBmaWxsPSIjM2M1YjcwIj7kvp3otZbjgIHphY3nva7jgIHor7fmsYLorrDlvZXkuI7plIHnuqblrpo8L3RleHQ+CjxyZWN0IHg9IjY1MCIgeT0iNDkiIHdpZHRoPSIyNTAiIGhlaWdodD0iNzIiIHJ4PSI5IiBmaWxsPSIjZmZmZmZmIiBzdHJva2U9IiM5NGI5YmMiIHN0cm9rZS13aWR0aD0iMS4zNSIvPgo8dGV4dCB4PSI3NzUiIHk9IjgwIiB0ZXh0LWFuY2hvcj0ibWlkZGxlIiBmb250LXNpemU9IjE3IiBmb250LXdlaWdodD0iNzAwIiBmaWxsPSIjMTMzYTRhIj7liIfmjaLnu5/kuIDlhaXlj6M8L3RleHQ+Cjx0ZXh0IHg9Ijc3NSIgeT0iMTAzIiB0ZXh0LWFuY2hvcj0ibWlkZGxlIiBmb250LXNpemU9IjE1IiBmb250LXdlaWdodD0iNDAwIiBmaWxsPSIjM2M1YjcwIj7kv53nlZnml6fniYjmnKzlkozmnKzmnLrphY3nva48L3RleHQ+CjxwYXRoIGQ9Ik0yNzAgODUgSDMzNCIgc3Ryb2tlPSIjMjc2MTVmIiBzdHJva2Utd2lkdGg9IjIiIGZpbGw9Im5vbmUiIG1hcmtlci1lbmQ9InVybCgjYTApIi8+CjxwYXRoIGQ9Ik01ODUgODUgSDY0OSIgc3Ryb2tlPSIjMjc2MTVmIiBzdHJva2Utd2lkdGg9IjIiIGZpbGw9Im5vbmUiIG1hcmtlci1lbmQ9InVybCgjYTApIi8+Cjx0ZXh0IHg9IjMwMyIgeT0iNzQiIHRleHQtYW5jaG9yPSJtaWRkbGUiIGZvbnQtc2l6ZT0iMTUiIGZvbnQtd2VpZ2h0PSI3MDAiIGZpbGw9IiMwNTZhNjAiPumalOemuzwvdGV4dD4KPHRleHQgeD0iNjE4IiB5PSI3NCIgdGV4dC1hbmNob3I9Im1pZGRsZSIgZm9udC1zaXplPSIxNSIgZm9udC13ZWlnaHQ9IjcwMCIgZmlsbD0iIzA1NmE2MCI+6YCa6L+HPC90ZXh0Pgo8cGF0aCBkPSJNNzc1IDEyMSBWMjAxIiBzdHJva2U9IiMyNzYxNWYiIHN0cm9rZS13aWR0aD0iMiIgZmlsbD0ibm9uZSIgbWFya2VyLWVuZD0idXJsKCNhMCkiLz4KPHRleHQgeD0iODEwIiB5PSIxNjciIHRleHQtYW5jaG9yPSJtaWRkbGUiIGZvbnQtc2l6ZT0iMTUiIGZvbnQtd2VpZ2h0PSI3MDAiIGZpbGw9IiMwNTZhNjAiPuWIh+aNouWQjjwvdGV4dD4KPHJlY3QgeD0iNjUwIiB5PSIyMDIiIHdpZHRoPSIyNTAiIGhlaWdodD0iNzIiIHJ4PSI5IiBmaWxsPSIjZmZmZmZmIiBzdHJva2U9IiM5NGI5YmMiIHN0cm9rZS13aWR0aD0iMS4zNSIvPgo8dGV4dCB4PSI3NzUiIHk9IjIzMyIgdGV4dC1hbmNob3I9Im1pZGRsZSIgZm9udC1zaXplPSIxNyIgZm9udC13ZWlnaHQ9IjcwMCIgZmlsbD0iIzEzM2E0YSI+6L+Q6KGM56a757q/6Ieq5qOAPC90ZXh0Pgo8dGV4dCB4PSI3NzUiIHk9IjI1NiIgdGV4dC1hbmNob3I9Im1pZGRsZSIgZm9udC1zaXplPSIxNSIgZm9udC13ZWlnaHQ9IjQwMCIgZmlsbD0iIzNjNWI3MCI+5a6a5L2NIENMSSDCtyDmo4Dmn6XniYjmnKzkuI7og73lips8L3RleHQ+CjxwYXRoIGQ9Ik02NTAgMjM4IEg1ODYiIHN0cm9rZT0iIzI3NjE1ZiIgc3Ryb2tlLXdpZHRoPSIyIiBmaWxsPSJub25lIiBtYXJrZXItZW5kPSJ1cmwoI2EwKSIvPgo8dGV4dCB4PSI2MTgiIHk9IjIyNyIgdGV4dC1hbmNob3I9Im1pZGRsZSIgZm9udC1zaXplPSIxNSIgZm9udC13ZWlnaHQ9IjcwMCIgZmlsbD0iIzA1NmE2MCI+6YCa6L+HPC90ZXh0Pgo8cmVjdCB4PSIzMzUiIHk9IjIwMiIgd2lkdGg9IjI1MCIgaGVpZ2h0PSI3MiIgcng9IjkiIGZpbGw9IiNkZmYzZWQiIHN0cm9rZT0iIzYzYTk5ZiIgc3Ryb2tlLXdpZHRoPSIxLjM1Ii8+Cjx0ZXh0IHg9IjQ2MCIgeT0iMjMzIiB0ZXh0LWFuY2hvcj0ibWlkZGxlIiBmb250LXNpemU9IjE3IiBmb250LXdlaWdodD0iNzAwIiBmaWxsPSIjMDU2YTYwIj7lkK/nlKjmlrDniYjmnKw8L3RleHQ+Cjx0ZXh0IHg9IjQ2MCIgeT0iMjU2IiB0ZXh0LWFuY2hvcj0ibWlkZGxlIiBmb250LXNpemU9IjE1IiBmb250LXdlaWdodD0iNDAwIiBmaWxsPSIjM2M1YjcwIj7orrDlvZXlrp7pmYXniYjmnKzkuI7mnaXmupA8L3RleHQ+CjxyZWN0IHg9IjIwIiB5PSIyMDIiIHdpZHRoPSIyNTAiIGhlaWdodD0iNzIiIHJ4PSI5IiBmaWxsPSIjZmZmMGRiIiBzdHJva2U9IiNkY2E0NjQiIHN0cm9rZS13aWR0aD0iMS4zNSIvPgo8dGV4dCB4PSIxNDUiIHk9IjIzMyIgdGV4dC1hbmNob3I9Im1pZGRsZSIgZm9udC1zaXplPSIxNyIgZm9udC13ZWlnaHQ9IjcwMCIgZmlsbD0iIzkxNDYwNyI+5L+d55WZ5Y6f5YWl5Y+jPC90ZXh0Pgo8dGV4dCB4PSIxNDUiIHk9IjI1NiIgdGV4dC1hbmNob3I9Im1pZGRsZSIgZm9udC1zaXplPSIxNSIgZm9udC13ZWlnaHQ9IjQwMCIgZmlsbD0iIzkxNDYwNyI+6K+05piO5aSx6LSl546v6IqC5ZKM5oGi5aSN5pa55byPPC90ZXh0Pgo8cGF0aCBkPSJNNDYwIDEyMSBWMTYwIEgxNDUgVjIwMSIgc3Ryb2tlPSIjOWY1MTEzIiBzdHJva2Utd2lkdGg9IjIiIGZpbGw9Im5vbmUiIG1hcmtlci1lbmQ9InVybCgjYTEpIi8+Cjx0ZXh0IHg9IjI4NyIgeT0iMTUxIiB0ZXh0LWFuY2hvcj0ibWlkZGxlIiBmb250LXNpemU9IjE1IiBmb250LXdlaWdodD0iNzAwIiBmaWxsPSIjOTE0NjA3Ij7lh4blpIflpLHotKU8L3RleHQ+Cjx0ZXh0IHg9IjQ2MCIgeT0iMzA4IiB0ZXh0LWFuY2hvcj0ibWlkZGxlIiBmb250LXNpemU9IjE1LjUiIGZvbnQtd2VpZ2h0PSI0MDAiIGZpbGw9IiMzYzViNzAiPuWIh+aNouWQjuiHquajgOWksei0pe+8jOaBouWkjeWOn+WFpeWPo+OAguWuieijheWSjOiHquajgOS4jei/nuaOpeiuvuWkh+OAgjwvdGV4dD4KPC9nPjwvc3ZnPg==
