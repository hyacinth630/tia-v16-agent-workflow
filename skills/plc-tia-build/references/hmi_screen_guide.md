# Classic HMI（TP700 Comfort / KTP700 Basic PN）画面生成与导入手册

仅在需要生成或修改 Classic WinCC HMI 画面（如 `/根画面`）时读取本手册。

## 1. 9 类母版种子控件（`templates/HMI_Screen_KitchenSink.xml`）

| 控件用途 | XML 类型 | 母版 `ObjectName` | 关键约束 |
| :--- | :--- | :--- | :--- |
| 静态背景框 / 卡片 | `Hmi.Screen.Rectangle` | `矩形_1` | `BackFillStyle=Solid`, `TabIndex=-1`, 无 `ObjectList` |
| 状态指示灯（变色） | `Hmi.Screen.Circle` | `圆_1` | `Width == Height` 且 **`Radius == Width // 2`**；`RangeAppearanceAnimation` |
| 静态标题 / 标签 | `Hmi.Screen.TextField` | `文本域_1` | `BackFillStyle=Transparent`, `BorderWidth=0`, `TabIndex=-1` |
| 显隐警示红横幅 | `Hmi.Screen.TextField` | `文本域_2` | `BackFillStyle=Solid` + `VisibilityAnimation`（`RangeStart=1, RangeEnd=1`） |
| 点动按钮（按置/放复） | `Hmi.Screen.Button` | `按钮_1` | `Mode=Text`, 正整数 `TabIndex`, `Press(SetBit)`/`Release(ResetBit)`, **双填 `TextOff`/`TextOn`** |
| 切换按钮（取反+变色） | `Hmi.Screen.Button` | `按钮_2` | `Mode=Text`, `Click(InvertBit)` + `RangeAppearanceAnimation`, **双填 `TextOff`/`TextOn`** |
| 数值 I/O 域 | `Hmi.Screen.IOField` | `I/O 域_1`(Int)<br>`I/O 域_2`(Real)<br>`I/O 域_3`(只读显隐) | **`FieldLength == len(FormatPattern)`**（如 `99`→`2`、`9999.99`→`7`）；只读 `TabIndex=-1` |
| 液位 / 进度棒图 | `Hmi.Screen.Bar` | `棒图_1` | `BarOrientation=Up/Down/Left/Right`, `ProcessValue` 绑定 |
| 水平 / 垂直位移动画 | `Hmi.Screen.Rectangle` | `矩形_2`(水平)<br>`矩形_3`(垂直) | `XDelta = XPosEnd - Left`；`YDelta = YPosEnd - Top`（向上运动 `< 0`） |

### 1.2 3 类高级/多屏种子控件（`templates/HMI_Screen_Advanced_KitchenSink.xml`）

| 控件用途 | XML 类型 | `tia_core` 调用方法 | 关键约束 |
| :--- | :--- | :--- | :--- |
| 多画面切换按钮 | `Hmi.Screen.Button` | `scr.add_nav_button(..., target_screen="根画面")` | `Click -> ActivateScreen`；参数 `Screen name` 为目标画面名（非 HMI 变量），校验时不可混入变量白名单 |
| 符号 I/O 域（下拉选择） | `Hmi.Screen.SymbolicIOField` | `scr.add_symbolic_io_field(..., tag_name, text_list_name)` | 须在博途存在同名 `TextList`（如 `TextList_Mode`），同时绑定 `ProcessValue` 变量 |
| 垂直 / 水平滚动条滑块 | `Hmi.Screen.Slider` | `scr.add_slider(..., tag_name, orientation="Up"\|"Right")` | 支持 `MinimumValue`/`MaximumValue`/`Caption`/`ProcessValue`；离线 `hmi_preview` 同步 1:1 渲染 |

> **V16 Classic Openness API 实测边界**：`AlarmView` 与 `TrendView` 属于 Classic WinCC OCX 控件，TIA V16 Openness 不支持 XML 导出/导入；需要报警或趋势页时，在博途手工放置独立副画面（如 `/Screen_Alarms`），由自动化主画面通过 `add_nav_button` 无缝切换。

## 2. XML 编码与离线强校验细则

