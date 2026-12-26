# TIA Portal V16 自动化工作流《环境部署与实战踩坑手册》

> 本手册记录在全新 Windows 机器或新 AI Agent（Antigravity、Claude Code、Cursor、Codex CLI 等）上部署本仓库所需的全部前置依赖、`tia-portal` MCP 调用习惯、V16 XSD 预检链路与一线实战踩坑清单。
>
> 工程规范与执行红线请配合阅读根目录 [AGENTS.md](./AGENTS.md)（与 [CLAUDE.md](./CLAUDE.md) 内容完全一致）；自动部署步骤请见 [SETUP_FOR_AGENT.md](./SETUP_FOR_AGENT.md)。

---

## 1. 前置软硬件与运行环境

### 1.1 西门子博途 V16 环境

| 组件 | 要求 | 说明 |
| :--- | :--- | :--- |
| 操作系统 | Windows 10 / 11 (x64) | TIA Portal Openness 为 Windows `.NET` 本地机制；离线设计/仿真/预览模块支持跨平台 |
| TIA Portal | **Siemens TIA Portal V16** | 默认自动按环境变量 `TiaPortalLocation` → 注册表 → `C/D/E/F` 盘探测 |
| 必装软件包 | STEP 7 Professional V16 + WinCC Basic/Comfort/Professional V16 + **TIA Portal Openness V16** + **S7-PLCSIM V16** | 缺失 Openness 将无法附着；Classic WinCC 用于 `TP700 Comfort` / `KTP700 Basic PN` |
| 默认硬件基准 | **`PLC_1 [CPU 1511C-1 PN]`**（开启 `MB0`/`MB1`，板载 DQ 起始 `%Q0.0`，`Optimized`）+ **`HMI_1 [TP700 Comfort]`**（`800×480`，`HMI_连接_1`） | 种子工程存放位置：`seed_project/Seed_1511C_TP700/Seed_1511C_TP700.ap16`；支持按需向下兼容 S7-1200 V4.4 / `KTP700 Basic PN` |
| 本地 XSD 路径 | `<TIA_INSTALL>\PublicAPI\V16\Schemas` | 核心文件：`SW.InterfaceSections_v4.xsd`、`SW.PlcBlocks.LADFBD_v4.xsd` |
| Windows 权限 | 当前登录账号必须加入本机 **`Siemens TIA Openness`** 用户组 | 首次接入博途会弹出 Openness 访问授权框，选 **“全是 / Yes to all”** |

### 1.2 自建默认种子工程（3 分钟手建替代方案）

若未使用 Release 中的 `Seed_1511C_TP700_v1.0.0.zip`，可在博途 V16 中新建工程 `Seed_1511C_TP700`：
1. 添加 PLC：`CPU 1511C-1 PN`（命名 `PLC_1`），在「设备组态 → 属性 → 系统和时钟存储器」勾选启用 `MB1`（系统）与 `MB0`（时钟），确认板载 `DQ` 起始地址为 `0`；
2. 添加 HMI：`TP700 Comfort`（命名 `HMI_1`），通过 PROFINET 与 `PLC_1` 建立 HMI 连接（默认 `HMI_连接_1`）；
3. 保存关闭后将整个 `Seed_1511C_TP700` 目录放入 `seed_project/Seed_1511C_TP700/`。

### 1.3 本地编译 Classic HMI 导入器（`ImportHmiScreenV16.exe`）

由于部分 V16 MCP 适配器的 `ImportHmiScreen` 会对 Classic 面板触发 `classic-screen-size-unverifiable` 误杀，本仓库提供开源 C# 导入器源码 [scripts/ImportHmiScreenV16.cs](./scripts/ImportHmiScreenV16.cs)，通过 Windows 内置 `.NET 4.x x64 csc.exe` 一键本地编译（无需安装 Visual Studio 或额外 SDK）：

```powershell
python scripts/setup.py --build-importer
```

- 预检：`scripts\ImportHmiScreenV16.exe --xml build\HMI_Screen_<slug>.xml --hmi HMI_RT_1 --dry-run`
- 备份并覆写导入：`scripts\ImportHmiScreenV16.exe --xml build\HMI_Screen_<slug>.xml --hmi HMI_RT_1 --backup build\backup_root.xml`
- 安全保障：自动以 `ExportOptions.WithDefaults` 导出目标屏实测 `<Width>x<Height>` 防闪退，**绝不调用 `Project.Save()`**。

---

## 2. `tia-portal` MCP 关键调用铁律

1. **两阶段 Dry-Run 写操作协议**：所有带 `dryRun` 的写/导/编译工具，先 `dryRun=true` 获取 `expectedPlanHash` 与 `expectedProjectFile`，再以完全一致的业务参数 `dryRun=false, confirm=true` 执行。
2. **`softwarePath` 精准对齐**：传 `GetProjectTree` 返回的软件节点（如 `PLC_1`、`devices/HMI_1/HMI_RT_1`），**绝不传站点名**。
3. **特殊参数提醒**：
   - `ListPlcTags` 必填 `plc` + `table`（非 `softwarePath`）；
   - `ExportPlcBlock` 的 `exportDirectory` 必须是 `outputRoot` 下新建的**空子目录**（工具永不覆盖已存在文件）；
   - `CompileHmiDiagnostics` 仅需 `softwarePath`；
   - `ExportHmiScreen` 必带 `exportOptions="WithDefaults"`。

