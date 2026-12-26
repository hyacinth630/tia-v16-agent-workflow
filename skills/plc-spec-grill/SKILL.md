---
name: plc-spec-grill
description: >-
  Use this skill when the user starts a new Siemens TIA Portal V16 PLC/HMI project,
  shares a homework/exam prompt, process description, or draft logic, and needs
  requirement interrogation (grill-me), electrical safety & address-overlap auditing,
  template whitelist verification, and a locked docs/*_spec.md specification before
  building. Also used for Stage 1 auto-spec generation when invoked under one-shot
  plc-auto mode.
---

# PLC / HMI 规格访谈、防坑审查与 Spec 锁死（阶段一）

本技能负责在写任何博途代码之前，把模糊需求一次性压实为无歧义、零地址冲突、100% 落在模板能力边界内的 `docs/<slug>_spec.md`，彻底避免做到一半返工“方案 B 升级”。

## 1. 严禁越权边界（交互规格模式）

- **交互模式（默认）**：严禁调用任何 `tia-portal` MCP 写工具，严禁在 `scripts/` 或 `build/` 写入文件，未经用户明确回复“确认”严禁提前落盘 `docs/*_spec.md`。
- **一键全自动模式（`plc-auto`）**：若用户明确要求“一键全自动交付 / `/plc-auto`”，允许跳过人工确认直接落盘 `docs/auto_<slug>_spec.md` 并移交 `plc-tia-build`，但**仍必须通过本技能第 3 节静态审计**。

## 2. 6 问锁死清单（Grill-Me 需求逼问）

收到新题或模糊需求时，先补齐以下 6 项未明确决策（已明确项直接跳过，不重复发问；推荐项置顶）：

1. **交付模式**：`四段式可控模式`（默认零注释，逐段确认） vs `一键全自动 plc-auto`（免确认直通 + 完整 `zh-CN` PLC 变量/程序段注释 + 现代浅色 SCADA 画面）。
2. **PLC 架构**：`route_b`（默认：独立 FB + 背景 DB + `Main [OB1]` 连线） vs `route_a`（纯 `Main [OB1]` 工步状态机 + 独立 `TON`/`CTU` 单背景 DB；`plc-auto` 默认用 `route_a`）。
3. **硬件基线**：默认 `TIA Portal V16 + CPU 1511C-1 PN (MB0/MB1, DQ 0, Optimized) + TP700 Comfort (800×480, HMI_连接_1)`；是否需向下兼容 `S7-1200 V4.4` / `KTP700 Basic PN`？
4. **安全极性与互锁**：硬件急停/停止是否按默认常闭（NC），HMI 触摸屏按钮是否显式按常开（NO）？冲突执行器（正反转、进水/排水、东西/南北绿灯等）互斥逻辑是什么？
5. **HMI 范围**：仅 PLC、PLC + 100ms HMI 变量表、还是同时生成 `/根画面` SCADA（含实时倒计时、参数防呆红弹窗与动画）？
6. **最终交付物**：仅博途工程，还是需要同步出高清 SFC 顺序功能图、课程/考试 Word/PDF 文档（便于后续衔接 `plc-deliverable-pack`）？

## 3. 强制前置审计（落盘前必须逐项通过）

在输出确认稿或落盘 Spec 前，必须核对 [模板与指令白名单](./references/templates_whitelist.md)（模板优先查当前工作区 `templates/`，缺失回退 `templates\`）：

1. **指令/控件白名单门禁**：确认全部拟用 PLC 指令与 HMI 控件均已被 20 份黄金模板（或 `tia_core.scl` 原生 SCL 路径）覆盖；3 输入加/乘与 3+ 路并联拆成两级 2 输入 `Add`/`Mul`/`O(Card=2)`。如需求超出白名单（如 `CTUD`/`CALCULATE`/`Gauge` 或 V16 Classic Openness 不支持 XML 导出的 OCX 控件 `AlarmView`/`TrendView`），立即在回复顶部醒目说明替代方案（改用 `tia_core.scl` 或手工建副画面 + `ActivateScreen` 导航按钮）或列出需补采样板，**严禁手猜 XML**。
2. **电气与安全防坑审查**：
   - 防双普通线圈 `=`；禁对同一变量混用 `=` 与 `S/R`；`route_b` 严格分离「状态机跳转」与「单线圈输出映射」；
   - `TON`/`CTU` 无条件扫描防跳过复位；跨网络触点读 `CTU` 到达位必须标 **`.QU`**；
   - 边沿位（`PContact`/`NContact`/`R_TRIG`/`F_TRIG`）独立分配，严禁放 `Temp`；
   - `Real` 常量必带 `.0`；开方/除法必设合法门控标志位防 `NaN`；顺序控制必有急停/停止绝对优先切断与归零。
3. **位级地址零重叠校验**：
   - `CPU 1511C-1 PN` 保留 `MB0`（时钟）与 `MB1`（系统），用户 `M` 位建议 `%M20.0` 起、`Int` `%MW` 偶对齐（如 `%MW100` 起）、`Real`/`Time` `%MD` 严格 `+4` 对齐；
   - 用位级集合 `(area, byte, bit)` 核验所有 `%I`/`%Q`/`%M`/`%MW`/`%MD` 零重叠（自动模式下用 Python 脚本跑断言）。

## 4. 单一真相源 `docs/<slug>_spec.json` 与 `docs/<slug>_spec.md` 标准落盘格式

- **优先落盘机器可读真相源 `docs/<slug>_spec.json`**（符合 `tia_core.spec.ProjectSpec` 结构，含硬件、IEC DB、全量 `tags`、程序段清单与 5 类验收场景），再调用 `spec.render_markdown(Path("docs/<slug>_spec.md"))` 自动生成完全一致的人类可读规格书，**从根源杜绝文档与脚本地址/数量漂移**。
- 聊天框讲解时可用简明 ASCII 梯形图辅助理解，但**写入 `.md` 文件内严禁出现任何 ASCII 梯形图**。
- 交互四段式下 `.md` 严格维持**纯零标题、零注释**（变量表去掉说明列，网络清单无注释）；`plc-auto` 下带完整中文变量注释与程序段标题/功能注释。
- 文件顶部必含 YAML 模式头（供 `plc-tia-build` 自动解析）：

```yaml
---
workflow: standard # 或 plc-auto
build_mode: route_b # 或 route_a
preserve_plc_tag_comments: false # plc-auto 设为 true
preserve_network_titles_and_comments: false # plc-auto 设为 true
hardware_plc: "PLC_1 [CPU 1511C-1 PN]"
hardware_hmi: "HMI_1 [TP700 Comfort]"
---
```

- 固定 5 节正文：
  1. **环境、模式与块声明**（目标块、背景 DB、`Main [OB1]`、HMI 范围）；
  2. **外部 PLC 全局变量与 I/O 分配表**（`route_b` 附 FB 引脚映射与 `OpenCon` 标注；含 HMI 时附 `100 ms` HMI 映射清单，剔除 `Time`）；
  3. **接口 / 独立 DB 清单**（`route_b` 写 FB `Input`/`Output`/`InOut`/`Static`/`Temp`；`route_a` 写纯 ASCII 独立 `TON`/`CTU` 单背景 DB 清单）；
  4. **控制工艺与状态转换表**（含急停切断、互锁、参数防呆与倒计时规则）；
  5. **逐段结构化布尔逻辑清单**（按 `Network 1..N` 写精确 `AND`/`OR` 支路、指令名与符号名）。

落盘完成后，输出 `docs/<slug>_spec.json` 与 `docs/<slug>_spec.md` 绝对路径，提示进入阶段二（切 **Neon Medium / Orchestrator** 启用 `plc-tia-build`）。
