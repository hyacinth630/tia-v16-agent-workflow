---
name: plc-deliverable-pack
description: >-
  Use this skill after TIA Portal V16 PLC and HMI compilation reaches 0 errors to
  generate publication-grade engineering deliverables: IEC 61131-3 SFC diagrams
  (PNG & PDF), Word (.docx) or PDF reports, PLC program atlas/ladder views,
  mandatory 5-scenario PLCSIM test scripts, and clean pre-shipped handoff bundles
  without placeholder or privacy leaks.
---

# 博途 PLC 工程交付打包、SFC 绘图与验收文档（阶段三）

本技能用于将 **已编译通过（0 Error）** 的博途 PLC/HMI 工程，转化为可直接交付的工程报告、高清顺序功能图（SFC）与 PLCSIM 联合仿真验收剧本。

> **按需触发铁律**：仅当用户**明确要求**生成 SFC 图、梯形图/HMI 截图、Word/PDF 工程报告、考试答卷文档或 `.zap16` 归档时才执行本技能。若用户仅要求“全自动做完工程 / 交付博途成品”且未点名文档或截图，默认止步于阶段二 `plc-tia-build`（双侧 0 Error 编译），**严禁擅自生成大量梯形图截图与文档消耗数十分钟**。

## 1. 前置校验与单一真相源

- **零猜测地址铁律**：生成任何 I/O 表、SFC 图、Word 文档或测试剧本前，优先读取机器可读单一真相源 **`docs/<slug>_spec.json`**，并运行 `python -m tia_core.spec audit` 确认全链路 0 漂移，**严禁凭记忆编造 `%I`/`%Q`/`%M`/`%MW`/`%MD` 地址**；若阶段二已跑通 `tia_core.plc_sim.ScenarioSuite`，直接将实测通过记录附入验收报告。
- **编译前置核验**：交付前确认 PLC 与 HMI 均已达成 **0 Error**（如仍在开发态，先完成 `plc-tia-build`）。

## 2. 标准交付件（按需组合生成）

1. **高清 IEC 61131-3 顺序功能图（SFC）**：
   - 使用 `Pillow`（300 DPI A4 竖版，纯白底、钢蓝步框、双框初始步、赤陶铜连线、并行双横线 `===`、右侧地址-功能图例表）或 `matplotlib`（工程彩色分区风）确定性脚本同时导出 `.png` 与 `.pdf`，产物输出至 `docs/output_<slug>/`。
2. **博途程序结构图与梯形图视图（可选）**：
   - 博途在线附着时，调用 `tia-portal` MCP 的 `RenderPlcProgramAtlas` / `RenderPlcBlock` / `ShowWorkbenchLadder` 附入报告。
3. **Word（`.docx`）与 PDF 工程报告**：
   - 使用 `python-docx` 确定性脚本生成，包含：硬件与工程配置摘要、无冲突 I/O 与变量分配表、控制工艺与状态转换表 + 内嵌高清 SFC 图、块调用/DB 清单，以及**覆盖 5 类强制场景的 PLCSIM 验收用例表**（上电待机、参数防呆、完整标准循环、冲突执行器互锁、中途急停切断与二次循环）。

## 3. 交付前硬质检清单（Ship Gate）

1. **运行确定性交付门禁**：
   ```powershell
   python scripts/check_deliverable.py --dir docs/output_<slug> --all --plc-spec docs/<slug>_spec.json
   ```
   确认 0 占位符（覆盖 `.docx`/`.pdf`/`.pptx`/`.html` 正文与文件名）、0 重复草稿副本、0 跨产物地址漂移；
2. **视觉校验**：用 `read_file` 查看生成的 SFC PNG，确认中文字体无乱码、连线无穿字、地址与 `spec.json` 100% 一致；
3. **博途安全归档红线**：**绝不自动调用 `SaveProject`**；提醒用户在博途目视检查后按 **`Ctrl + S`** 手动保存；仅用户确认已保存且要求打包 `.zap16` 归档时，才调用 `ArchiveSavedProject`。
