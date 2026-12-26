---
name: plc-tia-build
description: >-
  Use this skill to execute Siemens TIA Portal V16 PLC and Classic WinCC HMI
  automated engineering builds via tia-portal MCP and deterministic Python scripts:
  supports route_b (standalone FB + InstanceDB + OB1 wiring), route_a (pure OB1 +
  independent TON/CTU DBs), one-shot plc-auto (seed clone through modern SCADA
  screen), hmi-build (via local ImportHmiScreenV16.exe), and plc-fix (PLCSIM
  defect repair loop), compiling both PLC and HMI to 0 errors without auto-saving.
---

# 博途 V16 PLC / HMI 全自动构建、画面生成与修复闭环（阶段二）

本技能统一承载 **PLC 构建（`route_b` / `route_a`）**、**Classic HMI 变量与画面生成（`hmi-build`）**、**一键全自动（`plc-auto`）** 以及 **PLCSIM 仿真缺陷闭环修复（`plc-fix`）**。

> 按需加载参考手册（不要一次性读完所有文件，仅在涉及对应步骤时读取）：
> - **首次编写 `scripts/build_*.py` 必先读（替代翻源码）**：[`tia_core` API 一页速查表](./references/tia_core_api.md)（配合 `examples/demo_analog_pump/build_demo.py` 骨架一次成稿，禁止逐个翻查 `tia_core/*.py`）
> - MCP 参数怪癖与避坑清单：[MCP 与实战避坑速查](./references/mcp_and_pitfalls.md)
> - 涉及生成/修改 Classic HMI `/根画面` 时再读：[HMI 画面编码与导入手册](./references/hmi_screen_guide.md)
> - 涉及环境迁移或完整历史背景时回查：`HANDOFF.md`

## 1. 资产定位与全局铁律

- **资产定位与公共内核优先**：统一以当前仓库根目录的 `templates/`、`tia_core/`、`scripts/`、`build/`、`docs/` 为准（全部路径由 `tia_core.config` 自动探测，严禁硬编码本机盘符）。**新建 `scripts/build_*.py` 时优先基于 `docs/<slug>_spec.json` 并直接 `import tia_core`**（查阅 [`tia_core` API 一页速查表](./references/tia_core_api.md) 一次写完），严禁继续整段拷贝 `FlgNetBuilder` / `validate_no_overlap` / `set_rich_text` 胶水代码。
- **两阶段 Dry-Run**：所有带 `dryRun` 的 MCP 写/导/编译工具，必先 `dryRun=true` 取 `expectedPlanHash` 与 `expectedProjectFile`，再以完全一致的业务参数 `dryRun=false, confirm=true` 执行。
- **绝对禁区**：
  1. **严禁自动调用 `SaveProject` / `SaveProjectCopy`**；
  2. **严禁直调 MCP `ImportHmiScreen` / `ImportHmiScreensFromDirectory`**（固定走 `DisconnectPortal` → `scripts\ImportHmiScreenV16.exe` → `ConnectPortal` + `AttachOpenProject`）；
  3. **严禁手写超 3 网络 XML / 严禁直接手改 `build/*.xml`**（所有修改必须改 `scripts/build_*.py` 重建）；
  4. **覆写 `Main [OB1]` 前强制备份**至 `build/backup_Main.xml`（在 `outputRoot` 下新建空子目录导出）并同步目标 CPU 原生 `<Interface>`；
  5. **五道预检门禁**：
     - ① 静态与 XSD 门禁：`tia_core` 内置双线圈/混用 `S/R`/边沿位唯一/`.QU`/`Real .0`/位级零重叠/线序对齐 + 本地 V16 XSD（`SW.InterfaceSections_v4.xsd` / `SW.PlcBlocks.LADFBD_v4.xsd`）；
     - ② 跨产物一致门禁：`python -m tia_core.spec audit` 确认 `spec.json` ↔ `PLC_Tags` ↔ `HMI_Tags` ↔ `SCL` ↔ `Main/FB` ↔ `HMI_Screen` 0 漂移；
     - ③ 离线逻辑仿真门禁：用 `tia_core.plc_sim`（`PlcSimulator` + `ScenarioSuite`）直接解释执行生成的 LAD XML 跑通 5 类核心场景与每扫描周期互锁不变量，将逻辑/定时 Bug 消灭在导入博途之前；
     - ④ 离线 HMI 视觉门禁：涉及画面时先跑 `python -m tia_core.hmi_preview --xml <screen.xml> --mode both` 并用 `read_file` 目视验收无遮挡裁切；
     - ⑤ 在线博途编译门禁：`CompilePlcDiagnostics` / `CompileHmiDiagnostics` 达到 **0 Error**（自愈循环最多 3 轮，3 轮未清零则暂停汇报诊断）。

