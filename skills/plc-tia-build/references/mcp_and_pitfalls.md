# `tia-portal` MCP 参数习惯、血泪踩坑与公共 SDK 速查

## 1. MCP 工具高频参数与隐藏工具清单

- **`softwarePath` 严禁传站点名**：统一传 `PLC_1` 或 `devices/HMI_1/HMI_RT_1`，绝不传站点全称。
- **特殊参数名提醒**：
  - `ListPlcTags` 必填参数是 `plc` + `table`（非 `softwarePath`）；
  - `CompileHmiDiagnostics` 只需 `softwarePath`（无需 `dryRun`/`confirm`）；
  - `ExportPlcBlock` 的 `exportDirectory` 必须是 `GetSessionState.data.outputRoot` 下新建的**空子目录**。
- **通过 `CallTool(name, arguments)` 调用的扩展工具**：
  - `GetPlcBlockScopes` / `ListPlcSystemGroups`：核验 `系统块/程序资源` 下的独立 IEC DB；
  - `ListHmiConnections` / `ExportHmiTagTable` / `ImportHmiTagTable` / `ListHmiScreenPaths` / `ExportHmiScreen`（必带 `exportOptions: "WithDefaults"`）。

## 2. Top 10 高频踩坑速查

1. **`GenerateBlocksFromExternalSource` 报 `OUTCOME_UNKNOWN`**：勿重试，调 `GetPlcBlockScopes` 确认 DB 已在 `系统块/程序资源`，随即 `DeletePlcExternalSource`。
2. **路线 A 提前编译回收 DB**：外部源生成 DB 后、导入 `Main [OB1]` 前严禁编译。
3. **`CTU`/`CTD` 跨网络触点**：分别写 **`.QU`** / **`.QD`**（绝不写 `.Q`）。
4. **模拟量指令真实节点名**：`NORM_X`→`Normalize`、`SCALE_X`→`Scale_X`、`CONVERT`→`Convert`（引脚 `min`/`value`/`max`/`out` 全小写）。
5. **S7-1200 `MemoryReserve` 与多重背景 `#`**：切 S7-1200 自动剥离 `MemoryReserve`；`LocalVariable` 去 `#` 且 `<Instance>` 直接包 `<Component>`。
6. **`Real` 三连坑**：`%MD` +4 对齐、字面常量带 `.0`、HMI 用 `IEEE754Float/4`。
7. **防 `ElementTree` `ns0:` 污染**：统一调用 `tia_core.xml_utils.strip_ns_clone` 与 `serialize_xml_crlf`。
8. **Classic HMI `Tag_ScreenNumber`**：重写变量表必保留/恢复内部 `UInt` `Tag_ScreenNumber`。
9. **Openness V16 并发互斥**：跑 `ImportHmiScreenV16.exe` 前先 `DisconnectPortal`，导入后重连编译。
10. **V16 Classic Openness OCX 限制**：`AlarmView`/`TrendView` 不支持 XML 导进导出，采用手工副画面 + `add_nav_button()` 切屏。

## 3. 首选公共内核 `tia_core/` 与参考示例

- **首选公共内核 `tia_core/`**（运行 `python -m unittest discover -s tests` 验证）：
  - `tia_core.config`：零硬编码探测 `templates/`、TIA V16 `Schemas`、种子工程、`ImportHmiScreenV16.exe`；
  - `tia_core.spec`：单一真相源 `spec.json` 驱动（`python -m tia_core.spec generate` / `audit`）；
  - `tia_core.tags`：`TagSpec` + `build_plc_tag_table` + `build_hmi_tag_table` + `build_iec_db_scl`（支持 `TON`/`TOF`/`TP`/`CTU`/`CTD`）；
  - `tia_core.lad`：`FlgNetBuilder`（统一路线 A/B、`Powerrail`/扇出线序自动对齐、全套 20 模板指令与 V16 XSD 审计）；
  - `tia_core.scl`：原生 V16 SCL 块生成器与静态安全审计（支持模拟量标定、滤波、离散 PID、`CASE...ELSE`）；
  - `tia_core.plc_sim`：离线虚拟 PLC 引擎（直接解释执行 SimaticML XML，支持 5 场景 `ScenarioSuite`）；
  - `tia_core.hmi` + `tia_core.hmi_preview`：12 类控件声明式 `HmiScreenBuilder` + 离线双态 PNG 预览与排版 Linter。
- **完整全栈可运行参考示例**：`examples/demo_analog_pump/build_demo.py`（一键串联 `spec.json`、LAD、SCL、HMI、跨产物审计、虚拟 PLC 5 场景仿真与 1:1 渲染预览）。
