# 博途 V16 黄金模板库与指令/控件白名单（v1.0.0 封版 · 20 份）

模板优先从当前工作区 `templates/` 读取；缺失时自动回退至 `templates\`。

## 1. 20 份黄金模板索引

| 模板文件 | 适用模式 | 覆盖结构 / 指令 / 类型 | 关键使用要点 |
| :--- | :--- | :--- | :--- |
| `FB_LAD_Template.xml` | `route_b` | `SW.Blocks.FB`、`Interface/v4`、`FlgNet/v4`：`Contact`/`Contact(Negated)`、`O(Card=2)`、`PContact`、`Coil`/`SCoil`/`RCoil`、`TON` v1.0、`CTU` v1.0、`Eq(Int)`、`Move(Card=1)` | 目标 S7-1200 必剥离 `MemoryReserve`；FB 多重背景 `<Instance Scope="LocalVariable">` 去 `#` |
| `FB_InstanceDB_Template.xml` | `route_b` | `SW.Blocks.InstanceDB`（仅 `Input`/`Output`/`InOut`/`Static`，无 `MemoryReserve`） | FB 之后、OB1 之前导入；`ListPlcBlocks` 查重分配 `<Number>` |
| `OB1_CallFB_Template.xml` | `route_b` | `SW.Blocks.OB`、`Call`/`CallInfo(FB)`/`Instance(GlobalVariable)`、`Parameter` | 同步 `backup_Main.xml` 接口；清空 `"Main Program Sweep (Cycle)"` |
| `OB1_PureLAD_Template.xml` | `route_a` | `SW.Blocks.OB`、全局触点/线圈/`SCoil`/`RCoil`、`TON`/`CTU` 单背景 DB | 清空模板自带网络标题与默认块标题 |
| `OB1_Math_Template.xml` | `route_a` / 数学 | `Gt`/`Lt`/`Le(Real)`、`Add(Card=2)`、`Sub`、`Mul(Card=2)`、`Div`、`Sqrt(Real)`、`Move(Card=1)` | 3 输入加/乘拆两级 2 输入；`Real` 常量必带 `.0` |
| `OB1_TimeMove_Eq_Template.xml` | `route_a` / 配方定时 | `Eq(Int)`、`Move(Card=1)`（`TypedConstant` `Time`）、`TON` v1.0 动态 `PT` | 工步编号状态机与可变定时首选样板 |
| `OB1_Mixer_Edge_Template.xml` | `route_a` / 比较边沿 | `Add(Card=2)`、`Sub`、`Lt`/`Gt`/`Le`/`Ge(Int)`、`Move`、`PContact`、`NContact`、`RBitfield` | 整数比较、加减、上下沿与位域批量复位 |
| `OB1_Traffic_Int_Template.xml` | `route_a` / 倒计时 | `Add(Card=2)`、`Sub(Int)`、`Lt`/`Gt`/`Le`/`Ge(Int)`、`Move`、`PContact`、`RBitfield` | 各阶段实时倒计时引擎参考样板 |
| `OB1_Ext_Analog_Template.xml` | `route_a` / 模拟量扩展 | `TOF` v1.0、`TP` v1.0、`CTD` v1.0（`CD`/`LD`/`PV`/`CV`）、`Ne(Int/Real)`、`Ge(Real)`、`Normalize`（`NORM_X`）、`Scale_X`（`SCALE_X`）、`Convert`（`CONVERT`） | `NORM_X` 真实节点名为 `Normalize`（小写 `min`/`value`/`max`）；`SCALE_X` 为 `Scale_X`；跨网络读 `CTD` 到达位用 **`.QD`** |
| `DB_TON_Template.scl` | `route_a` | 纯 ASCII `DATA_BLOCK "{{DB_NAME}}"`（`TON_TIME` v1.0） | 外部源批量生成独立 `TON` DB（归入 `系统块/程序资源`） |
| `DB_TOF_Template.scl` | `route_a` | 纯 ASCII `DATA_BLOCK "{{DB_NAME}}"`（`TOF_TIME` v1.0） | 外部源批量生成独立 `TOF` 关断延时 DB |
| `DB_TP_Template.scl` | `route_a` | 纯 ASCII `DATA_BLOCK "{{DB_NAME}}"`（`TP_TIME` v1.0） | 外部源批量生成独立 `TP` 脉宽脉冲 DB |
| `DB_CTU_Template.scl` | `route_a` | 纯 ASCII `DATA_BLOCK "{{DB_NAME}}"`（`CTU_INT` v1.0） | 跨网络触点引用到达位必须用 **`.QU`** |
| `DB_CTD_Template.scl` | `route_a` | 纯 ASCII `DATA_BLOCK "{{DB_NAME}}"`（`CTD_INT` v1.0） | 跨网络触点引用到达位必须用 **`.QD`** |
| `PLC_Tags_Template.xml` | 公共（零注释） | `SW.Tags.PlcTagTable`（空注释） | 四段式流程默认零注释全局 PLC 变量表 |
| `PLC_Tags_Comment_Template.xml` | 公共（中文注释） | `SW.Tags.PlcTagTable`（含 `MB0`/`MB1` + `zh-CN` 注释节点） | `plc-auto` 或显式开启中文注释时使用 |
| `HMI_Tags_Template.xml` | 公共 HMI | `Bool`(`Binary`/`1`)、`Int`(`Binary`/`2`)、内部 `UInt` `Tag_ScreenNumber_1` | 必保留/恢复内部 `UInt` `Tag_ScreenNumber` 防 `模板_1` 报错 |
| `HMI_Tags_Real_Template.xml` | 公共 HMI | `Real`(`IEEE754Float`/`4`, `Symbolic`, `100 ms`) | 避免误用 `Binary` 编码导致浮点编译错误 |
| `HMI_Screen_KitchenSink.xml` | HMI 基础画面 | 9 类 12 种子控件：`Rectangle`(静/水平/垂直位移)、`Circle`(变色)、`TextField`(静/显隐)、`Button`(点动/切换)、`IOField`(Int/Real/只读显隐)、`Bar` | 必须从目标屏 `ExportHmiScreen(WithDefaults)` 继承真实宽高与外壳 |
| `HMI_Screen_Advanced_KitchenSink.xml` | HMI 高级/多屏 | 3 类高级控件与多屏切屏：`SymbolicIOField`（绑定 `TextList` 下拉）、`Slider`（垂直/水平滑块）、`Button`（`Click -> ActivateScreen` 切屏事件） | `ActivateScreen` 参数 `Screen name` 为目标画面名（非 HMI 变量）；通过 `tia_core.HmiScreenBuilder` 的 `add_nav_button` / `add_symbolic_io_field` / `add_slider` 直接调用 |

