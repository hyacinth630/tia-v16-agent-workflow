# TIA Portal V16 AI Agent Full-Stack Workflow (`tia-v16-agent-workflow`)

[![CI](https://img.shields.io/badge/CI-GitHub%20Actions-brightgreen)](#offline-quick-demo)
[![TIA Portal](https://img.shields.io/badge/Siemens-TIA%20Portal%20V16-009999)](#version-compatibility)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)

一套面向 **Siemens TIA Portal V16（S7-1500 / S7-1200 + Classic WinCC Basic/Comfort）** 的确定性 AI Agent 全自动工程流水线。  
将自然语言工艺需求一步打通至 **0 Error 双侧编译的博途工程、经过 5 场景逻辑仿真验证的 LAD/SCL 程序、经过 1:1 离线视觉验收的 SCADA 画面、以及无占位符泄露的交付文档**。

```mermaid
flowchart LR
    A["需求 / 工艺描述"] --> B["Stage 1: spec.json 真相源<br/>位级零重叠 + 白名单审计"]
    B --> C["tia_core SDK 确定性构建<br/>PLC/HMI Tags · LAD · SCL · HMI XML"]
    C --> D["离线四道门禁<br/>V16 XSD · 跨产物审计 · 虚拟PLC 5场景 · HMI 1:1看图"]
    D --> E["TIA Portal V16 导入与编译<br/>MCP + ImportHmiScreenV16.exe → 0 Error"]
    E --> F["人工目视检查 + Ctrl+S<br/>SFC图 · 报告 · 交付门禁"]
```

---

## 核心特性

- **单一真相源（SSOT）驱动 (`tia_core.spec`)**：以 `docs/<slug>_spec.json` 统一派生 PLC 变量表、Classic HMI 变量表、路线 A 独立 IEC DB `.scl` 源与 `docs/<slug>_spec.md`，内置 `python -m tia_core.spec audit` 跨产物零漂移核验。
- **20 份实测黄金模板 + `tia_core` 工程 SDK**：
  - 支持 **路线 A（纯 OB1 + 独立 `TON`/`TOF`/`TP`/`CTU`/`CTD` DB）** 与 **路线 B（独立 FB 多重背景 + S7-1200 自动剥离 `MemoryReserve` + `InstanceDB` + OB1 `<Call>`）**；
  - 完整覆盖模拟量 **`NORM_X` (`Normalize`) / `SCALE_X` (`Scale_X`) / `CONVERT` (`Convert`)**、扩展比较（`Ne`/`Ge(Real)`）、数学开方、上下沿与位域复位；
  - 内置 **原生 V16 SCL 块生成器与静态安全审计 (`tia_core.scl`)**：自动补全 IEC 多重背景 `{InstructionName; LibVersion}` 声明，自带模拟量标定、一阶滤波、离散 PID 与 `CASE ... ELSE` 兜底检查，突破 LAD 模板天花板。
- **直接解释执行 SimaticML XML 的离线虚拟 PLC (`tia_core.plc_sim`)**：零双写、零 Mock，直接逐扫描周期执行将要导入博途的 `Main.xml` / `FB_*.xml`，内置 `MB0`/`MB1` 时钟与每扫描周期安全互锁不变量监测，1 秒跑完 5 类 PLCSIM 场景。
- **Classic WinCC HMI 离线 1:1 双态预览与导入闭环 (`tia_core.hmi` / `tia_core.hmi_preview` + `ImportHmiScreenV16.cs`)**：
  - 覆盖 9 类基础/动画控件 + 3 类高级控件（`SymbolicIOField` 下拉列表、`Slider` 滑块、`ActivateScreen` 多画面切屏）；
  - 导入博途前离线渲染 2x 高清 **「待机态 + 运行/条件显隐态」双态 PNG**，自动检测越界、文字裁切、交互重叠与低对比度；
  - 附带开源 C# 工具 `scripts/ImportHmiScreenV16.cs`（2 秒本地编译），用 `ExportOptions.WithDefaults` 实测屏幕尺寸并绕过 V16 MCP 对 Classic 面板的尺寸误杀。
- **严苛安全红线**：两阶段 `dryRun`、覆写 `Main`/画面前强制备份、**全程永不自动调用 `SaveProject`**，编译 0 错误后交由用户在博途目视检查按 `Ctrl + S`。

---

## 用你的 AI Agent 一键部署（推荐）

本仓库采用 **Agent-First** 设计，适配 **Antigravity、Claude Code、Cursor、Codex CLI** 等任意支持 Shell/MCP 的 AI Agent。

把本仓库链接贴给你的 AI Agent，直接发送：

> **请克隆此仓库，并严格按照仓库根目录的 `SETUP_FOR_AGENT.md` 自动完成本机环境探测、依赖安装、本地编译 `ImportHmiScreenV16.exe`、Skill 安装与单元测试自检。**

Agent 会自动运行 [scripts/setup.py](./scripts/setup.py) 完成所有自动化配置，并清晰列出仅剩的手动步骤（如勾选博途 Openness 防火墙授权）。

> **跨 Agent 提速建议（适配 DeepSeek Harness / WorkBuddy / Claude Code / Cursor / Codex 等）**：
> - 仓库内置 [tia_core API 一页速查表](./skills/plc-tia-build/references/tia_core_api.md)，新 Agent 无需逐文件翻源码即可一次写出构建脚本；
> - `tia-portal` MCP 建议采用轻量核心工具集（避免在无懒加载的 Harness 中一次性暴露 300+ 工具导致推理变慢与重试）；
> - 阶段二构建与导入建议使用 **中档推理（Medium）**，日常只需博途工程时默认止步于双侧 0 Error 编译（不自动生成 SFC 与 Word 报告）。

---

## 手动快速上手与 1 秒离线体验

<a id="offline-quick-demo"></a>

### 1. 零博途依赖：1 秒体验完整离线流水线（Windows / Linux / macOS 通用）

即使当前机器**未安装西门子博途**，也可以立即克隆并运行内置的恒压供水全栈 Demo：

```bash
git clone https://github.com/hyacinth630/tia-v16-agent-workflow.git
cd tia-v16-agent-workflow
pip install -r requirements.txt

# 一键运行全栈离线演示（生成 spec.json/md、PLC/HMI Tags、LAD OB1、SCL PID、HMI XML、跨产物审计、虚拟PLC 5场景仿真、1:1 SCADA 预览图）
python examples/demo_analog_pump/build_demo.py

# 运行全套自动化测试
python -m unittest discover -s tests -v
```

### 2. 完整 Windows + TIA Portal V16 在线部署

前置要求：Windows 10/11 x64 + **Siemens TIA Portal V16**（含 STEP 7 Professional + WinCC Comfort/Basic + **TIA Portal Openness V16** + S7-PLCSIM V16），当前账号加入 **`Siemens TIA Openness`** 用户组，并配置好兼容 V16 的 `tia-portal` MCP 服务端。

```powershell
# 1. 自动安装依赖、调用系统 csc.exe 本地编译 ImportHmiScreenV16.exe 并跑全量测试
python scripts/setup.py --all

# 2. 按你使用的 AI Agent 安装 3 阶段工作流 Skill（antigravity / claude / codex / cursor）
python scripts/setup.py --install-skills antigravity

# 3. 写入匹配本机 TIA V16 路径的 .mcp.json
python scripts/setup.py --write-mcp --mcp-exe "C:\Path\To\TiaMcp.FoundationHost.exe"

# 4. 解压 Release 中的 Seed_1511C_TP700_v1.0.0.zip 到 seed_project/Seed_1511C_TP700/
#    （或参考 HANDOFF.md 3 分钟自建 CPU 1511C-1 PN + TP700 Comfort 种子工程）

# 5. 环境健康巡检
python scripts/check_env_health.py --require-online
```

---

<a id="version-compatibility"></a>

## 博途版本兼容性说明

| 目标版本 | 支持状态 | 说明与迁移指引 |
| :--- | :---: | :--- |
| **TIA Portal V16 + Classic WinCC** | **开箱即用（100%）** | 全部 20 份黄金模板、本地 V16 XSD、`ImportHmiScreenV16.cs` 与种子工程均针对 V16 实测闭环。 |
| **TIA Portal V17 ~ V20 + Classic 屏** | **低成本可适配** | ① 原生 SCL（`tia_core.scl`）几乎全版本通用；② LAD 仍沿用 `Interface/v4` & `FlgNet/v4`，替换模板 `<Engineering version>` 与 `PublicAPI\V17..V20` 路径、升级一次种子 `.ap16` 即可；③ 将 `ImportHmiScreenV16.cs` 改为引用目标版本的 `Siemens.Engineering.dll` 重新编译。 |
| **TIA Portal V15 / V15.1** | **需重采模板** | SimaticML 命名空间为旧版（`v2`/`v3`），且无法打开 `.ap16` 种子，需在 V15 中重新导出模板与种子。 |
| **WinCC Unified（MTP 面板）** | **仅 PLC 侧通用** | Unified 面板采用不同画面对象模型；Classic HMI 模板仅适用于 Comfort / Basic 面板。 |
| **纯离线模块（任意 OS）** | **全平台通用** | `spec.json` 真相源、`tia_core.scl`、`tia_core.plc_sim` 虚拟 PLC 仿真、`tia_core.hmi_preview` 离线渲染不依赖博途安装。 |

> **V16 Classic Openness 实测边界提醒**：Classic WinCC V16 Openness 不支持 XML 导出/导入 `AlarmView` / `TrendView`（OCX 复杂控件）。若工程需要报警或趋势页，请在博途手工拖放至独立副画面，主画面使用 `HmiScreenBuilder.add_nav_button()` 一键切屏联动。

---

## 目录结构

```text
tia-v16-agent-workflow/
├── AGENTS.md / CLAUDE.md         # 跨 Agent 通用工程总控协议
├── SETUP_FOR_AGENT.md            # AI Agent 自动部署说明书
├── HANDOFF.md                    # 博途 V16 实战踩坑全书
├── tia_core/                     # 公共工程 SDK（config / xml_utils / tags / lad / scl / spec / plc_sim / hmi / hmi_preview）
├── templates/                    # 20 份 V16 黄金模板（零硬编码隐私）
├── skills/                       # 3 阶段标准化 Skill（plc-spec-grill / plc-tia-build / plc-deliverable-pack）
├── scripts/                      # setup.py · ImportHmiScreenV16.cs · clone_seed_project.py · check_env_health.py · check_deliverable.py
├── examples/demo_analog_pump/    # 免博途 1 秒跑通的全栈离线示例
└── tests/                        # 自动化单元测试 + GitHub Actions CI
```

## 许可与声明

- 本项目源码基于 [MIT License](./LICENSE) 开源。
- 本仓库**不包含**任何西门子专有软件、DLL（`Siemens.Engineering.dll`）或第三方 MCP 闭源可执行文件；所有自动化脚本遵循“绝不自动保存工程、覆写前强备份”原则，上线现场设备前请务必在博途与实机环境中完成人工安全审核。
