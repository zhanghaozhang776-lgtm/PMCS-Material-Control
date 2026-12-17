# PMCS 多项目物料预留管控平台 — 详细产品需求与技术规格说明书（PRD）

> **文档版本**：v2.0（最终生产基线 `c5433f9`）  
> **更新日期**：2026-12-17  
> **目标读者**：内部前端开发、后端开发、SAP RPA / Basis 工程师、测试与运维团队  
> **适用系统**：PMCS 主平台（FastAPI + SQLite WAL，`:8000`）+ 独立 SAP 自动领料助手（`:8010`）

---

## 1. 产品概述与系统总体架构

### 1.1 建设背景与产品定位

PMCS（**Project Material Control System，多项目物料预留管控平台**）面向装备研发与多项目并行生产场景，定位为 **SAP ERP 领料业务的前置配额管控中台与自动提单协同平台**。它在不改动 SAP 标准底层逻辑的前提下，实现：

1. **项目制库存隔离与防抢料**：基于物理库存、SAP 未过账卡单、平台在途锁库、项目优先级预留与在途到货归属，精确计算每个项目的实时可领上限。
2. **主数据编码权威治理**：以 `AI-Material Data` 为唯一权威编码映射源，彻底压制 SAP 侧历史垃圾内控码与错配风险。
3. **设计师极简领料闭环**：将原来需要切换多份 Excel 与 SAP 客户端的繁琐提单流程，收敛为「搜索/导入 → 实时校验 → 一键提单 → 审批后在线预览/出纸」的极简闭环。
4. **在途采购自动防截胡**：实时追踪采购在途（PO）状态变化，物料一入库即按项目自动锁库，防止被其他项目误领。
5. **可插拔的 SAP 自动化执行引擎**：通过标准化 HTTP 任务队列协议解耦主平台与执行端，支持**当前 GUI/UIA+OCR 混合执行方案**与**原生 SAP GUI Scripting API 方案**无缝切换。

### 1.2 系统总体架构与部署拓扑

```mermaid
flowchart TB
    subgraph Users["用户终端层（支持 50+ 并发浏览器访问）"]
        U1["研发设计师（DESIGNER）<br/>查库存 / 提领料单 / 查本人单 / 借调"]
        U2["专职领料打印员（can_print_all_permits=1）<br/>查全员已批单 / 导 PDF / 物理出纸"]
        U3["物料管理工程师（ADMIN / ENGINEER_ADMIN）<br/>预留调控 / 借调审批 / 字典与权限 / 监控"]
        U4["项目经理 / 采购 / 仓管（PM / BUYER / WAREHOUSE）<br/>看板 / 预留 / 卡单催办 / 留痕审计"]
    end

    subgraph Server["PMCS 主平台服务器（10.120.111.27:8000）"]
        FE["前端 SPA（Vanilla JS + CSS Tokens）<br/>core.js / views-ops.js / views-admin.js / app.js"]
        API["FastAPI 后端服务（server/main.py）<br/>同步线程池路由 + GZip + RBAC + 幂等防重"]
        ENGINE["核心业务引擎<br/>配额切分 allocate_project_stock<br/>权威映射 resolve_material_from_ai_master<br/>状态回写 approval_sync.py"]
        SYNC["数据导入与熔断器（importer.py）<br/>MD5 去重 + 80% 断崖熔断 + 在途入库自动锁"]
        DB[("SQLite WAL 数据库<br/>pmcs.db（14张核心表）<br/>WRITE_LOCK + busy_timeout=15s")]
        BAK["每日热备份 + 异地备份<br/>backup_service.py"]
    end

    subgraph DataSources["上游数据源目录（内网共享/定时抓取）"]
        DS1["《物料数据汇总.xlsx》<br/>AI-Material Data / SAP Inventory / SAP Picking"]
        DS2["《采购清单_*.xlsx》<br/>AF列在途 / 已入库 / 已取消"]
    end

    subgraph RobotPC["独立 SAP 自动化执行机（10.120.111.128:8010）"]
        RAPP["SAP 自动领料助手（sap_robot/robot_app.py）<br/>心跳保活 / 优先级调度 / 原子租约认领"]
        EXEC1["执行内核 方案一（当前生产）<br/>UIA + OCR + 标定点位（sap_rpa_worker.py）"]
        EXEC2["执行内核 方案二（演进推荐）<br/>SAP GUI Scripting COM API（win32com）"]
        SAPGUI["SAP GUI 800 生产系统<br/>事务码 ZMMD001（领料创建/查询/打印）"]
        P_PDF["虚拟打印机<br/>Microsoft Print to PDF（归档 PDF）"]
        P_HP["实体纸质打印机（USB001）<br/>HP LaserJet Pro M404-M405（手动出纸）"]
    end

    U1 & U2 & U3 & U4 -->|"HTTP / Bearer JWT"| FE
    FE -->|"REST API + GZip"| API
    API --> ENGINE --> DB
    DS1 & DS2 -->|"定时/手动扫描"| SYNC --> DB
    SYNC -->|"触发审批与过账回写"| ENGINE
    DB --> BAK

    RAPP <-->|"HTTP + X-RPA-Key 双向同步<br/>/api/robot-sync/*"| API
    RAPP --> EXEC1
    RAPP -.->|"配置切换（零改主平台）"| EXEC2
    EXEC1 & EXEC2 --> SAPGUI
    SAPGUI -->|"导出归档 PDF"| P_PDF
    P_PDF -->|"PDF 上传归档至主平台"| API
    RAPP -->|"仅手动点打印纸质单"| P_HP
```

### 1.3 核心代码目录结构（供研发快速定位）

| 目录 / 文件 | 核心职责 |
| --- | --- |
| `server/main.py` | FastAPI 路由入口、权限校验、配额算法 `allocate_project_stock`、批量提单两阶段校验、借调审批、机器人同步协议 |
| `server/database.py` | SQLite WAL 初始化、全局 `WRITE_LOCK`、`db_read/db_write` 上下文管理、14 张核心表 DDL 与平滑迁移 |
| `server/services/importer.py` | 《物料数据汇总》《采购清单》解析、AI-Material Data 唯一权威清洗、80% 断崖熔断、归零保护、异动预警、PO 在途入库自动锁 |
| `server/services/approval_sync.py` | 基于 `sap_picking_records` 快照的 4 级优先级状态回写（`[PMCS:FL...]` 反向认领 / 过账核销 / 删除关闭释放 / OA 拒绝释放） |
| `server/services/sap_template_gen.py` | 生成 SAP `ZMMD001` 标准上载 Excel（在抬头备注中注入 `[PMCS:FL...]` 唯一追踪标识） |
| `server/services/sap_rpa_worker.py` | 方案一 SAP GUI/UIA+OCR 执行内核、多登录弹窗处理、PDF 导出、打印机防冲突保护 |
| `sap_robot/robot_app.py` | 独立桌面端助手（`:8010`）、任务轮询与优先级防饥饿调度、Win32 硬件故障预检与实体打印 |
| `public/assets/core.js` | 全局状态管理、JWT 鉴权封装、通用弹窗/按钮防连点锁 `withButtonLock` |
| `public/assets/app.js` | 路由分发、权限控制、全局基础字典同步 `syncSapConfig()`、顶栏库位切换 |
| `public/assets/views-ops.js` | 物料库存详情、新建领料流程单弹窗、领料申请与提单、项目预留调控、SAP 领料与卡单、特批借调 |
| `public/assets/views-admin.js` | 数据导入与同步、账号与权限管理（含专职代打配置）、基础字典与热备份 |

---

## 2. 用户角色、权限矩阵与实时字典同步

### 2.1 角色与模块权限矩阵

系统支持 6 种内置角色，管理员可在「账号与权限管理 → 角色模块权限配置」中动态微调：

| 功能模块 | 模块标识 | ENGINEER_ADMIN / ADMIN | DESIGNER（研发设计师） | PM（项目经理） | BUYER（采购员） | WAREHOUSE（仓管员） |
| --- | --- | :---: | :---: | :---: | :---: | :---: |
| 概览看板 | `dashboard` | ✅ | ❌ | ✅ | ✅ | ✅ |
| 物料库存详情 | `inventory` | ✅ | ✅ | ✅ | ✅ | ✅ |
| 领料申请与提单 | `picking` | ✅ | ✅ | ✅ | ❌ | ✅ |
| 项目预留调控 | `reservations` | ✅ | ❌ | ✅ | ❌ | ❌ |
| SAP 领料与卡单 | `sap-picking` | ✅ | ✅ | ✅ | ✅ | ✅ |
| 未过账卡单待办 | `unposted` | ✅ | ❌ | ❌ | ✅ | ✅ |
| 特批借调审批 | `borrows` | ✅（可审批） | 申请入口在领料页 | ✅（查看/申请） | ❌ | ❌ |
| 领料留痕与预警 | `audit` | ✅ | ❌ | ❌ | ❌ | ✅ |
| SAP 自动监控 | `rpa-monitor` | ✅ | ❌ | ❌ | ❌ | ❌ |
| 数据导入与同步 | `sync` | ✅ | ❌ | ❌ | ❌ | ❌ |
| 账号与权限管理 | `users` | ✅ | ❌ | ❌ | ❌ | ❌ |
| 基础字典与热备份 | `backup` | ✅ | ❌ | ❌ | ❌ | ❌ |

### 2.2 数据隔离与「专职代打全员领料单」单人权限

研发团队在实际作业中存在**“设计师各自提单，但由指定专人统一打印全员领料单去仓库领料”**的场景。系统在 `sys_user` 表增加了单人独立开关 `can_print_all_permits`（默认 `0`）：

- **普通设计师（`can_print_all_permits = 0`）**：
  - 在「领料申请与提单」与「SAP 领料与卡单」中，仅可查看/导出/打印**本人提交的**领料单 PDF 与纸质单；跨人访问 PDF 或打印接口返回 `403`。
- **专职打印/领料员（`can_print_all_permits = 1`，任意非管理员账号均可按人开启）**：
  - 后端 `_effective_user_permissions()` 注入 `print_all_permits: True` 能力；
  - 可在「领料申请与提单」与「SAP 领料与卡单」中看到全员领料单，并对**状态为「批准」**的单据执行「查看 PDF / 按需拉取 PDF / 打印纸质单」；
  - **写操作严格隔离**：即使拥有全员代打权限，仍**严禁**作废、核销或推送他人的草稿领料单（`cancel` / `dispatch-sap` 仅限单据本人或管理员）。

### 2.3 基础字典跨角色实时同步机制