## 2. 边界与替代路径（严禁手猜未采集 XML）

- **LAD XML 仍未采集指令**：`CTUD`、`CALCULATE`、3+ 输入 `ADD`/`MUL`（拆成两级 2 输入即可）、STL、S7-GRAPH。
  > **SCL 无模板直通路径**：复杂算法、数组配方、一阶滤波、离散 PID 或任意扩展运算，直接使用 `tia_core.scl` 生成原生 V16 `.scl` 外部源（经 `audit_scl_source` 静态安全检查后走 `ImportPlcExternalSource` + `GenerateBlocksFromExternalSource`），不受 LAD XML 模板白名单限制。
- **Classic WinCC V16 Openness 实测 API 边界（非模板漏采）**：
  - `AlarmView`（报警视图）与 `TrendView`（趋势视图）属于 Classic WinCC OCX 复杂控件，**博途 V16 Openness 在 `Export` 时会直接跳过且不支持 XML 导入**。
  - **推荐工程解法**：在博途手工拖放一个只含 `AlarmView` / `TrendView` 的副画面（如 `/Screen_Alarms`、`/Screen_Trends`），主画面全部由 `tia_core.HmiScreenBuilder` 自动生成，并用已解锁的 **`add_nav_button(..., target_screen="Screen_Alarms")`** 一键切屏联动。
- **其余未采集基础图形**：`Gauge`、`Switch`、`Line`/`Polygon`、外部未注册图形控件。
