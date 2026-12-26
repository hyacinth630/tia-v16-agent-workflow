# `tia_core` API 一页速查表（陌生 Agent 极速开工指南）

> **提速铁律**：新建 `scripts/build_<slug>.py` 时，**直接查本页签名并参照 `examples/demo_analog_pump/build_demo.py` 骨架一次写成**，严禁逐个文件翻读 `tia_core/*.py` 源码浪费轮次。

---

## 1. 标准单行导入

```python
from pathlib import Path
from tia_core import (
    # 1) SSOT 真相源与跨产物审计
    ProjectSpec, HardwareSpec, IecDbSpec, SpecTag, SpecNetwork, SpecScenario,
    audit_cross_consistency,
    # 2) LAD 梯形图构建与块输出
    FlgNetBuilder, NetworkSpec,
    var_op, local_op, int_const, uint_const, real_const, time_const,
    build_ob1_xml, build_interface_sections, build_fb_xml,
    build_instance_db_xml, build_ob1_call_fb_xml,
    # 3) 原生 V16 SCL 生成与审计
    SclVar, SclRegion, SclFunctionBlock, SclFunction, SclUdt, SclDataBlock,
    scl_analog_scale, scl_first_order_filter, scl_discrete_pid,
    scl_state_machine_case, audit_scl_source, write_scl_file,
    # 4) 离线虚拟 PLC 扫描仿真（直接解释 SimaticML XML）
    PlcSimulator, ScenarioSuite,
    # 5) Classic WinCC HMI 构建与 1:1 双态预览
    HmiScreenBuilder, render_hmi_preview, lint_hmi_screen,
    # 6) 路径自动探测
    locate_template,
)
```

---

## 2. 单一真相源 `ProjectSpec`（派生 Tags / SCL DB / Spec MD）

```python
spec = ProjectSpec(
    slug="traffic_ctrl",
    title="十字路口交通灯控制系统",
    workflow="plc-auto",                      # "plc-auto" | "standard"
    build_mode="route_a",                     # "route_a" | "route_b"
    preserve_plc_tag_comments=True,           # plc-auto=True; standard=False
    preserve_network_titles_and_comments=True,
    hardware=HardwareSpec(),                  # 默认 CPU 1511C-1 PN + TP700 Comfort (HMI_连接_1)
    iec_dbs=IecDbSpec(ton=("T_NS_Green",), tof=(), tp=(), ctu=(), ctd=()),
    tags=[
        SpecTag("BtnStart", "Bool", "%M20.0", "启动", hmi=True, group="操作输入", polarity="NO"),
        SpecTag("PressBar", "Real", "%MD108", "压力", hmi=True, group="模拟量"),
    ],
    networks=[SpecNetwork(1, "段标题", "段功能注释")],
    scenarios=[SpecScenario("TC-01", "standby", "上电待机", "默认输入", "全灭", "输出全False")],
)
spec.validate()                               # 位级零重叠 + 偶对齐/+4对齐校验
spec.save(Path("docs/traffic_ctrl_spec.json"))
spec.render_markdown(Path("docs/traffic_ctrl_spec.md"))
spec.build_plc_tags(Path("build/PLC_Tags.xml"), base_xml=None)      # base_xml 可传导出基线
spec.build_hmi_tags(Path("build/HMI_Tags.xml"), base_hmi_xml=None)  # 自动保留 Tag_ScreenNumber
spec.build_iec_dbs(Path("build/IEC_DBs.scl"))                       # 仅 route_a 有 DB 时非 None
```

- 常用集合：`spec.plc_symbol_set()`、`spec.hmi_tag_whitelist()`、`spec.iec_db_set()`、`spec.ctu_db_set()`、`spec.ctd_db_set()`。
- 跨产物审计：`audit_cross_consistency(spec, plc_tags_xml=..., hmi_tags_xml=..., iec_scl=..., lad_xml=..., hmi_screen_xml=..., spec_md=...)`（或 CLI：`python -m tia_core.spec audit --spec docs/<slug>_spec.json --main build/Main.xml ...`）。

---

## 3. LAD 构建 `FlgNetBuilder` 与块输出

### 3.1 构造与操作数
- `b = FlgNetBuilder(default_scope="GlobalVariable", valid_symbols=spec.plc_symbol_set(), valid_iec_dbs=spec.iec_db_set(), ctu_dbs=spec.ctu_db_set(), ctd_dbs=spec.ctd_db_set())`（写 FB 内部逻辑时 `default_scope="LocalVariable"`）。
- 操作数辅助：`var_op("TagName")`、`var_op("DBName", "Q")`、`local_op("stat_Step")`、`int_const(10)`、`uint_const(1)`、`real_const(5.0)`、`time_const("T#3s")`。