---

## 3. 博途 V16 实战踩坑速查（Top 14）

1. **克隆种子严禁改内层 `.ap16` 文件名**：改名会破坏 TIA 内部元数据校验；`scripts/clone_seed_project.py` 已内置防篡改保护。
2. **S7-1200 兼容性**：向下兼容 S7-1200 时必须选固件 **V4.0+**（推荐 V4.4）才能跑 PLCSIM V16；生成 FB XML 时自动剥离 S7-1500 专属属性 `<MemoryReserve>`（`tia_core.build_fb_xml(..., target_cpu="S7-1200")` 已内置）。
3. **跨 CPU 覆写 `Main [OB1]` 接口同步**：写入前先备份原 `Main` 到 `build/backup_Main.xml`，克隆目标 CPU 原生 `<Sections>` 并剥离注释。
4. **`Real` 浮点三连坑**：`%MD` 严格 `+4` 对齐；LAD `Real` 字面常量必带小数点（`0.0`/`2.0`）；Classic HMI `Real` 变量必须用 `Coding="IEEE754Float", Length="4"`。
5. **指令真实 XML 节点名差异（严禁手猜）**：
   - `NORM_X` 真实节点名为 **`Normalize`**，引脚为小写 `min`/`value`/`max`/`out`；
   - `SCALE_X` 真实节点名为 **`Scale_X`**，引脚为小写 `min`/`value`/`max`/`out`；
   - `CONVERT` 真实节点名为 **`Convert`**；
   - `Move` 输出引脚为 **`out1`**（非 `out`）；比较指令使能输入为 **`pre`**；`Sub`/`Div` 无 `Card` 属性；`Sqrt` 用 `SrcType="Real"`。
6. **路线 A 独立 IEC DB 三连坑**：
   - V16 Openness 拒绝 XML 直导 `TON`/`TOF`/`TP`/`CTU`/`CTD` 单背景 DB，固定走纯 ASCII 无 BOM `.scl` 外部源生成；
   - `GenerateBlocksFromExternalSource` 报 `OUTCOME_UNKNOWN` 时**严禁重试**，调 `GetPlcBlockScopes` 核验 `系统块/程序资源` 已出现后删除临时源；
   - **生成 DB 后、导入 `Main` 前严禁提前编译**，否则博途会自动回收未引用 DB 导致 `Missing instance DB.`。
7. **计数器跨网络触点成员名**：`CTU` 跨网络触点必须用 **`.QU`**，`CTD` 必须用 **`.QD`**（直接写 `.Q` 会编译报错，`tia_core.lad` 与 `tia_core.plc_sim` 均已内置硬拦截）。
8. **SimaticML 线序与防 `ns0:`**：`Powerrail` 与多目标扇出连线的 `NameCon` 必须按 `<Parts>` 声明顺序排列（`tia_core.FlgNetBuilder` 自动排序）；克隆命名空间节点必须先剥离 Clark 前缀防止 `ns0:`。
9. **FB 多重背景去 `#`**：FB 内 `LocalVariable` 写 `inst_T1`（不带 `#`），`<Instance>` 直接包 `<Component>`（不包 `<Symbol>`）。
10. **Classic HMI `Tag_ScreenNumber` 保护**：`模板_1` 依赖内部 `UInt` 型 `Tag_ScreenNumber`，重写变量表时必须保留或从 `HMI_Tags_Template.xml` 恢复（`tia_core.build_hmi_tag_table` 已内置自动恢复）。
11. **Classic HMI 画面导入并发互斥**：运行 `ImportHmiScreenV16.exe` 前必须先 `DisconnectPortal`，导入后再 `ConnectPortal` + `AttachOpenProject` + `CompileHmiDiagnostics`。
12. **Classic HMI `Button` 与 `ActivateScreen` 标签差异**：按钮事件普通变量参数用 `<LinkList><Value TargetID="@OpenLink">`（非 `<Tag>`）；而 `ActivateScreen` 的 `Screen name` 参数是**目标画面名**，不是 HMI 变量。
13. **Classic HMI 几何与富文本约束**：`Circle` 须满足 `Width == Height` 且 `Radius == Width // 2`；`IOField` 须满足 `FieldLength == len(FormatPattern)`；显示文本必须构造真实 XML `<Text><body><p>...</p></body></Text>` 严禁转义为 `&lt;body&gt;`；按钮 `TextOff`/`TextOn` 均须非空。
14. **V16 Classic Openness OCX 控件边界**：`AlarmView` 与 `TrendView` 属于 Classic WinCC OCX 复杂控件，V16 Openness 不支持 XML 导出/导入；建议在博途手工放至独立副画面，主画面用 `HmiScreenBuilder.add_nav_button()` 一键切屏联动。
