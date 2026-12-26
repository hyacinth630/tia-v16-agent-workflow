# TIA Portal V16 PLC / HMI 工程总控协议

## 1. 工作区架构与默认硬件基线
- **资产根目录**：当前仓库根目录（`tia_core/` 公共核心 SDK / `spec.json` 真相源驱动 / 原生 V16 SCL 块生成器与审计 / 离线虚拟 PLC 扫描仿真引擎 / HMI 离线 1:1 视觉预览器、`templates/` 20 份黄金样板、`scripts/` 工具与 `ImportHmiScreenV16.cs`、`skills/` 3 阶段工作流、`tests/` 自动化测试、`build/` 产物与备份、`docs/` Spec 与交付、`seed_project/Seed_1511C_TP700` 种子工程、`HANDOFF.md` 环境与踩坑全书）。
- **默认基线**（仅用户显式指定时向下兼容 S7-1200 V4.4 / `KTP700 Basic PN`）：
  - PLC：`TIA Portal V16` + `PLC_1 [CPU 1511C-1 PN]`（已开 `MB0`/`MB1`，板载 DQ 起始地址 `%Q0.0`，`Optimized` 块访问；切 S7-1200 时自动剥离 FB `MemoryReserve`）。
  - HMI：`HMI_1 [TP700 Comfort]`（`800×480`，经典 WinCC Comfort，`HMI_连接_1`，`softwarePath=devices/HMI_1/HMI_RT_1`）。

## 2. 强制验证门禁（未通过禁止宣告完成）
- **静态与一致性审计**：位级零重叠校验（含 `MB0`/`MB1`、`%MW` 偶对齐、`%MD` +4 对齐）+ `templates/` 指令/控件白名单校验 + `python -m tia_core.spec audit` 跨产物零漂移核验。
- **PLC 闭环**：本地 V16 XSD（`SW.InterfaceSections_v4.xsd` / `SW.PlcBlocks.LADFBD_v4.xsd`）或 `ValidatePlcDocumentSchemas` 预检 → `tia_core.plc_sim` 离线 5 场景扫描周期逻辑仿真与安全互锁不变量验收 → `ImportPlcBlock` → `CompilePlcDiagnostics` 达到 **0 Error**。
- **HMI 闭环**：`ListHmiTags` 校验白名单 → `CompileHmiDiagnostics`（变量表）**0 Error**；涉及画面时必先运行 `python -m tia_core.hmi_preview --xml <screen.xml> --mode both` 离线渲染预览并通过视觉检查 → `DisconnectPortal` → `scripts\ImportHmiScreenV16.exe --dry-run` → `--backup` 覆写导入 → `ConnectPortal` + `AttachOpenProject` → `CompileHmiDiagnostics` **0 Error**。

## 3. 3 阶段工作流路由（位于 `skills/`）
| 阶段 / 任务 | 对应 Skill | 核心产出 |
| :--- | :--- | :--- |
| 1. 需求访谈、规格锁死与防坑审查 | **`plc-spec-grill`** | `docs/<slug>_spec.json` + `docs/<slug>_spec.md` |
| 2. PLC/HMI 构建、一键全自动与仿真修复 | **`plc-tia-build`** | `scripts/build_*.py`、`build/*.xml`、双侧 0 错误编译 |
| 3. 交付打包、SFC 图与验收文档 | **`plc-deliverable-pack`** | 高清 SFC 图、Word/PDF 报告、5 场景仿真验收表 |

## 4. 不可违背的工程与安全红线
1. **严禁自动保存**：全程绝不调用 `SaveProject` / `SaveProjectCopy`，编译 0 错误后交由用户在博途目视检查并按 `Ctrl + S` 保存。
2. **覆写前强制备份**：覆写 `Main [OB1]` 前必先经 `ExportPlcBlock`（新建空子目录）保存 `build/backup_Main.xml` 并同步原生 CPU `<Interface>`；覆写 HMI 画面必加 `--backup`。
3. **优先复用内核、禁止手改产物与盲猜 XML**：超 3 个网络或整页 HMI 禁止手写 XML，统一在 `scripts/build_*.py` 中优先调用 `tia_core/` 公共库生成至 `build/`；排障只改脚本严禁手改 `build/*.xml`；模板未采集的指令/控件立即停下提示补采（或改用 `tia_core.scl` 原生 SCL 路径）。
4. **严禁直调 MCP `ImportHmiScreen`**：V16 适配器会误杀 Classic 屏，画面导入固定走本地 `scripts\ImportHmiScreenV16.exe` 互斥闭环。
5. **严禁平台串台与电气违例**：禁混 S7-200 / S5 / STL / S7-GRAPH；禁双普通线圈 `=` 或混用 `=` 与 `S/R`；IEC `TON`/`TOF`/`TP`/`CTU`/`CTD` 无条件扫描且跨网络读计数器分别用 **`.QU`**（`CTU`）/**`.QD`**（`CTD`）；边沿位独立不放 `Temp`；`Real` 常量必带 `.0`；急停/停止绝对优先且硬件默认 NC（HMI 按键显式标 NO）。
6. **注释策略按模式执行**：交互四段式默认纯零标题零注释；一键全自动模式（`preserve_plc_tag_comments: true`）写入 `zh-CN` PLC 变量注释与网络标题/注释，但 `Main` 块默认英文标题与 HMI 变量注释始终留空。
7. **写操作必走两阶段 Dry-Run**：所有带 `dryRun` 的 MCP 工具先 `dryRun=true` 取 `expectedPlanHash` 与 `expectedProjectFile`，再 `dryRun=false, confirm=true` 执行；`route_a` 生成外部源 DB 后、导入 `Main` 前严禁提前编译。

## 5. 跨 Agent 极速执行铁律（冷启动提速与边界控制）
1. **默认交付边界止步于阶段二**：用户要求“全自动做完 / 交付成品”但未点名 SFC 图、梯形图截图、Word/PDF 报告或试卷文档时，双侧编译达到 **0 Error** 即刻停止交接，**严禁擅自触发阶段三 `plc-deliverable-pack`**。
2. **严禁逆向分析种子工程旧程序**：备份 `build/backup_Main.xml` 仅用于回滚与提取原生 `<Interface>` 头；无论种子工程内是否残留示例或旧网络，**严禁逐段导出、反推或半改旧 `Main` 逻辑**，直接按新题 `spec.json` 干净覆写。
3. **查速查表一次成稿，禁逐文件翻源码**：写 `scripts/build_*.py` 前先读 [tia_core API 一页速查表](./skills/plc-tia-build/references/tia_core_api.md) 并以 [build_demo.py](./examples/demo_analog_pump/build_demo.py) 为骨架直接成稿，禁止多轮串行翻查 `tia_core/*.py` 源码。
4. **控制 MCP 工具体量与并发批处理**：`tia-portal` MCP 保持轻量配置（优先 Lite 核心工具 + `CallTool`，避免把 300+ 全量工具定义一次性塞入上下文引发推理变慢与请求重试）；只读探测、多文件读取优先批量并行，阶段二构建与机械两阶段 `dryRun` 推荐使用**中档推理（Medium）**，避免单步小工具调用反复超长思考。
5. **提速不降质**：通过砍掉冗余探索、旧代码逆向和未要求交付物提速，**严禁为省时间跳过 `tia_core.plc_sim` 离线 5 场景仿真与安全互锁不变量门禁**。