## 2. 四种执行子模式路由

### 模式 A：`route_b` 标准构建（默认：独立 FB + 背景 DB + OB1 连线）
依据已确认的 `docs/*_spec.md`，按 7 步顺序执行（严禁颠倒）：
1. **附着探测**：`ListPortalProcessProjects` → `ConnectPortal` → `AttachOpenProject` → `GetSessionState` / `GetProjectTree`，确认 `softwarePath`（如 `PLC_1`）与 CPU 系列（S7-1500 或 S7-1200）。
2. **PLC 变量表**：`ListPlcTagTables` + `ListPlcTags` + `ExportPlcTagTable` 增量合并写入 `build/PLC_Tags_*.xml`（`Real` `%MD` 严格 `+4` 对齐与位级零重叠校验）→ `ImportPlcTagTable(folderPath="/", overwrite=true)` → `ListPlcTags` 回读。
3. **构建导入 FB**：写 `scripts/build_<FB名>.py` 克隆 `FB_LAD_Template.xml`（S7-1200 剥离 `MemoryReserve`；多重背景 `LocalVariable` 去 `#`）→ XSD 预检 → `ImportPlcBlock`。
4. **构建导入背景 DB**：克隆 `FB_InstanceDB_Template.xml`（仅 `Input`/`Output`/`InOut`/`Static` 四区，`ListPlcBlocks` 查重分配 `<Number>`）→ 预检 → `ImportPlcBlock`。
5. **备份并覆写 `Main [OB1]`**：先导出备份 `build/backup_Main.xml` → 克隆 `OB1_CallFB_Template.xml`（同步 CPU 原生 `<Interface>`，清空 `"Main Program Sweep (Cycle)"`，`Input`/`InOut` 为 `IdentCon→NameCon`，`Output` 为 `NameCon→IdentCon`，悬空接 `OpenCon`）→ 预检 → `ImportPlcBlock(groupPath="", overwrite=true)`。
6. **PLC 编译**：`CompilePlcDiagnostics` 循环修脚本至 **0 Error**。
7. **HMI（若 Spec 包含）**：按第 3 节写入 100ms HMI 变量表并编译至 **0 Error**；若需画画面则读 [HMI 画面编码与导入手册](./references/hmi_screen_guide.md) 执行互斥导入闭环。

### 模式 B：`route_a` 纯 OB1 构建（Spec 声明 `build_mode: route_a` 或 `plc-auto` 默认）
按 6 步严格顺序执行（**步骤 3 与步骤 4 之间严禁编译，否则未引用 DB 会被博途回收**）：
1. **模板核验 + 附着探测**：确认纯 ASCII 独立 DB 名 + 附着工程。
2. **PLC 变量表**：写入全量 `I`/`Q`/`M` 全局变量并回读。
3. **批量外部源建 `TON`/`CTU` 单背景 DB**（无则跳过）：克隆 `DB_TON_Template.scl` / `DB_CTU_Template.scl` 生成纯 ASCII 无 BOM `.scl` → `ListPlcExternalSources` 清同名旧源 → `ImportPlcExternalSource` → `GenerateBlocksFromExternalSource`（遇 `OUTCOME_UNKNOWN` **勿重试**，调 `CallTool("GetPlcBlockScopes")` 核验 `系统块/程序资源`）→ `DeletePlcExternalSource` 删临时源。**此处严禁编译！**
4. **备份并覆写 `Main [OB1]`**：先落盘 `build/backup_Main.xml` → 写 `scripts/build_main_ob1_*.py` 生成 `build/Main.xml`（同步原生 `<Interface>`、`CTU` 跨网络读 `.QU`、`Real` 常量带 `.0`、防 `ns0:`）→ XSD 预检 → `ImportPlcBlock(groupPath="", overwrite=true)`。
5. **PLC 编译**：立即 `CompilePlcDiagnostics` 至 **0 Error**（自动绑定 `程序资源` DB）。
6. **HMI（若包含）**：同第 3 节闭环至 **0 Error**。

