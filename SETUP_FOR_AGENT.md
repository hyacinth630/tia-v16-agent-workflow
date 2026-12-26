# AI Agent 自动部署指南（`SETUP_FOR_AGENT.md`）

> 本文件专为 **Antigravity、Claude Code、Cursor、Codex CLI** 等 AI Agent 编写。当你被用户要求部署本仓库到本机环境时，请严格按以下 6 步顺序执行，**绝不编造路径、绝不自动调用 `SaveProject`、绝不下载来历不明的 `.exe`**。

---

## Step 1：只读探测本机环境

在仓库根目录运行只读探测（JSON 模式）：

```powershell
python scripts/setup.py --check-only --json
```

读取返回结果中的：
- `python_ok`（要求 `>= 3.10`）
- `packages`（`lxml`、`Pillow`、`python-docx`、`pypdf`）
- `tia_portal_v16.root`、`engineering_dll`、`schemas_dir`、`csc_exe`
- `local_assets.hmi_importer_exe`、`seed_project_ap16`、`mcp_json`

---

## Step 2：安装 Python 依赖与本地编译 Classic HMI 导入器

- 若任意 Python 包缺失，运行：
  ```powershell
  python scripts/setup.py --install-deps
  ```
- 若当前为 Windows 且探测到 `tia_portal_v16.engineering_dll`（若博途装在非常规盘符，请询问用户路径并传 `--tia-root`），现场调用系统自带 `.NET 4.x csc.exe` 编译 `scripts/ImportHmiScreenV16.exe`：
  ```powershell
  python scripts/setup.py --build-importer
  ```

---

## Step 3：安装 3 阶段工作流 Skill 到当前 Agent

根据你当前运行的 Agent 平台执行对应命令：

- **Antigravity**：`python scripts/setup.py --install-skills antigravity`
- **Claude Code**：`python scripts/setup.py --install-skills claude`
- **Codex CLI**：`python scripts/setup.py --install-skills codex`
- **Cursor**：`python scripts/setup.py --install-skills cursor`

同时确保在后续任务中遵循根目录 [AGENTS.md](./AGENTS.md)（与 [CLAUDE.md](./CLAUDE.md) 同步）及 [HANDOFF.md](./HANDOFF.md)。

---

## Step 4：配置 `tia-portal` MCP 与种子工程（需用户配合项）

1. **MCP 配置**：向用户询问本机 `TiaMcp.FoundationHost.exe`（或兼容的 TIA V16 MCP Server）路径；若用户已提供路径，运行：
   ```powershell
   python scripts/setup.py --write-mcp --mcp-exe "<用户提供的可执行文件路径>"
   ```
   （提醒用户按其所用 IDE/Agent 将 `.mcp.json` 加载并重启 MCP 生效；首次连接博途时在 Openness 防火墙弹窗点 **“全是 / Yes to all”**。）
   > **跨平台性能红线**：请务必使用轻量 Lite 工具集（如默认 `TiaMcp.FoundationHost.exe` 核心工具 + `CallTool`），**切勿在不支持工具懒加载的 Agent 中一次性全量挂载 300+ MCP 工具**，否则会大幅拉高每轮推理耗时并触发 API 重试。
2. **默认种子工程**：检查 `seed_project/Seed_1511C_TP700/Seed_1511C_TP700.ap16` 是否存在。
   - 若缺失，提示用户从本仓库 GitHub Release 下载 `Seed_1511C_TP700_v1.0.0.zip` 解压至 `seed_project/Seed_1511C_TP700/`（**严禁重命名内层 `.ap16`**），或按 `HANDOFF.md` 在博途 V16 新建空白 `CPU 1511C-1 PN (MB0/MB1, DQ 0) + TP700 Comfort (HMI_连接_1)` 工程。

---

## Step 5：运行全栈离线 Demo 与自动化回归测试

```powershell
python examples/demo_analog_pump/build_demo.py
python -m unittest discover -s tests -v
python scripts/check_env_health.py --json
```

确认：
- 单元测试 100% 通过（有本地 TIA V16 时自动启用官方 V16 XSD 校验；无博途时离线测试同样 100% 通过）；
- `examples/demo_analog_pump/out/preview_demo_analog_pump.png` 生成成功（可用 `read_file` 抽查视觉渲染）。

---

## Step 6：向用户汇报就绪状态

清晰汇报：
1. 离线能力（`offline_ready`）与在线博途能力（`online_tia_ready`）状态；
2. 单元测试与 Demo 5 场景仿真通过回执；
3. 尚未完成的手动前置项（如有：Openness 用户组、MCP 路径、种子工程解压），以及一条可直接开干的示例指令（如：“帮我用一键全自动做一个双液位混合搅拌机控制工程，只跑阶段二工程与编译，不生成报告和截图”）。
4. **跨 Agent 极速执行提示**：后续接任务时直接查阅 `skills/plc-tia-build/references/tia_core_api.md`（禁止逐个翻查 `tia_core/*.py`）、严禁逆向种子工程旧 `Main`、阶段二执行推荐使用**中档推理（Medium）**并批量并行调用工具，未点名文档/截图时默认止步于双侧 0 Error 编译。