管理员在「基础字典与热备份」维护 **领料项目列表（`picking_projects`）**、**SAP 工厂列表（`plants`）** 和 **常用生产订单预设（`picking_orders`，绑定关联项目）**：

![管理员基础字典与热备份界面](./prd_images/02_admin_dictionary_and_backup.jpg)

**研发实现规范**：
- 后端 `GET /api/config` 对所有登录角色返回安全的公共字典字段（`picking_projects`、`picking_orders`、`plants`、`editable_movement_types`、`allow_edit_movement_type`）以及 `sap_defaults`、`reserved_projects`，**严禁向非管理员透出 `rpa_sync_key`、密码和服务器本地路径**。
- 前端 [public/assets/app.js](../public/assets/app.js#L285-L335) 封装 `PMCS.syncSapConfig()`：登录启动、`viewInventory()`、`viewPicking()` 以及每次点击「新建领料单」打开弹窗 `openPickingFlowModal()` 时均会实时拉取一次最新字典（约 5ms），确保管理员修改项目或预设订单后，**设计师无需退出登录或刷新页面即刻生效**。

---

## 3. 设计师作业流精简对比与痛点规避价值

### 3.1 传统旧流程 vs PMCS 新流程端到端对比

```mermaid
flowchart LR
    subgraph Old["传统手工领料流程（多端切换 · 盲领高风险 · 平均 15~30 分钟/单）"]
        O1["1. 手工翻查多份 Excel<br/>物料编码 / SAP 编码对照"]
        O2["2. 微信群问物料员/仓管<br/>确认某料是不是别项目预留"]
        O3["3. 手工填写 ZMMD001<br/>Excel 上载模板（易填错料号/工厂）"]
        O4["4. 亲自打开并登录 SAP<br/>常遇多人挤号/卡顿"]
        O5["5. 手工上载→建单→提交审批<br/>不知是否已有未过账卡单"]
        O6["6. 反复登录 SAP 刷新查审批<br/>审批后手工选打印机出纸/存PDF"]
        O1 --> O2 --> O3 --> O4 --> O5 --> O6
    end

    subgraph New["PMCS 平台领料流程（全 Web 一站式 · 实时防错 · 平均 1~2 分钟/单）"]
        N1["1. 浏览器查实时可领配额<br/>系统已扣减卡单与他项预留"]
        N2["2. 勾选物料或导入模板<br/>自动带出项目/工厂/订单/SAP码"]
        N3["3. 点击提交并执行 SAP<br/>系统自动校验+排队+后台自动建单"]
        N4["4. Excel 快照自动回写审批<br/>批准后一键预览 PDF 或远程出纸"]
        N1 --> N2 --> N3 --> N4
    end
```

### 3.2 设计师精简步骤明细对照表

| 作业环节 | 传统旧流程（设计师亲历步骤） | PMCS 新流程（精简后动作） | 效率与质量提升 |
| --- | --- | --- | --- |
| **1. 查料号与编码映射** | 手工打开《AI-Material Data》查内控编码对应 MDM/SAP 编码，极易抄错或混用 SAP 垃圾内控码 | 平台内输入内控码/名称/规格联想即选，**后台自动以 AI-Material Data 权威映射转换 SAP 编码** | 消除 100% 人工查表与料号错配 |
| **2. 查库存与项目预留** | 看 SAP 库存表无法分辨哪些是其他项目预留、哪些已被在途未过账领料单占用，需人工群内确认 | 列表与弹窗直接展示 `SAP现货 / 未过账占用 / 平台冻结 / 净现货 / 本项目可领上限` | **从 5~10 分钟沟通降为 0 秒可见** |
| **3. 填写单头信息** | 每次手填工厂、库位、移动类型、生产订单号，容易填错项目对应订单 | 管理员维护基础字典后，选定项目自动带出工厂与预设订单号（如选 `HB` 自动带 `100110895`，切 `FB` 自动切 `100097593`） | 减少 80% 重复输入与填错单头概率 |
| **4. 组装 SAP 上载模板** | 手工编辑 16 列 SAP 模板，格式、小数位、特殊库存必填项全靠人工记忆 | 页面支持单行点选 + 多行凑单 + Excel 批量导入预检，后台自动按 SAP 规范生成模板并注入 `[PMCS:FL...]` 标识 | 零格式错误，支持单行/多行合并提单 |
| **5. 登录 SAP 操作 ZMMD001** | 本机需装 SAP 客户端，手工登录、上载、点创建、点提交审批；遇到卡顿易误点两次导致重复建单 | **设计师完全免装/免登 SAP**：一键入队，独立执行机自动按本人 SAP 凭证登录并严格单次执行 | 设计师彻底脱离 SAP 繁琐 GUI 操作 |
| **6. 跨项目借料协调** | 线下口头借料、事后扯皮，账面预留与实际发料脱节 | 可领为 0 且他项有预留时，弹窗直接点击「从他项目借调」，管理员线上审批后原子划转配额 | 借调全程留痕，账实一致 |
| **7. 追踪审批与打印单据** | 反复登 SAP 查 OA 审批是否通过，批准后手工切换虚拟/实体打印机 | 定时快照自动回写审批状态；审批「批准」后直接在线预览 PDF，或由设计师/专职打印员一键远程驱动实体打印机出纸 | 单据流转透明，专人代打零障碍 |

### 3.3 系统规避的 8 大现流程核心痛点

| 序号 | 现流程核心痛点 | PMCS 架构级规避方案 |
| :---: | --- | --- |
| **1** | **项目间无序抢料 / 挪用专料** | 事前采用「到货归属优先 + 优先级瀑布切分」硬性拦截超领；确需借用必须走线上特批借调审批并原子划转 |
| **2** | **SAP 未过账卡单导致重复领料与建单报错** | 自动解析 `SAP Picking` 识别无过账 `X` 标识的活跃卡单，将其数量从可领净现货中实时扣除；提单时弹出红色警示并强制人工勾选复核确认 |
| **3** | **SAP 存在垃圾内控码导致编码错配** | 确立 `AI-Material Data` 为唯一权威主数据，压制 SAP 库存表与采购表中的垃圾编码；无权威映射的物料禁止入库提单 |
| **4** | **SAP 卡顿/报错后误重试引发双倍领料单** | 4 层防重闭环：`client_request_id` 幂等键 + 5 分钟相同明细 `DUPLICATE_SUBMIT` 拦截 + 点击建单前锁定 `creation_attempted=1` 失败转 `MANUAL_VERIFY` + `[PMCS:FL...]` 抬头备注反向认领 |
| **5** | **采购刚到货即被其他项目截胡** | 采购清单导入时按 `(oa_no, sap_code, project_code)` 细粒度识别 AF 列新入库增量，自动写入对应项目预留并赋予最高「到货归属优先级」 |
| **6** | **OA 审批拒绝/SAP 删除后锁单不释放导致假缺料** | `approval_sync.py` 每次数据同步自动将 SAP 已过账（按实发 `posted_qty` 核减预留）、已删除、已关闭、OA 拒绝的单据自动终结并释放锁定配额；草稿单超 24 小时自动过期释放 |
| **7** | **PDF 虚拟打印与实体纸质打印机冲突错打** | 关闭 Windows 默认打印机自动漂移（`LegacyDefaultPrinterMode`），导出 PDF 前强锁 `Microsoft Print to PDF`；实体打印走独立手动触发通道，出纸前做 Win32 硬件状态预检，打完即刻复位默认打印机 |
| **8** | **多终端同账号登录 SAP 互相踢退** | 机器人登录后持续监测「多次登录许可信息」弹窗，强制精确选中第 2 项「继续此登录，但是不结束系统中的其他任何登录」，绝不踢掉其他终端 |

---

## 4. 【核心重点】项目制库存领料逻辑（前后端全链路拆解）

> 本章节为内部研发核心参考规范，严格对应 [server/main.py](../server/main.py#L493-L660) 与 [public/assets/views-ops.js](../public/assets/views-ops.js#L420-L1150) 的最终代码实现。

### 4.1 物料编码与 SAP 编码唯一权威映射机制

在装备研发体系中，设计端使用**内控物料编码（`design_code`）**，而外购件/标准件在 SAP 中使用 **MDM 编码（`mdm_code`）**，加工件/自制件在 SAP 中直接使用内控编码。历史 SAP 库存表与采购表中存在大量脏数据/旧内控码。

1. **权威归一规则（导入期，[importer.py:L114-L141](../server/services/importer.py#L114-L141)）**：
   - 仅以《物料数据汇总.xlsx》中的 `AI-Material Data` 工作表作为 `mdm_material_map` 唯一真相源：
     $$\text{sap\_code} = \begin{cases} \text{mdm\_code}, & \text{if } \text{mdm\_code} \neq \varnothing \\ \text{design\_code}, & \text{otherwise} \end{cases}$$
   - **编码升级自愈**：若某物料原先无 MDM 码（旧记录 `sap_code = design_code`），后续补齐正式 MDM 码后，导入器自动删除旧兜底行，防止同料双轨。
   - **过期脏行清理**：每次全量导入 `AI-Material Data` 后，通过临时表比对清理已被主数据删除的过期映射行。
   - **下游压制**：导入 `SAP Inventory` 与 `采购清单` 时，强制使用 `mdm_material_map` 覆盖 SAP 侧可能存在的错误内控码。
2. **运行时三级解析（[resolve_material_from_ai_master](../server/main.py#L547-L576)）**：
   - 顺序匹配：① `mdm_material_map.sap_code`（优先带正式 `mdm_code` 行） → ② `mdm_material_map.mdm_code` → ③ `UPPER(TRIM(design_code))`（优先带正式 `mdm_code` 行）。
   - **强约束**：任何未在 `AI-Material Data` 命中有效映射的料号，在联想搜索中被隐藏，在批量提单/Excel 导入时**直接拦截拒绝**，严禁绕过主数据直接用裸 SAP 码提单。

### 4.2 四层库存计算公式与「防双扣」真相源切换

对任意 `(sap_code, storage_loc)`，系统在 [compute_material_quota](../server/main.py#L578-L656) 中实时计算四层数量：

1. **SAP 物理库存（`sap_qty`）**：取自 `sap_stock_snapshot` 最新快照（按 `sap_code + storage_loc` 汇总非限制使用库存）。
2. **SAP 未过账活跃卡单占用（`unposted_qty`）**：取自 `sap_picking_records` 中 `is_unposted_active = 1` 的领料数量之和。判定条件：
   $$\text{is\_unposted\_active} = 1 \iff (\text{posted\_flag} \neq \text{'X'}) \land (\text{deleted\_flag} \neq \text{'X'}) \land (\text{closed\_flag} \neq \text{'X'}) \land (\text{'拒绝'} \notin \text{approval\_status})$$
3. **平台在途锁库占用（`locked_qty`）**：取自 `issue_permit` 中满足 [_active_permit_lock_sql](../server/main.py#L527-L544) 的 `req_qty` 之和。

> [!IMPORTANT]
> **防双重扣减核心设计（单真相源自动交接）**  
> 一旦某条 PMCS 领料单已在 SAP 建单成功拿到 `sap_pick_no`，并且下一次《物料数据汇总.xlsx》已把该 `sap_pick_no` 同步进 `sap_picking_records`，`_active_permit_lock_sql` 中的 `NOT (sap_pick_no != '' AND EXISTS (SELECT 1 FROM sap_picking_records WHERE pick_no = sap_pick_no))` 会**自动停止在平台侧计入 `locked_qty`**，将占锁真相源无缝交接给 SAP 侧的 `is_unposted_active`！彻底杜绝同一笔领料单在平台和 SAP 侧被扣两次库存。

4. **全库可分配净现货（`available_physical`）**：
   $$\text{available\_physical} = \max\Big(0,\; \text{sap\_qty} - \text{locked\_qty} - \text{unposted\_qty}\Big)$$

### 4.3 两步法多项目配额切分算法（`allocate_project_stock`）

拿到全库净现货 `available_physical` 后，系统如何决定每个项目（如 `HB`、`FB`）到底能领多少？核心算法位于 [allocate_project_stock](../server/main.py#L493-L524)，采用**「Step 1 到货归属刚性优先 + Step 2 优先级瀑布切分」**：

```mermaid
flowchart TD
    S0["输入：净现货 rem_phys = max(0, sap_qty - locked_qty - unposted_qty)<br/>及有效项目预留列表 reservations（remaining_qty > 0）"]
    S1["按 (priority ASC, project_code ASC) 排序"]
    S2["Step 1：到货归属刚性优先分配<br/>遍历各项目，取 arr_q = min(remaining_qty, arrived_locked_qty)"]
    S3{"arr_q > 0 且 rem_phys > 0 ?"}
    S4["give = min(rem_phys, arr_q)<br/>alloc[proj] += give<br/>rem_phys -= give"]
    S5["Step 2：无归属现货按优先级瀑布分配<br/>再次按 (priority ASC, project_code ASC) 遍历"]
    S6["计算本项目尚缺预留<br/>need = max(0, remaining_qty - alloc[proj])"]
    S7{"need > 0 且 rem_phys > 0 ?"}
    S8["give = min(rem_phys, need)<br/>alloc[proj] += give<br/>rem_phys -= give"]
    S9["输出：各项目专属实分 alloc[proj]<br/>剩余即为公共池 free_pool = rem_phys"]
    S10["目标项目 P 的最终可领上限：<br/>max_for_project(P) = alloc[P] + free_pool"]

    S0 --> S1 --> S2 --> S3
    S3 -->|"是"| S4 --> S5
    S3 -->|"否"| S5
    S5 --> S6 --> S7
    S7 -->|"是"| S8 --> S9
    S7 -->|"否"| S9
    S9 --> S10
```

#### 完整数值演算示例（研发必读）

假设物料 `0766-60200-003-P01` 在 `1001` 仓的情况如下：
- SAP 物理库存 `sap_qty = 100`，未过账卡单 `unposted_qty = 10`，平台未同步草稿锁 `locked_qty = 5`
- **净现货**：`available_physical = 100 - 10 - 5 = 85`
- 项目预留池配置了 2 条有效预留：
  - **项目 `HB`**（优先级 `priority = 1`）：`remaining_qty = 50`，其中采购刚到货锁定 `arrived_locked_qty = 10`
  - **项目 `FB`**（优先级 `priority = 2`）：`remaining_qty = 60`，其中采购刚到货锁定 `arrived_locked_qty = 30`

**执行两步切分**：
1. **Step 1（到货归属优先）**：
   - 先保 `HB` 到货 `10`：`alloc[HB] = 10`，剩余 `rem_phys = 85 - 10 = 75`；
   - 再保 `FB` 到货 `30`：`alloc[FB] = 30`，剩余 `rem_phys = 75 - 30 = 45`。（即使 `FB` 优先级低于 `HB`，`FB` 自己刚到货的 30 个也绝不被 `HB` 抢走！）
2. **Step 2（无归属现货优先级瀑布分配）**：
   - 优先级 1 的 `HB` 尚缺 `50 - 10 = 40`：从 `rem_phys = 45` 分走 `40` → `alloc[HB] = 50`，剩余 `rem_phys = 5`；
   - 优先级 2 的 `FB` 尚缺 `60 - 30 = 30`：从 `rem_phys = 5` 分走 `5` → `alloc[FB] = 35`，剩余 `rem_phys = 0`；
3. **最终配额输出**：
   - 公共池 `free_pool = 0`；
   - `HB` 设计师打开界面，最多可领 `max_for_project(HB) = 50 + 0 = 50`；
   - `FB` 设计师打开界面，最多可领 `max_for_project(FB) = 35 + 0 = 35`；
   - 第三项目 `XC`（无预留）设计师打开界面，可领 `max_for_project(XC) = 0 + 0 = 0`，界面自动提示 `他项预留 110` 并亮出「从他项目借调」按钮！

### 4.4 前端项目制库存查询与领料提单交互逻辑

![物料库存详情与新建领料流程单界面](./prd_images/01_inventory_and_new_picking_modal.jpg)

#### ① 物料库存详情（`viewInventory`，[views-ops.js:L1089-L1480](../public/assets/views-ops.js#L1089-L1480)）
- **项目筛选下拉框严格收敛**：下拉选项只列出「项目预留调控」中当前存在有效预留（`remaining_qty > 0`）的项目（来源 `state.reservedProjects`）；选中某项目后，接口 `GET /api/materials/search?project_code=XX` 仅筛选该项目有预留的物料，并逐行回算该项目的 `本项目可领` 配额。
- **多维组合筛选**：支持关键字（内控编码/SAP 码/物料名称/规格）、零部件类型（标准件/外购件/外协件/加工件）、仅看有库存、有在途、有预留、有卡单，以及前端表头列筛选。
- **单行直达领料**：点击行内「领料」按钮，直接带着当前行物料、当前库位、当前选中项目打开「新建领料流程单」弹窗。

#### ② 新建领料流程单弹窗（`openPickingFlowModal`，[views-ops.js:L420-L1080](../public/assets/views-ops.js#L420-L1080)）
前端按以下严格顺序驱动交互：

```mermaid
flowchart TD
    F1["点击「新建领料单」<br/>立即调用 PMCS.syncSapConfig() 实时拉取字典"]
    F2["初始化单头默认值：<br/>领用项目（HB/FB）→ 自动匹配预设订单号<br/>工厂 / 库位 / 移动类型"]
    F3["用户切换项目或订单号<br/>双向联动：切项目自动切订单，填预设订单自动切项目<br/>并并行调用 /detail 重算全部明细行配额"]
    F4["添加物料明细（双入口）：<br/>A. 联想搜索（仅查 AI-Material Data）<br/>B. 拖拽 Excel 模板调用 /batch-preview-excel 校验"]
    F5["前端实时计算与视觉防呆：<br/>1. 按 sap_code 汇总同料号多行累计数量 cumQty<br/>2. 超出 max_for_project 立即标红并提示累计超上限<br/>3. max_for_project=0 且他项预留>0 亮出「特批借调」<br/>4. 存在未过账卡单自动展开红色确认横幅"]
    F6["点击提交按钮（withButtonLock 防连点）<br/>生成本次提交唯一 UUID：client_request_id"]
    F7{"用户选择提单模式"}
    F8["仅创建（暂不执行 SAP）<br/>auto_dispatch_sap=false<br/>后端生成 DRAFT 锁库草稿"]
    F9["提交并执行 SAP<br/>auto_dispatch_sap=true<br/>后端校验个人 SAP 凭证→生成 QUEUED 并入 RPA 队列"]
    F10{"后端返回状态"}
    F11["200 OK：关闭弹窗、刷新列表并提示流程号 FL..."]
    F12["409 DUPLICATE_SUBMIT：<br/>弹窗警示 5 分钟内存在完全一致未终结单据<br/>需人工核实后才可二次确认提交"]
    F13["400 配额/单位/映射校验失败：<br/>Toast 精准展示行号与缺口原因，阻断入库"]

    F1 --> F2 --> F3 --> F4 --> F5 --> F6 --> F7
    F7 --> F8 --> F10
    F7 --> F9 --> F10
    F10 -->|"成功"| F11
    F10 -->|"防重拦截"| F12
    F10 -->|"业务拦截"| F13
```

![领料申请与提单列表界面](./prd_images/08_picking_flow_list.png)

### 4.5 后端两阶段原子校验与防重提单（`POST /api/permits/batch-apply`）

为防止 50 人并发抢料、同批多行超领或网络抖动导致的重复提交，后端在单个 `db_write()` 独占事务（`BEGIN IMMEDIATE`）内执行严格的两阶段校验（[server/main.py:L2805-L2954](../server/main.py#L2805-L2954)）：

1. **第 0 关：请求幂等校验（`client_request_id`）**：同一用户携带相同 `client_request_id` 重试时，直接返回已创建的原流程单号（`idempotent_hit: true`），绝不重复建单。
2. **第 1 关：Pass 1 全量内存试算**：
   - 校验每行 SAP 必填项（特殊库存 `B→客户`、`E→销售订单+行项目`、`Q→WBS`）；
   - 校验权威主数据映射（无 `AI-Material Data` 映射直接拒绝）；
   - **单位精度校验（`_validate_qty_by_unit`）**：整数型单位（个/件/套/支/根/台/把等）严禁输入小数；连续型单位（m/kg/L 等）最多保留 3 位小数（严格对齐 SAP `MENGE DEC(13,3)` 字段，防止四舍五入截断）；
   - **同批同料号防瀑布漂移累计扣减**：在内存中维护 `rem_own_by_proj[(sap, loc, proj)]` 和 `rem_free_by_mat[(sap, loc)]`，每行先扣本项目实分、再扣公共池，彻底解决「同单两行或跨项目同批写库时前一行导致后一行瀑布漂移误拒或超领」的问题；
   - **5 分钟相同明细防重拦截**：计算 `(project_code, order_no, sap_code, storage_loc, req_qty)` 签名，若本人 5 分钟内已有完全一致且未作废/未终结的流程单，返回 `409 DUPLICATE_SUBMIT`；
   - **卡单未确认拦截**：任一行存在 `is_unposted_active = 1` 且 `unposted_warning_ack = false`，返回 `409 BATCH_UNPOSTED_SAP_PICKING`。
3. **第 2 关：Pass 2 原子落库与入队**：
   - 分配全局唯一流程号（如 `FL202612170001`），全部明细行写入 `issue_permit` 与不可篡改的 `issue_audit_trail` 留痕快照（记录提交瞬间的物理库存、本项预留、他项预留、公共池、卡单警示）；
   - 若 `auto_dispatch_sap = true`，强制校验申请人已绑定个人 SAP 凭证，并在 `sap_rpa_queue` 插入一条 `CREATE_PICK` 任务。
4. **草稿二次推单复检（`POST /api/permits/batch/{batch_id}/dispatch-sap`）**：
   - 将 `DRAFT` 草稿推入 SAP 前，系统重新调用 `allocate_project_stock()` 排除本单自身锁量后复检当前净现货与他项目预留，若存放期间发生盘亏、过期（超 `permit_expire_hours=24h`）或预留上调，立即阻断推单。

### 4.6 跨项目特批借调原子划转闭环

当设计师在 A 项目申请某物料时，若 `max_for_project <= 0` 且其他项目 B 持有预留（`other_reserved > 0`）：
1. 设计师在领料弹窗直接点击「从他项目借调」，选择借出方项目 B、填写借调数量、原因与补货 PO 号，调用 `POST /api/borrows/apply` 生成 `PENDING` 借调单。
2. 管理员在「特批借调审批」页点击「批准」，后端在单事务（[review_borrow](../server/main.py#L5294-L5379)）内原子执行：
   - 校验借出方 B 当前 `remaining_qty >= req_qty`；
   - 从 B 扣减 `target_qty`、`remaining_qty` 及同比例的 `arrived_locked_qty`（`arr_transfer = min(from_arr, transfer)`）；
   - **同步等量划拨写入**借入方 A 的 `project_reservation`（含 `arrived_locked_qty`），双方各写一条 `reservation_change_log`（`特批借出` / `特批借入`）。
   - **设计亮点**：不走“先释放回公共池再让 A 去领”的危险路径，而是直接原子划转至 A 的预留行，100% 杜绝审批通过瞬间被第三项目 C 抢料！

### 4.7 领料单全生命周期状态机与自动核销/释放

```mermaid
stateDiagram-v2
    [*] --> DRAFT: 仅创建（暂不执行SAP）<br/>锁定配额 · 24h有效期
    [*] --> QUEUED: 提交并执行SAP<br/>锁定配额 · 入RPA队列
    DRAFT --> QUEUED: 手动点击「执行SAP领料」<br/>二次配额与预留复检通过
    DRAFT --> CANCELLED: 申请人/管理员作废释放
    DRAFT --> EXPIRED: 超过 permit_expire_hours(24h) 自动过期释放

    QUEUED --> RUNNING: 独立助手原子认领（CLAIMED租约）
    QUEUED --> CANCELLED: 尚未开始执行前作废

    RUNNING --> WAIT_APPROVAL: SAP建单+提交审批成功<br/>拿到 L... 领料单号
    RUNNING --> FAILED: 建单前失败（登录/上载异常）<br/>creation_attempted=0 允许安全重试
    RUNNING --> MANUAL_VERIFY: 已点击「创建领料单」后超时/断网<br/>creation_attempted=1 严禁盲目重试！

    FAILED --> QUEUED: 修复后重试
    FAILED --> CANCELLED: 人工取消释放

    MANUAL_VERIFY --> WAIT_APPROVAL: Excel快照通过 [PMCS:FL...] 反向认领真实单号<br/>或人工核实补录
    MANUAL_VERIFY --> CANCELLED: 人工确认SAP未建单后释放

    WAIT_APPROVAL --> WAIT_APPROVAL: Excel同步审批「批准」<br/>→ 标记「待打印PDF」可查看/打印
    WAIT_APPROVAL --> SUCCESS: Excel同步 posted_flag='X'<br/>按实发 posted_qty 自动核减项目预留
    WAIT_APPROVAL --> CANCELLED: Excel同步 OA「拒绝」或 SAP「已删除/已关闭」<br/>自动释放锁单与队列

    SUCCESS --> [*]
    CANCELLED --> [*]
    EXPIRED --> [*]
```

---

## 5. 【核心重点】在途采购入库与自动防抢锁库逻辑

> 对应实现：[server/services/importer.py](../server/services/importer.py#L453-L673) 与 [L283-L412](../server/services/importer.py#L283-L412)。

### 5.1 业务痛点与设计目标

在多项目并行环境下，项目 B 采购的专料刚到货入库、SAP 库存数字刚跳涨时，如果系统没有自动将其划入项目 B 的预留池，这部分刚入库的物料就会暂时落入公共池，极易在物料员还没来得及手工建预留的窗口期内被项目 A 领走。  
PMCS 通过**定时比对《采购清单_*.xlsx》AF 列（SAP 入库状态）的细粒度变化**，实现**“在途入库即刻自动锁库”**。

### 5.2 在途导入与到货自动锁库全链路流程图

```mermaid
flowchart TD
    P0["读取最新《采购清单_*.xlsx》<br/>先做 MD5 去重（force=True 可跳过MD5）"]
    P1["加载 AI-Material Data 权威映射表 dmap<br/>（UPPER(design_code) → sap_code）"]
    P2["逐行解析采购清单，读取第 32 列 AF（索引31 / SAP入库）"]
    P3{"判断 AF 列状态"}
    P4["AF == '已取消'<br/>直接剔除并计数 excluded_cancelled"]
    P5["编码权威纠偏：<br/>sap_code = dmap[内控料号] || SAP料号 || 内控料号<br/>项目码统一 UPPER() 归一化"]
    P6{"AF == '已入库' ?"}
    P7["剔除在途表，同时按细粒度键<br/>(oa_no, sap_code, project_code)<br/>累加至本次已入库字典 received_by_oa"]
    P8["有效在途行<br/>写入待导入列表 po_rows"]

    P9["进入 db_write() 原子事务"]
    P10["断崖熔断校验：原在途 >= 50 且跌落 > 80% 立即拦截"]
    P11["快照上一期有效在途 prev_open_by_oa<br/>按 (oa_no, sap_code, project_code) 聚合"]
    P12["全量替换 sap_po_open 表"]
    P13{"开启 auto_lock_po_arrival<br/>且存在 prev_open_by_oa 与 received_by_oa ?"}
    P14["查 po_arrival_lock_log 历史已锁记录<br/>构造幂等去重集 already_locked_oas"]
    P15["逐条计算真实新入库增量：<br/>若 (oa, sap, proj) 未曾锁定过：<br/>dropped = prev_open - new_open<br/>inc = min(dropped, received_qty)"]
    P16{"inc > 0 ?"}
    P17["按 (sap_code, project_code) 汇总 newly_arrived"]
    P18{"project_reservation 中<br/>该项目是否已有预留行 ?"}
    P19["更新已有行：<br/>arrived_locked_qty += newly_arrived<br/>remaining_qty = max(old_rem, new_arr)<br/>lock_source = MERGED（原手工）或 AUTO_PO_ARRIVAL"]
    P20["新建自动预留行：<br/>target = rem = arrived_locked = newly_arrived<br/>lock_source = 'AUTO_PO_ARRIVAL', priority = 2<br/>库位优先取该料现货最大仓，兜底默认仓 1001"]
    P21["写双审计日志：<br/>1. po_arrival_lock_log（记录 oa_nos 供下次去重）<br/>2. reservation_change_log（动作：在途入库自动锁）"]

    P0 --> P1 --> P2 --> P3
    P3 -->|"已取消"| P4
    P3 -->|"其他"| P5 --> P6
    P6 -->|"是"| P7 --> P9
    P6 -->|"否（在途）"| P8 --> P9
    P9 --> P10 --> P11 --> P12 --> P13
    P13 -->|"是"| P14 --> P15 --> P16
    P16 -->|"是"| P17 --> P18
    P18 -->|"有"| P19 --> P21
    P18 -->|"无"| P20 --> P21
```

### 5.3 三大关键防坑工程细节（研发务必理解）

1. **为什么按 `(oa_no, sap_code, project_code)` 细粒度比对，而不是按 `(sap_code, project_code)` 总量相减？**
   - 场景：某料号项目 `HB` 原有 OA-001 在途 10 件；今天 OA-001 入库 10 件（AF 变为「已入库」），同时 `HB` 又新下了一笔 OA-002 在途 10 件。
   - 若按总量相减：`prev_total(10) - new_total(10) = 0`，系统会误以为没到货而**漏锁**！
   - 改为按 `(oa_no, sap_code, project_code)` 细粒度追踪后，OA-001 的 `dropped = 10 - 0 = 10`，`rec_q = 10`，精准识别出 `inc = 10` 并立即自动锁库！
2. **如何防止同一份或修订后的采购清单反复导入导致锁库翻倍？**
   - 每次自动锁库都会把对应的 `oa_no` 写入 `po_arrival_lock_log.oa_nos`；下次导入前先加载 `already_locked_oas` 集合，只要 `(oa_no, sap_code, project_code)` 已被锁过，直接跳过，确保严格幂等。
3. **自动锁库与手工预留如何共存、过账后如何自动释放？**
   - 若项目原本已手工建了预留 `remaining_qty = 20`，本次新到货 `10` 件，更新公式为 `new_arr = before_arr + 10`，`new_rem = max(before_rem, new_arr)`（即不重复虚增总需求，而是把这 10 件提升为最高优先级的 `arrived_locked_qty`）。
   - 当后续该项目的领料单在 SAP 过账（`posted_flag = 'X'`）后，[approval_sync.py:L298-L306](../server/services/approval_sync.py#L298-L306) 会同步扣减 `remaining_qty` 与 `arrived_locked_qty`（按 SAP 实际过账数 `posted_qty`），形成「在途 → 到货锁库 → 专属领料 → 过账核减」完整闭环。

### 5.4 库存快照归零保护与非正常减量异动预警

每次导入《物料数据汇总.xlsx》的 `SAP Inventory` 时，系统同步执行两项数据一致性保护（[importer.py:L290-L410](../server/services/importer.py#L290-L410)）：
- **库存清零保护**：上次快照 `sap_qty > 0` 但本次 SAP 导出中已消失的料号（SAP 零库存通常不导出行），系统将其 `sap_qty` 显式归零，彻底消灭“幽灵假库存”。
- **线下绕过平台偷领预警（`stock_variance_alert`）**：
  $$\text{explained} = \max\Big(\text{平台自上次同步后已核销发料量},\; \text{同批次 SAP Picking 过账发料量}\Big)$$
  $$\text{unexplained\_drop} = (\text{prev\_qty} - \text{explained}) - \text{curr\_qty}$$
  当 `unexplained_drop > 0.0001` 时自动写入 `stock_variance_alert`（待处理红点预警），供物料管理工程师核查线下盘亏或未经平台私领行为；同时用 SAP 侧已过账量对冲，大幅消除误报。

---

## 6. 【核心重点】SAP 自动化执行双方案架构与深度对比

### 6.1 解耦设计原则：执行层可插拔

PMCS 主平台（`:8000`）**不绑定具体的 SAP 驱动技术**。主平台通过以下标准协议对外暴露队列与回写接口：
- `POST /api/robot-sync/heartbeat`（执行端心跳与在线状态上报）
- `GET /api/robot-sync/pending-create`（原子认领待建单任务，置 `CLAIMED` 租约）
- `POST /api/robot-sync/report-progress`（上报 `creation_attempted`、单号 `L...`、成功/失败/转 `MANUAL_VERIFY`）
- `GET /api/robot-sync/pending-ondemand-pdf` & `POST /api/robot-sync/report-ondemand-pdf`（按需拉取 PDF 与二进制上传）
- `GET /api/robot-sync/pending-paper-print` & `POST /api/robot-sync/report-paper-print`（实体打印任务拉取与回报）

因此，**方案一（当前 GUI/OCR 生产方案）** 与 **方案二（SAP GUI Scripting API 方案）** 可共用 100% 相同的 PMCS 主平台接口与前端交互。

---

### 6.2 方案一（当前已落地生产）：独立桌面端 GUI + UIA + OCR 混合自动化方案

#### 适用背景
适用于 **SAP Basis 尚未在服务端开启 `sapgui/user_scripting`** 的标准生产环境。独立桌面端助手部署在专职自动化机器（`10.120.111.128:8010`），零入侵 SAP 后台，开箱即用。

![独立 SAP 自动领料助手控制台](./prd_images/04_sap_robot_desktop_console.jpg)

#### 完整执行时序图

```mermaid
sequenceDiagram
    autonumber
    participant User as 设计师 / 专职打印员
    participant PMCS as PMCS 主平台 (:8000)
    participant Robot as SAP 独立助手 (:8010)
    participant SAP as SAP GUI 800 (ZMMD001)
    participant Print as 打印子系统 (PDF / HP)

    Note over Robot,PMCS: 后台守护循环按优先级防饥饿调度：<br/>PAPER_PRINT > ONDEMAND_PDF > CREATE_PICK > POLL_PDF

    %% 1. 自动创建领料单
    User->>PMCS: 1. 提交领料流程单 FL...
    PMCS->>PMCS: Pass1/2 原子锁库 + 入队 sap_rpa_queue(QUEUED)
    Robot->>PMCS: GET /pending-create (X-RPA-Key)
    PMCS-->>Robot: 原子置 CLAIMED 租约 + 返回单据与加密凭证
    Robot->>SAP: 启动/切换本人 SAP 账号登录
    opt 弹出「多次登录许可信息」弹窗
        Robot->>SAP: 精准选中单选框2「继续此登录(不结束其他登录)」并确认
    end
    Robot->>SAP: 进入 ZMMD001 → 上载标准 Excel(含[PMCS:FL...])
    Robot->>PMCS: on_before_create 回调标记 creation_attempted=1
    Robot->>SAP: 单击「创建领料单」(仅1次，防卡死) → 单击「提交审批」
    SAP-->>Robot: 消息栏返回创建流程成功 + 领料单号 L...
    Robot->>PMCS: POST /report-progress (3次自动重试)<br/>成功→WAIT_APPROVAL；超时未知→MANUAL_VERIFY

    %% 2. 审批后按需导出 PDF 与物理出纸
    Note over PMCS: 定时抓取《物料数据汇总.xlsx》→ approval_sync 回写「批准」
    User->>PMCS: 2. 点击「查看/导出 PDF」或「打印纸质单」
    alt 按需导出归档 PDF（缓存未命中时）
        Robot->>PMCS: GET /pending-ondemand-pdf
        Robot->>Print: 关闭 LegacyDefaultPrinterMode + 设默认 Microsoft Print to PDF
        Robot->>SAP: ZMMD001 领料单查询 → 输入单号+工厂 → 执行(F8) → 全选 → 打印(LP01)
        Robot->>Print: Windows 打印框强校验选中 Microsoft Print to PDF → 存盘
        Robot->>PMCS: POST /report-ondemand-pdf 上传 PDF 归档
        PMCS-->>User: 浏览器内联弹窗直接预览 PDF
    else 手动打印实体纸质单
        Robot->>PMCS: GET /pending-paper-print + 下载归档 PDF
        Robot->>Print: Win32 GetPrinter 预检 HP 打印机状态(防脱机/缺纸/卡纸)
        Robot->>Print: 发送至 HP LaserJet Pro M404-M405 静默出纸 → 复位默认 PDF 打印机
        Robot->>PMCS: POST /report-paper-print 上报出纸结果
    end
```

#### 方案一核心生产画面与工程加固点

1. **多终端登录不互踢保护**：持续监听 `多次登录许可信息` 窗口，严格匹配文本选择第 2 项（排除「并结束」「终止」），杜绝踢退其他电脑的 SAP 会话。
   ![SAP 多次登录弹窗自动处理](./prd_images/05_sap_multi_logon_dialog.png)

2. **双轨打印机硬隔离（彻底解决 PDF 与纸质机打架）**：
   - SAP 内核层保持 `LP01` 输出设备不变；
   - Windows 打印弹窗层，导出归档 PDF 前强制关闭注册表 `LegacyDefaultPrinterMode` 并设定默认打印机为 `Microsoft Print to PDF`，弹窗内再次二次校验目标打印机名称（不匹配则主动中止绝不误打纸）；
   - 物理出纸走独立队列 `PAPER_PRINT`，**仅在用户手工点击「打印纸质单」后触发**，直接将已归档 PDF 送至 `HP LaserJet Pro M404-M405 [E2439B]` 出纸，并在 `finally` 中恢复默认打印机。

   ![SAP LP01 打印配置界面](./prd_images/06_sap_print_lp01_dialog.jpg)
   ![Windows 打印机双轨分流示意](./prd_images/07_windows_dual_printer_routing.jpg)
   ![PMCS SAP领料与卡单PDF及打印操作栏](./prd_images/03_sap_picking_and_pdf_list.png)

3. **方案一优势与局限**：
   - **优势**：无需 SAP Basis 审批开启任何后台参数，零入侵、立即可用、可视化可接管（支持人工悬浮 3 秒引导标定坐标）。
   - **局限**：依赖桌面前台解锁状态与固定分辨率；大表卡顿时需通过窗体标题/图像变化检测等待；OCR 识别偶发需依赖 `[PMCS:FL...]` 反向认领兜底；单机串行执行，吞吐上限约 `2~3 单/分钟`。

---

### 6.3 方案二（演进升级推荐）：原生 SAP GUI Scripting API 自动化方案

#### 适用前提（仅需 IT / Basis 一次性配置）
1. **SAP 服务端**：Basis 管理员进入事务码 `RZ11`，将参数 `sapgui/user_scripting` 设为 `TRUE`（若考虑安全合规，可同步开启 `sapgui/user_scripting_per_user = TRUE`，仅对 RPA 专用账号或设计师角色赋予 `S_SCR` 权限对象）。
2. **SAP GUI 客户端**：在执行机 SAP Logon 选项 → 辅助功能与脚本 → 脚本 → 勾选「启用脚本」，取消勾选「脚本连接到 SAP GUI 时通知我 / 脚本打开连接时通知我」。

#### 核心技术架构与执行时序图

```mermaid
sequenceDiagram
    autonumber
    participant Robot as SAP 助手调度器 (:8010)
    participant Adapter as SapScriptingAdapter (win32com)
    participant COM as SAPGUI Scripting Engine
    participant SAP as SAP 800 会话 (GuiSession)

    Robot->>Adapter: execute_create_pick(task, excel_path, sap_cred)
    Adapter->>COM: win32com.client.GetObject("SAPGUI").GetScriptingEngine
    Adapter->>SAP: 复用已有匹配账号会话，或 OpenConnection 登录
    opt 存在 wnd[1] 多登录弹窗
        Adapter->>SAP: findById("wnd[1]/usr/radMULTI_LOGON_OPT2").select()
        Adapter->>SAP: findById("wnd[1]/tbar[0]/btn[0]").press()
    end
    Adapter->>SAP: session.StartTransaction("ZMMD001")
    Note over Adapter,SAP: 精确读取 session.Busy 状态<br/>零盲等、彻底解决大表卡顿误操作
    Adapter->>SAP: findById(".../btnUpload").press() & 注入本地 Excel 路径
    Robot->>Robot: on_before_create 标记 creation_attempted=1
    Adapter->>SAP: 精确触发「领料单创建」按钮 ID（严格1次）
    Adapter->>SAP: while session.Busy: wait()
    Adapter->>SAP: 精确触发「提交审批」按钮 ID
    Adapter->>SAP: 直接读取 ALV Grid / sbar.Text 获取 100% 精确单号 L...
    Adapter-->>Robot: 返回 {ok: True, sap_pick_no: "L261217xxxx", msg: sbar.Text}
```

#### 核心代码实现蓝图（Python `pywin32` 参考）

```python
import time
import win32com.client
import pythoncom

class SapGuiScriptingAdapter:
    """方案二：基于原生 SAP GUI Scripting COM 对象模型的执行内核"""

    def _wait_ready(self, session, timeout_sec: float = 120.0) -> None:
        """原生事件态等待：只要 SAP 后台仍在处理，session.Busy 即为 True，绝不提前误点"""
        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            if not getattr(session, "Busy", False):
                return
            time.sleep(0.15)
        raise TimeoutError(f"SAP 事务响应超过 {timeout_sec}s")

    def _connect_or_login(self, system_name: str, client: str, user: str, pwd: str):
        pythoncom.CoInitialize()
        sap_gui_auto = win32com.client.GetObject("SAPGUI")
        app = sap_gui_auto.GetScriptingEngine
        # 优先复用同一账号已登录会话，避免反复登录开销
        for c_idx in range(app.Children.Count):
            conn = app.Children(c_idx)
            for s_idx in range(conn.Children.Count):
                sess = conn.Children(s_idx)
                if str(sess.Info.User or "").upper() == user.upper():
                    return sess
        conn = app.OpenConnection(system_name, True)
        sess = conn.Children(0)
        sess.findById("wnd[0]/usr/txtRSYST-MANDT").text = client
        sess.findById("wnd[0]/usr/txtRSYST-BNAME").text = user
        sess.findById("wnd[0]/usr/pwdRSYST-BCODE").text = pwd
        sess.findById("wnd[0]/usr/txtRSYST-LANGU").text = "ZH"
        sess.findById("wnd[0]").sendVKey(0)
        self._wait_ready(sess)
        # 精准处理多登录弹窗：绝不踢掉其他终端
        if sess.Children.Count > 1:
            try:
                sess.findById("wnd[1]/usr/radMULTI_LOGON_OPT2").select()
                sess.findById("wnd[1]/tbar[0]/btn[0]").press()
                self._wait_ready(sess)
            except Exception:
                pass
        return sess

    def create_picking_order(self, sess, excel_path: str, on_before_create=None) -> dict:
        sess.StartTransaction("ZMMD001")
        self._wait_ready(sess)
        # 1. 上载标准领料模板（控件 ID 由 SAP Script Recorder 一次性录制确定）
        #    sess.findById("wnd[0]/usr/btnUPLOAD").press() ...
        # 2. 点击「领料单创建」前回调主平台标记 creation_attempted=1
        if on_before_create:
            on_before_create()
        #    sess.findById("wnd[0]/tbar[1]/btn[CREATE]").press()
        self._wait_ready(sess, timeout_sec=180)
        # 3. 单击「提交审批」
        #    sess.findById("wnd[0]/tbar[1]/btn[SUBMIT]").press()
        self._wait_ready(sess, timeout_sec=180)
        # 4. 零 OCR 精准读取状态栏 / ALV 网格结果
        sbar = sess.findById("wnd[0]/sbar")
        return {
            "msg_type": sbar.MessageType,   # 'S' 成功 / 'E' 报错 / 'W' 警告
            "msg_text": sbar.Text,
            # 从 ALV 控件 (GuiGridView.GetCellValue(0, "PICK_NO")) 直接读取精确 L... 单号
        }
```

### 6.4 方案一 vs 方案二 12 维度对比矩阵

| 对比维度 | 方案一：GUI / UIA + OCR 混合（当前生产） | 方案二：SAP GUI Scripting API（演进推荐） |
| --- | --- | --- |
| **SAP 服务端前置要求** | **无**（零配置，立即可用） | 需 Basis 在 `RZ11` 开启 `sapgui/user_scripting=TRUE` |
| **元素定位方式** | UIA 控件树 + 坐标标定 + RapidOCR 文本匹配 | SAP 原生对象 ID（`wnd[0]/usr/...`），完全结构化 |
| **单据识别准确率** | ~98%（靠 `[PMCS:FL...]` 反向认领补足至 100%） | **100%**（直接读取 ALV 单元格与状态栏 `sbar.Text`） |
| **大表卡顿等待机制** | 轮询窗口响应/截屏变化 + 超时保护 | 原生精确检测 `session.Busy` 事件态，毫秒级衔接 |
| **单笔建单耗时** | 约 25 ~ 45 秒/单 | 约 **6 ~ 12 秒/单**（提速 3~4 倍） |
| **分辨率 / 缩放敏感度** | 敏感（换屏幕需重新标定方案） | **完全无关**（不依赖像素坐标） |
| **人工误碰鼠标/键盘干扰** | 存在干扰风险（需专机独立运行） | 几乎无干扰（可后台多 Session 运行） |
| **单机并发扩展能力** | 严格串行（1 个前台焦点） | 支持单机多 `GuiSession`（最多 6 个并行窗口） |
| **Windows 弹窗/打印交互** | 完整覆盖 SAP + Windows 文件/打印弹窗 | SAP 内核 100% 脚本化；Windows 打印弹窗复用方案一现成模块 |
| **报错归因粒度** | 依赖 OCR 截屏识别弹窗文本 | 直接获取 SAP 结构化 `sbar.MessageType / MessageId / Text` |
| **运维维护成本** | 中（SAP 改版或换屏需校准点位） | **极低**（仅当 ZMMD001 屏幕控件 ID 变更时调整） |
| **与 PMCS 主平台改造成本** | 已投产运行 | **零改造主平台**，仅在 `sap_robot` 内新增一个 Adapter 类 |

### 6.5 平滑演进与无损切换方案（Adapter 接口规范）

建议研发团队在 `sap_robot/` 中抽象统一执行器接口，通过 `robot_config.json` 中的 `"executor_engine": "uia_ocr" | "sap_scripting"` 一键灰度切换：

```python
class BaseSapExecutor:
    def create_pick(self, task: dict, excel_path: Path, on_before_create) -> dict: ...
    def export_pick_pdf(self, pick_no: str, plant: str, save_pdf_path: Path) -> dict: ...
    def print_paper_pdf(self, pdf_path: Path, printer_name: str, copies: int = 1) -> dict: ...
```

- **阶段 1（当前）**：继续使用已稳定验证的 `uia_ocr` 引擎支撑生产运行；
- **阶段 2（获得 Basis 授权后）**：用 SAP Script Recorder 在 `ZMMD001` 录制一次精确控件 ID，落地 `SapGuiScriptingAdapter`（Windows 打印存盘对话框直接复用现有 `_ensure_win_print_dialog_pdf`），在测试机验证 20 笔零失误后修改 `executor_engine = "sap_scripting"` 平滑切换，保留 `uia_ocr` 作为应急降级备选！

---

## 7. 数据库 ER 关系图与核心表结构

### 7.1 核心实体关系图（ER Diagram）

```mermaid
erDiagram
    sys_user ||--o{ issue_permit : "申请 (applicant_id)"
    sys_user ||--o{ sap_rpa_queue : "执行凭证 (user_id)"
    sys_user ||--o{ borrow_request : "借调申请 (applicant_id)"
    sys_user ||--o{ admin_audit_log : "管理审计 (actor_id)"

    mdm_material_map ||--o{ sap_stock_snapshot : "权威编码 (sap_code)"
    mdm_material_map ||--o{ sap_po_open : "在途采购 (sap_code)"
    mdm_material_map ||--o{ sap_picking_records : "SAP领料快照 (sap_code)"
    mdm_material_map ||--o{ project_reservation : "项目预留 (sap_code)"
    mdm_material_map ||--o{ issue_permit : "领料明细 (sap_code)"

    issue_permit ||--o{ sap_rpa_queue : "批次任务 (rpa_batch_id / batch_id)"
    issue_permit ||--o{ issue_audit_trail : "防篡改留痕 (permit_no)"

    project_reservation ||--o{ reservation_change_log : "配额变更明细"
    project_reservation ||--o{ po_arrival_lock_log : "在途入库自动锁记录"
    sap_stock_snapshot ||--o{ stock_variance_alert : "异常减量预警"

    mdm_material_map {
        TEXT sap_code PK "归一SAP码(优先MDM)"
        TEXT design_code "内控物料编码"
        TEXT mdm_code "正式MDM编码"
        TEXT material_name "物料名称"
        TEXT unit "计量单位"
        TEXT part_type "标准件/外购件/加工件"
        TEXT control_level "A强控/B弱控"
    }

    project_reservation {
        INT id PK
        TEXT project_code "项目代码(大写)"
        TEXT sap_code "SAP料号"
        TEXT storage_loc "库位(1001/1004/1010)"
        REAL target_qty "目标预留总量"
        REAL consumed_qty "已核销消耗量"
        REAL remaining_qty "剩余有效预留"
        REAL arrived_locked_qty "到货归属刚性锁定量"
        TEXT lock_source "MANUAL/AUTO_PO_ARRIVAL/MERGED"
        INT priority "优先级(1最高)"
    }

    issue_permit {
        TEXT permit_no PK "行放行单号"
        TEXT rpa_batch_id "流程单号(FL...)"
        TEXT project_code "领用项目"
        TEXT sap_code "SAP料号"
        REAL req_qty "领料数量"
        TEXT status "DRAFT/QUEUED/RUNNING/WAIT_APPROVAL/MANUAL_VERIFY/SUCCESS/CANCELLED/EXPIRED/FAILED"
        TEXT sap_pick_no "SAP返回领料单号(L...)"
        TEXT sap_approval_status "准备中/待打印PDF/批准/拒绝/已删除/已关闭"
        INT creation_attempted "防重标志:是否已点创建"
        TEXT client_request_id "前端幂等UUID"
    }

    sap_rpa_queue {
        TEXT task_id UK "TASK-FL..."
        TEXT batch_id "流程单号"
        TEXT task_type "CREATE_PICK/POLL_PDF"
        TEXT status "QUEUED/CLAIMED/RUNNING/WAIT_APPROVAL/MANUAL_VERIFY/SUCCESS/FAILED/CANCELLED"
        TEXT claimed_by "认领机器人ID"
        TEXT claimed_at "租约时间(15分钟回收)"
        INT creation_attempted "防重标记"
    }
```

### 7.2 14 张核心表职责速查

| 表名 | 写入来源 | 核心职责 |
| --- | --- | --- |
| `sys_user` | 管理员 / HR 批量导入 | 账号、角色、Fernet 加密 SAP 密码、HR 人员 ID、部门码、`can_print_all_permits` 专职代打标志 |
| `mdm_material_map` | `AI-Material Data` | 全系统唯一权威物料主数据与编码映射 |
| `sap_stock_snapshot` | `SAP Inventory` | 分仓现货快照（含 `prev_sap_qty` 对比与零库存归零保护） |
| `sap_po_open` | `采购清单`（剔除已取消/已入库） | 分项目、分 OA 申请单号的在途采购明细 |
| `sap_picking_records` | `SAP Picking` | SAP 历史与活跃领料全量快照，标识 `is_unposted_active` 未过账卡单 |
| `project_reservation` | 管理员 / 借调划转 / 在途自动锁 | 多项目配额预留池与 `arrived_locked_qty` 到货归属 |
| `po_arrival_lock_log` | `importer.py` | 记录已自动锁库的 OA 单号，确保在途入库锁库严格幂等 |
| `reservation_change_log` | 预留操作 / 借调 / 过账核销 | 每一笔预留增减（手工/自动锁/借出/借入/过账核减）的审计流水 |
| `issue_permit` | 设计师 / 管理员提单 | 领料单明细主表（支持多行共用 `rpa_batch_id` 流程号） |
| `sap_rpa_queue` | 提单 / 推单 | SAP 自动化执行队列（支持原子租约 `CLAIMED` 与防重锁） |
| `borrow_request` | 设计师申请 / 管理员审批 | 跨项目特批借调申请与审批流转 |
| `issue_audit_trail` | 提单自动生成 | 记录提单瞬间库存与预留快照的不可篡改领料留痕 |
| `stock_variance_alert` | `importer.py` | 线下未经过平台且无法被 SAP 过账解释的异常库存减量告警 |
| `file_ingest_log` / `admin_audit_log` | 导入器 / 管理操作 | 数据文件导入日志（含 MD5 去重）与管理员敏感操作审计日志 |

---

## 8. 50 人并发稳定性与核心非功能约束（开发红线）

面向 50+ 研发设计师与管理人员的日常高峰期并发使用，代码层面已固化以下 **6 条开发红线**，后续二次开发必须严格遵守：

1. **严禁在 `async def` 路由中执行同步阻塞 I/O**：所有含 Excel 解析（`pandas` / `openpyxl`）、SQLite 大事务或磁盘文件读写的接口（如 `/api/data/upload`、`/api/permits/batch-preview-excel`、`/api/admin/users/import-personnel`）必须声明为普通 `def`，交由 FastAPI/AnyIO 线程池执行，防止阻塞主事件循环（实测优化后并发延迟从 `541ms` 降至 `29ms`）。
2. **SQLite 并发锁规范**：启用 `PRAGMA journal_mode=WAL;` + `PRAGMA busy_timeout=15000;`；写操作必须走 `db_write()`（内部持有 `threading.RLock()` + `BEGIN IMMEDIATE`），只读查询走 `db_read()`（允许并发读且不阻塞写锁），严禁在事务循环内发起 N+1 单条查询（导入期必须预拉字典 + `executemany` 批量提交）。
3. **心跳接口绝不可占写锁**：机器人高频调用的 `/api/robot-sync/heartbeat` 先走 `db_read()` 检查待办，非必要不触碰写锁。
4. **网络传输压缩与前端缓存治理**：全站启用 `GZipMiddleware(minimum_size=1024)` 压缩大列表 JSON；所有静态 JS/CSS 在 `public/index.html` 携带 `?v=YYYYMMDD_NN` 版本号，每次修改前端必须递增版本防内网浏览器旧缓存残留。
5. **熔断保护与热备份红线**：
   - `force`（跳过 MD5 去重）与 `bypass_circuit_breaker`（跳过 80% 断崖熔断）严格解耦，人工重传残缺文件同样受熔断保护；
   - 每日 `12:00 / 18:00` 自动执行 SQLite 在线 `backup()` API 热备份 + `PRAGMA quick_check` 完整性校验 + 异地备份目录同步。
6. **前端大列表与 UI 规范（防布局崩溃）**：
   - 表格严格固定行高、单列一核心信息（主信息加粗 + 次信息浅色小字），长日志与多行明细统一收纳至右侧 `Drawer` 抽屉；
   - 所有提交按钮必须包裹 `PMCS.withButtonLock()` 防止双击连点。

---

## 9. 核心 API 接口速查表（内部研发对接）

| 模块 | 方法与路径 | 权限要求 | 核心说明 |
| --- | --- | --- | --- |
| **认证与字典** | `POST /api/auth/login` | 公开（限频防爆破） | HR 人员 ID / 用户名登录，签发 JWT |
| **认证与字典** | `GET /api/config` | 任意已登录用户 | 返回安全公共字典、`sap_defaults`、`reserved_projects`（全角色实时同步） |
| **认证与字典** | `PUT /api/config` | 仅管理员 | 保存基础字典（含未终态单据/预留删除防呆校验）、备份与同步策略 |
| **库存与主数据** | `GET /api/materials/search` | `inventory` | 分页检索库存（含项目制可领配额实时计算、预留项目过滤、卡单标识） |
| **库存与主数据** | `GET /api/materials/suggest` | 已登录 | 联想搜索（严格仅查 `AI-Material Data` 主数据） |
| **库存与主数据** | `GET /api/materials/{sap_code}/detail` | 已登录 | 物料全量档案（实时配额、各项目预留分布、在途 PO、未过账卡单） |
| **领料与提单** | `POST /api/permits/batch-preview-excel` | `picking` | 上传领料模板预检（权威映射校验、单位校验、实时配额试算） |
| **领料与提单** | `POST /api/permits/batch-apply` | `picking` | 两阶段原子校验 + 幂等防重 + 5分钟防重 + 锁库建单/入队 |
| **领料与提单** | `POST /api/permits/batch/{batch_id}/dispatch-sap` | `picking`（本人/管理员） | 草稿推 SAP（二次预留复检 + 过期校验） |
| **领料与提单** | `POST /api/permits/batch/{batch_id}/cancel` | `picking`（本人/管理员） | 作废领料流程单并立即释放锁定配额 |
| **预留与借调** | `POST /api/reservations/upsert` | `reservations` | 新增/调整项目预留配额与优先级，自动写变更日志 |
| **预留与借调** | `POST /api/borrows/apply` | `picking` / `borrows` | 发起跨项目特批借调申请 |
| **预留与借调** | `POST /api/borrows/{bid}/review` | 仅管理员 | 批准（单事务原子划转预留与到货归属）或驳回 |
| **PDF 与打印** | `GET /api/sap-picking/pdf/{pick_no}` | 本人 / 代打员 / 管理员 | 在线预览或下载已归档领料单 PDF（严格校验已批准） |
| **PDF 与打印** | `POST /api/sap-picking/fetch-pdf/{pick_no}` | 本人 / 代打员 / 管理员 | 触发独立助手按需从 SAP 导出归档 PDF |
| **PDF 与打印** | `POST /api/sap-picking/print-paper/{pick_no}` | 本人 / 代打员 / 管理员 | 手动触发远端实体 HP 打印机出纸 |
| **机器人协议** | `GET /api/robot-sync/pending-create` | `X-RPA-Key` | 原子抢占待建单任务（置 `CLAIMED` 租约） |
| **机器人协议** | `POST /api/robot-sync/report-progress` | `X-RPA-Key` | 上报 `creation_attempted` / 成功单号 / 失败 / `MANUAL_VERIFY` |
| **数据治理** | `POST /api/data/upload` | `sync`（管理员） | 上传《物料数据汇总》或《采购清单》，自动触发熔断校验与 `approval_sync` |
| **账号权限** | `PUT /api/admin/users/{uid}` | 仅管理员 | 维护账号角色、部门码及 `can_print_all_permits` 专职代打权限 |

---

## 10. 纯业务视角：PMCS 领料全流程调研说明书（面向产品工程师）

> **本章定位**：本章节剥离所有代码、接口与数据库技术细节，纯粹从**业务流程调研与产品设计视角**，完整说明 PMCS 领料体系中「谁参与、按什么顺序走、每一步的业务规则是什么、遇到缺料/卡单/拒绝/到货等异常如何闭环」，可直接用于跨部门流程评审、产品方案汇报或新员工业务培训。

### 10.1 流程参与角色与分工全景

这套领料流程共涉及 **6 类业务参与方**，各方职责边界清晰、互不越权：

| 参与角色 | 在领料流程中的核心职责 | 能做 / 不能做的关键边界 |
| --- | --- | --- |
| **研发设计师**（需求发起方） | 查本项目可领库存、创建并提交领料单、对未过账卡单知情确认、缺料时发起跨项目借调、审批通过后查看本人领料单 PDF | 只能看到和领用「本项目预留 + 公共池」内的物料；默认只能看/打自己的单，不能挪用他项目预留 |
| **物料管理工程师**（规则与统筹方） | 维护领料项目与常用订单字典、制定各项目物料预留配额与优先级、审批跨项目特批借调、处理库存异常减量预警与权限分配 | 掌握全局预留调控与借调审批权；决定哪个项目优先保供、哪位同事具备全员代打权限 |
| **专职领料打印员**（集中打单领料方） | 集中查看全员已获批的领料单，一键驱动共享打印机统一打印纸质领料单，汇总后去仓库统一领料 | **只看只打、不可改单**：可查看/导出/打印所有人的已批准单据，但严禁修改、作废或替他人推单 |
| **OA 审批人**（部门/项目审批方） | 沿用现有公司 OA 审批流，对 SAP 提交上来的领料单执行「批准」或「拒绝」 | 无需改变现有审批习惯，审批结论自动同步回 PMCS |
| **SAP 自动领料助手**（无人值守执行方） | 替设计师自动登录 SAP 完成建单与提交审批；审批通过后按需导出归档 PDF，或响应手动指令驱动实体打印机出纸 | 严格单次执行不乱重试；遇异常自动暂停等待核实；绝不未经人工点击自动出纸 |
| **仓库管理员**（实物发料方） | 凭审批通过的纸质领料单实物发料，并在 SAP 中做过账发货（打上过账标记） | 过账动作完成后，PMCS 自动完成台账核销与预留扣减，无需仓管二次手工登账 |

---

### 10.2 端到端领料业务主流程（六阶段全景图）

从“物料备好在仓”到“实物领出过账”，整个领料流程按以下 **6 个标准业务阶段** 闭环流转：

```mermaid
flowchart TD
    subgraph S1["阶段一：数据底座与库存定权（事前准备）"]
        A1["每日定时同步上游三类业务台账<br/>① 权威物料主数据 ② SAP实时库存与领料记录 ③ 采购在途清单"]
        A2["系统自动完成两件事：<br/>1. 采购刚入库的物料 → 自动锁给对应项目，防止被抢<br/>2. SAP已建单但未发料的记录 → 标记为「在途卡单」并扣除可用量"]
        A3["物料管理工程师维护：<br/>领料项目清单 / 对应生产订单 / 各项目预留额度与优先级"]
        A1 --> A2 --> A3
    end

    subgraph S2["阶段二：领料前核查与额度判断（设计师发起）"]
        B1["设计师选择领用项目与库位<br/>搜索物料或上传领料清单 Excel"]
        B2{"本项目可领额度是否足够？<br/>（本项目实分预留 + 公共池）"}
        B3{"额度不足原因：<br/>是否被其他项目预留占用？"}
        B4["发起「跨项目特批借调」申请<br/>填写借调数量、原因与补货单号"]
        B5["物料管理工程师线上审批借调<br/>批准后额度直接划转给申请项目（防第三项目截胡）"]
        B6["提示缺料并展示采购在途交期<br/>暂不可领，等待采购到货"]
        B7{"该物料是否存在 SAP 未过账卡单？"}
        B8["系统弹出红色警示（列出谁领了、领了多少）<br/>设计师必须核实并勾选确认后才可继续"]
        B1 --> B2
        B2 -->|"否"| B3
        B3 -->|"是（他项有预留）"| B4 --> B5 --> B2
        B3 -->|"否（全库确实无货）"| B6
        B2 -->|"是"| B7
        B7 -->|"有卡单"| B8
    end

    subgraph S3["阶段三：创建领料单与锁库防重"]
        C1["确认单头（选项目自动带出订单号与工厂）<br/>系统检查：防 5 分钟内重复提单 / 防小数违规 / 防同料多行超领"]
        C2{"选择提交方式"}
        C3["仅保存草稿（暂不推 SAP）<br/>立即锁库占位 · 保留 24 小时<br/>随时可手动点「执行 SAP」或作废释放"]
        C4["直接提交并执行 SAP<br/>立即锁库占位 · 进入自动建单队列"]
        B7 -->|"无卡单"| C1
        B8 --> C1
        C1 --> C2
        C2 -->|"先占额度稍后提"| C3
        C2 -->|"立即提单"| C4
        C3 -->|"手动触发执行"| C4
    end

    subgraph S4["阶段四：SAP 自动建单与送审"]
        D1["SAP 自动领料助手按序领任务<br/>用提单人自己的 SAP 账号登录（遇多终端登录选不互踢）"]
        D2["自动导入领料明细（备注中写入唯一流程追踪号）<br/>严格点击一次「创建领料单」→ 点击「提交审批」"]
        D3{"SAP 建单是否明确返回单号？"}
        D4["拿到正式 SAP 领料单号（L...）<br/>状态进入「已建单 · 待审批」"]
        D5["建单前报错（如账号密码错）：<br/>标记失败，修复后可安全重试"]
        D6["点击建单后遇断网/卡顿（不确定是否已建单）：<br/>锁定为「待人工核实」，严禁重提！<br/>等待下一次 SAP 快照按追踪号自动认领"]
        C4 --> D1 --> D2 --> D3
        D3 -->|"明确成功"| D4
        D3 -->|"建单前失败"| D5
        D3 -->|"状态不明"| D6
    end

    subgraph S5["阶段五：OA 审批回流与打单领料"]
        E1["OA 审批人按既有流程审批<br/>系统随每日 SAP 快照自动同步审批结果"]
        E2{"同步到的审批结果"}
        E3["审批「批准」<br/>解锁「查看 PDF」与「打印纸质单」按钮"]
        E4["审批「拒绝」或 SAP「已删除/已关闭」<br/>系统自动作废该流程单并立即释放锁定额度"]
        E5["设计师或专职领料打印员：<br/>① 在线查看/导出归档 PDF（走虚拟 PDF 打印机）<br/>② 手动点击「打印纸质单」（走实体 HP 打印机出纸）"]
        D4 --> E1 --> E2
        E2 -->|"批准"| E3 --> E5
        E2 -->|"拒绝/删除/关闭"| E4
    end

    subgraph S6["阶段六：仓库过账发料与预留核销"]
        F1["领料人持纸质领料单到仓库领实物<br/>仓管员在 SAP 中完成过账发货"]
        F2["下次快照同步检测到 SAP 已过账：<br/>1. 领料单自动变为「已核销完结」<br/>2. 按仓管实际发料数量精准扣减该项目预留额度"]
        E5 --> F1 --> F2
    end
```

---

### 10.3 四大核心业务场景分流逻辑（产品逻辑精讲）

为了便于产品工程师做流程拆解，以下将整套领料体系拆为 **4 条互不干扰又紧密咬合的业务主支线**：

#### 场景 1：日常标准领料（80% 高频场景）
1. **看得到真实可领数**：设计师打开界面看到的不是“仓库账面总数”，而是系统已经帮他扣掉了「别人已提单但仓管还没发料的卡单」、「平台上刚锁定还没同步的领料单」以及「其他项目专属预留」之后，**自己项目真正能领走的最大数量**。
2. **选项目即自动配好单头**：管理员在后台维护好「项目 ↔ 生产订单号」的对应关系后，设计师选择 `HB` 项目，系统自动填好对应的工厂和生产订单 `100110895`；切到 `FB` 自动切为 `100097593`，无需人工记忆或翻表。
3. **单行与多行合并提单**：既可以搜一个料直接点「领料」，也可以把本次装机需要的 20 种料一次性添加到同一张流程单（或直接拖入 Excel 模板），系统合并生成一张 SAP 领料单，减少零散小单与审批打扰。
4. **先草稿占位 vs 直接推 SAP**：如果不确定还要不要加料，可先点「仅创建（暂不执行 SAP）」把额度锁住（有效期 24 小时）；确认无误后一键推入 SAP，由后台机器人用设计师本人的 SAP 账号自动完成建单和送审。

#### 场景 2：跨项目特批借调（缺料协商场景）
- **触发条件**：仓库其实有现货，但全部被其他项目（比如 B 项目）预留锁住了，导致 A 项目可领额度为 `0`。
- **业务流转**：
  1. 系统不会直接报“没库存”，而是明确告知设计师「当前可用为 0，他项目预留 X 件」，并直接提供「从他项目借调」按钮；
  2. 设计师提交借调单，说明借给哪个项目、借多少、原因以及后续采购补货单号；
  3. 物料管理工程师在线审核：若**驳回**，配额不变；若**批准**，系统把这批额度从 B 项目预留池**点对点直接划进 A 项目预留池**，跳过公共池，确保批准瞬间不会被 C 项目抢走；
  4. A 项目设计师立刻看到额度到账，正常提单领料。

#### 场景 3：采购在途到货自动锁库（防“到货即被截胡”）
- **业务背景**：B 项目急采的一批专料刚到货入库，仓库现货数刚变大，如果物料员还没来得及手动录预留，A 项目设计师正好刷到库存就会把它领走。
- **业务流转**：
  1. 采购清单每次更新同步时，系统自动识别每一笔采购申请（按 OA 申请号 + 物料 + 项目）是否从「在途」变成了「已入库」；
  2. 一旦识别到新入库数量，系统**自动给对应的采购项目加上一笔专属锁库**，并且赋予这笔到货**最高级别的“到货归属优先权”**（比普通手工预留优先级更高）；
  3. 只有该项目自己能优先领走这批刚到货的物料；等该项目实际领料并过账发料后，这笔锁定额度随之自动核减。

#### 场景 4：集中打印与专人代领（领料执行最后一公里）
- **前置门禁**：领料单在 SAP 建完后处于「审批中」，此时**不允许导出 PDF，也不允许打印纸质单**——必须等 OA 审批通过、状态同步为「批准」后，导出和打印按钮才会解锁。
- **双人协同模式**：
  - **模式 A（设计师自打）**：设计师自己在网页里点「查看 PDF」在线预览核对，确认无误后点「打印纸质单」，远端连着打印机的专机自动出纸；
  - **模式 B（专职人员统一代打去领料）**：管理员只需给某位负责跑仓库的同事单独打开「允许查看/导出/打印全员领料单」开关，这位同事就能在一个列表里看到全组已批准的领料单，集中一键打印全部纸质单后统一去仓库领料，同时系统限制他**不能修改或作废别人的领料单**。

---

### 10.4 异常与终止场景闭环清单（防死锁、防重单、防假缺料）

流程调研中最容易出漏洞的是“半路取消或出错后怎么办”。本系统对 6 类常见异常均设计了明确的自动闭环规则：

| 序号 | 异常 / 终止场景 | 系统如何处理 | 被锁定的库存额度如何处置 |
| :---: | --- | --- | --- |
| **1** | **设计师保存草稿后忘记提交 SAP** | 超过设定有效期（默认 24 小时）自动失效为「已过期」 | **自动全额释放**回对应项目/公共池，不占死库存 |
| **2** | **设计师提单后发现提错了，在未执行前点作废** | 单据状态置为「已作废」 | **立即全额释放**锁定额度 |
| **3** | **OA 审批领导驳回 / 拒绝领料单** | 下次同步 SAP 领料快照识别到「拒绝」后，自动终结平台单据与队列 | **自动全额释放**锁定额度，不再制造假缺料 |
| **4** | **有人直接在 SAP 里删除或关闭了该领料单** | 同步快照识别到删除/关闭标识后，自动将平台单据标为「已作废」 | **自动全额释放**锁定额度 |
| **5** | **仓库部分发料**（如申请 10 件，实物只发 6 件并过账） | 自动核销该领料单 | **仅按实际过账数量（6 件）扣减项目预留**，未发出的 4 件不误扣 |
| **6** | **SAP 点建单瞬间网络断开或卡死**（不确定 SAP 到底建没建成） | 立即锁死该单为「待人工核实」，**禁止任何人点重试**防双倍建单 | 暂时保持锁单防超领；若 SAP 实际已建成，下次快照凭备注追踪号**自动认领回真实单号**；若人工确认未建成，作废后立即释放 |
| **7** | **有人绕过 PMCS 直接在 SAP 私自领料导致库存骤降** | 每次同步库存快照时对比「上次库存 - 合理发料」与「本次实际库存」 | 无法解释的减量自动生成「库存异常减量预警」并红点提醒物料管理工程师追查 |

---

### 10.5 产品调研总结：六条一句话业务铁律

供产品工程师在跨部门评审或方案汇报时直接引用：

1. **先定权、再领料**：现货先保“各项目刚到货专料”，再按项目优先级保“项目预留”，有余量才进“公共池”；他项目预留未经审批借调一律领不走。
2. **一码通全链**：全平台只认 `AI-Material Data` 一份权威编码表，设计师只管按内控码/名称挑料，彻底屏蔽 SAP 历史脏料号干扰。
3. **卡单必知情**：只要 SAP 里还有未过账的在途领料单，系统就先扣减可用量并在提单时弹窗强提醒，避免撞单报错。
4. **宁可核实、绝不重提**：5 分钟防重拦截 + 建单前状态锁 + 唯一追踪号反向认领，宁可让异常单进入人工核实，也绝不在 SAP 里盲目重提交出两张一模一样的领料单。
5. **批准才打单、PDF 与出纸严隔离**：未获 OA 批准一律不准导单打印；看电子单走虚拟 PDF 归档，出纸质单必须人工点按钮走实体打印机，杜绝误出废纸。
6. **提单与打单可分权、核销与释放全自动**：支持设计师各自提单 + 专人集中代打领料；审批拒绝、删单、过期自动放锁，仓管过账自动核减，全程无需人工手工销账。