### 模式 C：`plc-auto` 一键全自动（自然语言直通成品）
1. **克隆种子工程**：若未声明“在当前工程做”，运行 `python scripts\clone_seed_project.py --slug <slug> --json` 克隆 `Seed_1511C_TP700` 至 `tia_projects\auto_<slug>_<MMDD_HHMM>\Seed_1511C_TP700\`（**严禁重命名内层 `.ap16`**）；有空博途 UI 进程则 `OpenProject`，否则给出新 `.ap16` 路径等用户打开后附着。**严禁逆向读取或分析种子工程原有的 `Main` 网络**（导出 `backup_Main.xml` 仅作备份与提取原生 `<Interface>` 头）。
2. **免确认出 Spec + 静态审计**：按 `plc-spec-grill` 落盘 `docs/auto_<slug>_spec.json` + `docs/auto_<slug>_spec.md`（开启 `zh-CN` PLC 变量注释与程序段中文标题/注释，保留 `MB0`/`MB1`，默认 `route_a`），一次性在单一构建脚本中串联 `spec` 派生、LAD/HMI 生成、`audit_cross_consistency`、`PlcSimulator` 5 场景仿真与 `render_hmi_preview`。
3. **连续跑通**：执行 `模式 B (route_a)` → 同步 100ms HMI 变量表 → 读 [HMI 画面编码与导入手册](./references/hmi_screen_guide.md) 生成现代浅色 SCADA `/根画面` 并走 `ImportHmiScreenV16.exe` 导入编译至双侧 **0 Error**，**随即停下交接**（未点名绝不自动跑阶段三 SFC/截图/报告）。

### 模式 D：`plc-fix` PLCSIM 仿真缺陷闭环修复
1. 读取目标 `docs/*_spec.md`、`scripts/build_*.py` 与 [MCP 与实战避坑速查](./references/mcp_and_pitfalls.md) 精确定位根因；
2. 同步修订 `docs/*_spec.md` 并在文末追加「修订记录」（现象 + 改动网络号）；
3. **仅改 `scripts/*.py`** 重建并过 XSD 预检，按模式最小化重导（`route_b` 仅内部逻辑变则只重导 FB；`Static` 变重导 DB；接口变才备份重导 `Main`；`route_a` DB 增改先外部源再备份重导 `Main`，严禁提前编译）→ 编译至 **0 Error** → 输出根因对照与 2~3 条针对性回归测试步骤。

## 3. Classic HMI `100 ms` 变量表标准闭环

1. `ListHmiTagTables` + `ListHmiTags` + `CallTool("ExportHmiTagTable", {"softwarePath": "devices/HMI_1/HMI_RT_1", "tagTableName": "/默认变量表", "exportOptions": "WithDefaults", ...})` 读取真实连接名（默认 `HMI_连接_1`）与内部变量；
2. 编写 `scripts/build_hmi_tags_*.py`：剔除 `Time` 与纯内部中间位，**保留/自动恢复内部 `UInt` 型 `Tag_ScreenNumber`**（防 `模板_1` 报错），按类型克隆 `HMI_Tags_Template.xml`（`Bool`: `Binary/1`、`Int`: `Binary/2`）与 `HMI_Tags_Real_Template.xml`（`Real`: `IEEE754Float/4`），统一 `Symbolic`、`100 ms`、清空注释；
3. `CallTool("ImportHmiTagTable", ...)`（两阶段 `dryRun`, `folderPath="/"`, `overwrite=true`）→ `ListHmiTags` 回读 → `CompileHmiDiagnostics` 确认 **0 Error**。

## 4. 阶段完成交接

双侧 0 错误后**立即停止并交付**，简明输出：新工程/备份路径、变量表与块导入清单、离线 5 场景仿真与编译 **0 Error** 回执，并提醒用户在博途目视检查后按 `Ctrl + S` 手动保存。**除非用户在指令中明确点名需要 SFC 图、梯形图截图或 Word/PDF 报告，否则严禁自动进入阶段三 `plc-deliverable-pack`。**