### 3.2 元件与精确引脚名速查（返回值均为 `uid: str`）

| 方法 | 关键签名 | 输入引脚 | 输出引脚 |
| :--- | :--- | :--- | :--- |
| 触点 | `add_contact(*components, negated=False, scope=None)` | `in` | `out` |
| 上/下沿 | `add_pcontact(operand_var, bit_var)` / `add_ncontact(operand_var, bit_var)` | `pre` | `out` |
| 线圈 | `add_coil(*components, kind="Coil"\|"SCoil"\|"RCoil", scope=None)` | `in` | `out` |
| 位域复位 | `add_rbitfield(start_var, count, scope=None)` | `in` | `out` |
| 并联汇流 | `or_chain([(uid1, "out"), (uid2, "out"), ...]) -> (uid, "out")` | 自动拆 2 输入 `O` | 返回 `(uid, "out")` |
| 比较 | `add_cmp("Eq"\|"Ne"\|"Gt"\|"Ge"\|"Lt"\|"Le", in1, in2, src_type="Int"\|"Real"\|"Time")` | `pre` | `out` |
| 传送 | `add_move(in_op, out_var)` | `en` | `eno` |
| 四则/开方 | `add_math("Add"\|"Sub"\|"Mul"\|"Div", in1, in2, out_var)` / `add_sqrt(in_op, out_var)` | `en` | `eno` |
| 模拟量 | `add_normalize(min_op, val_op, max_op, out_var, src_type="Int", dest_type="Real")` | `en` | `eno` |
| 标定/转换 | `add_scale_x(..., src_type="Real", dest_type="Real"\|"Int")` / `add_convert(in_op, out_var, src_type="Int", dest_type="Real")` | `en` | `eno` |
| 定时器 | `add_ton` / `add_tof` / `add_tp(instance_name, pt, et_var=None)` | `IN` | `Q` |
| 计数器 | `add_ctu(inst, pv, cv_var=None)` / `add_ctd(inst, pv, ld_var=None, cv_var=None)` | `CU`/`R` 或 `CD` | `Q`（跨网络触点用 `.QU`/`.QD`） |
| 调 FB | `add_fb_call(fb_name, db_name, inputs=[("pin","Type",op),...], inouts=[...], outputs=[("pin","Type","Tag"|None),...])` | `en` | `eno` |

### 3.3 连线与块序列化
- 电源轨与引脚串联：`b.wire_powerrail((u1, "in"), (u2, "en"))`、`b.wire_pins(src_uid, "out", (dst1, "in"), (dst2, "IN"))`、`b.to_element()`。
- **路线 A OB1**：`build_ob1_xml(networks: [NetworkSpec(title, comment, b.to_element())], backup_main_path, out_path, template_name="OB1_Ext_Analog_Template.xml", preserve_network_comments=True, ctu_dbs=..., ctd_dbs=...)`。
  > `backup_main_path` 直接传从博途导出的 `build/backup_Main.xml`（仅用于提取原生 `<Interface>`，**严禁人工分析其中的旧网络**）。
- **路线 B FB + DB + OB1**：
  1. `iface = build_interface_sections(inputs=[("i_Start","Bool")], outputs=[("q_Run","Bool")], inouts=[], statics=[("T1","TON_TIME")], temps=[])`
  2. `build_fb_xml("FB_Demo", iface, networks, out_fb_xml, target_cpu="S7-1500", preserve_network_comments=False)`
  3. `build_instance_db_xml("DB_Demo", "FB_Demo", iface, out_db_xml, block_number=1)`
  4. `build_ob1_call_fb_xml("FB_Demo", "DB_Demo", inputs=..., outputs=..., backup_main_path=..., out_path=...)`

---

## 4. 离线虚拟 PLC 仿真 `PlcSimulator` + `ScenarioSuite`

```python
def make_sim() -> PlcSimulator:
    sim = PlcSimulator.from_ob1(Path("build/Main.xml"), spec=spec, step_ms=50)
    # 路线 B 用：PlcSimulator.from_route_b(ob1_xml, [fb_xml], spec=spec, step_ms=50)
    # 安全互锁不变量：每个扫描周期自动检查，违例即抛 InvariantViolationError
    sim.add_invariant("互斥保护", lambda s: not (s.get("NS_GreenQ") and s.get("EW_GreenQ")))
    return sim

suite = ScenarioSuite("验收仿真", make_sim)
suite.scenario("TC-01", "standby", "上电待机", lambda s: (s.run_for(200), assert_fn(s))[1])
results = suite.run()                       # 全部 passed=True 才允许导入博途
md_report = ScenarioSuite.to_markdown("验收报告", results)
```