1. **外壳尺寸实测继承**：必先调 `CallTool("ExportHmiScreen", {"softwarePath": "devices/HMI_1/HMI_RT_1", "screenName": "/根画面", "exportFile": "...", "exportOptions": "WithDefaults"})` 导出基线画面，保留其真实 `<Width>`×`<Height>`（`800×480` 或开启 60px 永久区域时的 `800×420`）、`<Name>`、`<Number>`、`<LinkList><Template>` 与画面级 `Events`；仅替换 `Layer 0` 的 `ScreenItems`（若空画面缺 `ScreenLayer` 则从母版深拷贝 `Layer 0` 容器并清空）。**严禁直接照抄母版 `Height=420`。**
2. **全文件唯一大写十六进制 `ID`**：自顶向下对整份文档全部带 `ID` 节点从 `"0"` 起连续分配（`"0".."9","A"..`），断言 0 重复。
3. **`zh-CN` 富文本防转义**：构造真实子元素 `<Text><body><p>文字</p></body></Text>`（严禁赋字符串导致 `&lt;body&gt;`）；`Culture="zh-CN"`、`FontFamily="宋体"`；所有按钮 `TextOff` 与 `TextOn` 均须填文本；`UseDesignColorSchema=false`；颜色 `"R, G, B"`；不引用未注册外部图片。
4. **链接标签防混淆**：
   - `IOField`/`Bar` 的 `ProcessValue` 与所有 `Animation`：`TagElementTrigger` 内用 `<LinkList><Tag TargetID="@OpenLink"><Name>变量</Name></Tag></LinkList>`；
   - `Button` 的 `Events` 参数 `Tag`：必须用 **`<LinkList><Value TargetID="@OpenLink"><Name>变量</Name></Value></LinkList>`**（是 `<Value>` 非 `<Tag>`）。
5. **优先使用公共构建器与离线强校验**：新建 HMI 画面脚本优先 `from tia_core import HmiScreenBuilder`（自动继承基线尺寸、补建空 `Layer 0`、自动管理 `TabIndex` 与十六进制 `ID`，内置坐标/位移端点/圆形半径/I/O 域长度/标签白名单/防 `&lt;body&gt;` 与 `ns0:` 断言）。

## 3. 现代浅色洁净 SCADA 布局基线（`800×480`）

- 画布浅灰蓝 `235, 240, 246` + 4 张纯白圆角卡片 `255, 255, 255`；
- **顶栏**（深海蓝 `15, 76, 117`，高 `36 px`）：项目名 + 署名/副标题 + `SCADA V16` 徽章；
- **左区**：工步流程追踪、`Circle` 状态灯、各阶段实时倒计时；
- **中区**：工艺主视窗（几何绘图 / `Bar` / 位移动画）+ 显隐防呆红色警示弹窗；
- **右区**：参数设定 `IOField`、模式切换、点动启停与醒目红色急停按钮。

## 4. 离线 1:1 视觉预览自检 + Openness V16 互斥导入闭环（固定顺序，不可跳过）

0. **离线 1:1 渲染预览与排版质检（导入博途前必做）**：
   - 运行 `python -m tia_core.hmi_preview --xml build\HMI_Screen_<slug>.xml --out build\preview_<slug>.png --mode both --scale 2`；
   - 确认返回 `errors=0` 并关注文字裁切/交互重叠/低对比度告警；
   - **直接用 `read_file` 查看 `build\preview_<slug>.png`**（上屏为 `IDLE` 待机态，下屏为 `ACTIVE` 运行与条件显隐态 + 黄色虚线位移终点框），发现遮挡或截断直接改脚本重渲染，确认排版无瑕后再进入下一步导入博途！
1. `DisconnectPortal`（不关闭不保存博途）；
2. 预检：`scripts\ImportHmiScreenV16.exe --xml build\HMI_Screen_<slug>.xml --hmi HMI_RT_1 --dry-run`（`EXIT=0`，若博途首次弹 Openness 授权请用户点「全是」）；
3. 备份并覆写导入：`scripts\ImportHmiScreenV16.exe --xml build\HMI_Screen_<slug>.xml --hmi HMI_RT_1 --backup build\backup_<画面名>.xml`；
4. `ConnectPortal` + `AttachOpenProject` → `CompileHmiDiagnostics(softwarePath="devices/HMI_1/HMI_RT_1")` 确认 **0 Error**；
5. 遇错只改 `scripts/build_hmi_screen_*.py` 重走 1~4 步，严禁自动 `SaveProject`。
