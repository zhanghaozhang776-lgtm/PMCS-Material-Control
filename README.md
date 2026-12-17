# PMCS 多项目物料预留管控平台（Project Material Control System）

> 面向装备研发与多项目并行生产场景的 **SAP 领料前置配额管控中台与自动提单协同系统**。  
> 基于 **FastAPI + SQLite WAL + Vanilla JS SPA**（主平台 `:8000`）与 **独立 SAP 自动领料助手**（`:8010`），支持内网全离线运行与 50+ 并发访问。

---

## 核心文档导航（内部研发 & 产品调研必读）

| 文档 | 目标读者 | 内容概览 |
| --- | --- | --- |
| [**PMCS 详细产品需求与技术规格说明书（PRD）**](./docs/PMCS_PRD_研发详细规格说明书.md) | 内部前后端研发 / SAP 工程师 / 产品工程师 | 含 **8 张真实系统截图** 与 **8 张架构/算法/状态机/时序/ER 流程图**，深度拆解项目制库存领料算法、在途入库自动锁库、SAP 双执行方案对比及纯业务领料全流程 |
| ↳ [第 4 章：项目制库存领料前后端全链路逻辑](./docs/PMCS_PRD_研发详细规格说明书.md#4-核心重点项目制库存领料逻辑前后端全链路拆解) | 前端 / 后端研发 | `AI-Material Data` 唯一权威映射、四层库存防双扣、两步法配额切分（含数值演算）、两阶段原子防重校验与跨项目借调 |
| ↳ [第 5 章：在途采购入库与自动防抢锁库逻辑](./docs/PMCS_PRD_研发详细规格说明书.md#5-核心重点在途采购入库与自动防抢锁库逻辑) | 后端研发 / 数据治理 | 采购清单 AF 列清洗、`(oa_no, sap_code, project_code)` 细粒度增量入库感知、幂等自动锁库、归零保护与异动预警 |
| ↳ [第 6 章：SAP 自动化执行双方案架构对比](./docs/PMCS_PRD_研发详细规格说明书.md#6-核心重点sap-自动化执行双方案架构与深度对比) | SAP RPA / Basis 研发 | 方案一（当前生产 UIA+OCR）vs 方案二（SAP GUI Scripting COM API）12 维度对比、代码蓝图与零改主平台平滑切换契约 |
| ↳ [第 10 章：纯业务领料全流程调研说明书](./docs/PMCS_PRD_研发详细规格说明书.md#10-纯业务视角pmcs-领料全流程调研说明书面向产品工程师) | 产品工程师 / 流程调研 | 零代码纯业务语言说明六大角色分工、六阶段端到端业务流、四大分流场景与七类异常自动闭环 |
| [**部署与使用说明**](./部署与使用说明.md) | 运维 / 实施人员 | 内网离线打包、主平台与独立 SAP 助手部署、默认 PDF 打印机配置与常见问题排查 |

---

## 系统核心能力一览

1. **项目制库存隔离与防抢料**：按「到货归属刚性优先 + 项目优先级瀑布切分」实时计算每个项目的可领上限，杜绝跨项目私自挪用专料；确需跨项目借用时支持线上特批借调审批并单事务原子划转。
2. **主数据编码唯一权威治理**：严格以 `AI-Material Data` 作为物料编码 ↔ MDM/SAP 编码的唯一权威源，压制 SAP 侧历史垃圾数据，配合 80% 断崖熔断保护防残缺表覆盖。
3. **在途采购到货自动防截胡**：自动识别《采购清单》AF 列从「在途」转为「已入库」的细粒度增量，物料一入库即自动锁定给对应项目并赋予最高领用优先权。
4. **未过账卡单强管控与防重提单闭环**：自动扣除 SAP 未过账活跃卡单占用量并在提单时弹窗强提醒；集成前端幂等键、5 分钟防重拦截、建单前 `MANUAL_VERIFY` 锁态与 `[PMCS:FL...]` 反向认领，杜绝 SAP 重复建单。
5. **审批门禁与集中代打分权**：随每日快照自动回写 OA 审批状态与过账核销（审批拒绝/删单/超时自动释放锁库）；仅审批「批准」单据可导 PDF 与出纸；支持按人开启「专职全员代打」权限（只看只打、不可改单/作废）。
6. **双轨打印机硬隔离 & 可插拔 SAP 执行引擎**：归档 PDF 强制走 `Microsoft Print to PDF`，物理出纸仅在手动点击后驱动实体 HP 打印机；主平台通过标准化 `/api/robot-sync/*` 协议解耦执行层，当前稳定运行 GUI/UIA+OCR 方案，获得 Basis 授权后可零改主平台平滑升级至原生 `SAP GUI Scripting API`。

---

## 系统总体架构

```mermaid
flowchart LR
    U["50+ 浏览器并发用户<br/>设计师 / 专职打印员 / 管理员"] -->|"HTTP + JWT"| WEB["PMCS 主平台 (:8000)<br/>FastAPI + SQLite WAL"]
    DS["上游定时数据目录<br/>物料数据汇总 / 采购清单"] -->|"MD5去重 + 80%熔断<br/>在途入库自动锁"| WEB
    WEB <-->|"HTTP + X-RPA-Key<br/>原子租约队列协议"| BOT["独立 SAP 自动领料助手 (:8010)<br/>支持方案一(UIA+OCR) / 方案二(Scripting)"]
    BOT --> SAP["SAP GUI 800 (ZMMD001)<br/>自动建单 / 送审 / 查询"]
    SAP -->|"虚拟打印归档"| PDF["Microsoft Print to PDF"]
    BOT -->|"仅手动触发出纸"| HP["实体纸质打印机 (HP M404)"]
```

---

## 界面预览

![物料库存详情与新建领料流程单](./docs/prd_images/01_inventory_and_new_picking_modal.jpg)

---

## 核心目录结构

```text
PMCS-Material-Control/
├── server/                       # FastAPI 后端主服务 (:8000)
│   ├── main.py                   # 路由、RBAC 权限、配额切分、批量原子提单、借调与机器人协议
│   ├── database.py               # SQLite WAL 初始化、14 张核心表 DDL 与并发锁管理
│   └── services/
│       ├── importer.py           # 主数据/库存/领料/采购在途导入、80% 熔断与到货自动锁库
│       ├── approval_sync.py      # 快照回写审批、过账自动核销、拒绝/删单自动释放与反向认领
│       ├── sap_template_gen.py   # ZMMD001 标准上载 Excel 生成器（含 [PMCS:FL...] 追踪号）
│       ├── sap_rpa_worker.py     # SAP GUI 自动化执行内核与多登录/打印弹窗防护
│       └── backup_service.py     # 每日在线热备份、quick_check 校验与异地备份
├── sap_robot/                    # 独立桌面端 SAP 自动领料助手 (:8010)
│   └── robot_app.py              # 守护调度器、优先级防饥饿队列、Win32 打印机硬件预检与出纸
├── public/                       # 无构建前端 SPA（Vanilla JS + CSS Tokens）
│   ├── index.html                # 主入口（含 ?v= 缓存版本号）
│   └── assets/                   # core.js / components.js / views-ops.js / views-admin.js / app.js
├── tests/                        # 核心后端单元测试与回归验证脚本
├── docs/                         # 详细研发 PRD 文档与系统截图
│   ├── PMCS_PRD_研发详细规格说明书.md
│   └── prd_images/
├── run_server.py                 # 主平台启动脚本
└── 部署与使用说明.md              # 部署与运维手册
```

---

## 快速启动与验证

```bash
# 1. 启动 PMCS 主平台（默认监听 0.0.0.0:8000）
python run_server.py

# 2. 启动独立 SAP 自动领料助手（执行机监听 127.0.0.1:8010）
python sap_robot/robot_app.py

# 3. 运行核心后端单元测试（不触碰真实 SAP）
python -m unittest tests/test_core_backend.py -v
```