- 常用仿真操作：`sim.set("Tag", val)`、`sim.get("Tag")`、`sim.scan(dt_ms=None)`、`sim.pulse("BtnStart", hold_ms=100, settle_scans=2)`、`sim.run_for(ms)`、`sim.run_until(predicate, timeout_ms=60000, desc="...")`。
- **注意**：`MB0`/`MB1` 时钟位与系统位（如 `Clock_1Hz` / `FirstScan` / `AlwaysTRUE`）已由 `PlcSimulator` 自动驱动，无需手动 mock。

---

## 5. Classic WinCC HMI `HmiScreenBuilder` + 离线 1:1 预览

```python
scr = HmiScreenBuilder(
    base_screen_xml,                        # 从博途导出或 locate_template("HMI_Screen_KitchenSink.xml")
    tag_whitelist=spec.hmi_tag_whitelist(),
    screen_whitelist={"根画面"},             # 用 add_nav_button 时填入合法目标画面名
    back_color="235, 240, 246",
)
scr.add_rect("bg", 0, 0, scr.width, 36, "15, 76, 117")
scr.add_text("ttl", 14, 6, 320, 24, "主监控画面", fore_color="255, 255, 255", font_size=12)
scr.add_circle("led", 30, 60, 20, "148, 163, 184", "51, 65, 85", tag_name="PumpRunQ",
               ranges_spec=[(0, 0, "148, 163, 184", "51, 65, 85"), (1, 1, "16, 185, 129", "255, 255, 255")])
scr.add_momentary_button("b_st", 30, 100, 110, 40, "启动", "BtnStart")
scr.add_toggle_button("b_md", 150, 100, 110, 40, "手动", "自动", "AutoMode")
scr.add_io_field("io1", 30, 155, 110, 32, "PressBar", mode="Output", fmt="99.99", is_real=True)
scr.add_bar("bar1", 280, 60, 40, 180, "LevelPct", orientation="Up", min_val=0, max_val=100)
scr.add_banner("alm", 30, 200, 230, 36, "超压报警!", "HighPressTrip")
scr.add_moving_rect("car", 350, 100, 30, 18, "245, 158, 11", direction="Horizontal", move_tag="PosPct", delta=200)
scr.add_nav_button("nav", 680, 4, 108, 28, "报警页", "Screen_Alarms")
scr.add_symbolic_io_field("drop", 350, 150, 160, 34, "ModeSelect", "TextList_Mode")
scr.add_slider("sld", 540, 60, 100, 180, "TargetPct", orientation="Up", min_val=0, max_val=100)
scr.validate()
scr.save(Path("build/HMI_Screen.xml"))

# 离线双态 PNG 渲染 + 自动排版审查（errors 必须为 0）
report = render_hmi_preview(Path("build/HMI_Screen.xml"), Path("build/preview.png"), mode="both", tag_whitelist=spec.hmi_tag_whitelist())
assert report["errors"] == [], report["errors"]
```

---

## 6. 原生 SCL 生成（遇 LAD 模板边界时即刻切换）

```python
fb = SclFunctionBlock(
    name="FB_Algo",
    inputs=[SclVar("i_Raw", "Int")],
    outputs=[SclVar("q_Val", "Real")],
    statics=[SclVar("stat_Step", "Int", "0"), SclVar("stat_T1", "TON_TIME")],  # 自动补 {InstructionName}
    temps=[SclVar("temp_Norm", "Real")],
    regions=[SclRegion("Main", scl_analog_scale("#i_Raw", "#q_Val", eng_min=0.0, eng_max=100.0))],
)
write_scl_file(fb, Path("build/FB_Algo.scl"), audit=True)
```

---

## 7. 高频一行命令

```powershell
python scripts/clone_seed_project.py --slug <slug> --json
python -m tia_core.spec audit --spec docs/<slug>_spec.json --plc-tags build/PLC_Tags.xml --hmi-tags build/HMI_Tags.xml --main build/Main.xml --hmi-screen build/HMI_Screen.xml
python -m tia_core.hmi_preview --xml build/HMI_Screen.xml --out build/preview.png --mode both
scripts\ImportHmiScreenV16.exe --xml build\HMI_Screen.xml --hmi HMI_RT_1 --dry-run
scripts\ImportHmiScreenV16.exe --xml build\HMI_Screen.xml --hmi HMI_RT_1 --backup build\backup_root.xml
```
