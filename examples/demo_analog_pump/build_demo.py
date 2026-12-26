#!/usr/bin/env python3
"""End-to-End Offline Full-Stack Demo: Constant-Pressure Analog Pump Station.

Runs completely OFFLINE (no TIA Portal installation required!) and exercises the full v1.0.0 stack:
1. Single Source of Truth (`spec.json`) -> auto-generates `spec.md`, PLC Tags XML, Classic HMI Tags XML,
   and Route A IEC DB `.scl` (`TON` + `TOF` + `CTD`)
2. SimaticML LAD `Main.xml` with `Normalize` (NORM_X), `Scale_X` (SCALE_X), `Convert`, `TON`, `TOF`,
   `CTD` (.QD), `Real` comparisons, and high-pressure / E-Stop interlocks
3. Native TIA V16 SCL companion block `FB_PumpPid.scl` (`SclFunctionBlock` + analog scale + filter + PID + CASE...ELSE)
4. Classic WinCC HMI SCADA screen (`HmiScreenBuilder` with basic + `ActivateScreen` nav + `SymbolicIOField` + `Slider`)
5. Cross-artifact zero-drift audit (`audit_cross_consistency`)
6. Direct SimaticML Virtual PLC 5-Scenario acceptance suite (`PlcSimulator` + `ScenarioSuite`)
7. Offline 1:1 dual-state PNG visual preview & layout lint (`render_hmi_preview`)
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

DEMO_DIR = Path(__file__).resolve().parent
REPO_ROOT = DEMO_DIR.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tia_core import (  # noqa: E402
    FlgNetBuilder,
    HardwareSpec,
    HmiScreenBuilder,
    IecDbSpec,
    NetworkSpec,
    PlcSimulator,
    ProjectSpec,
    ScenarioSuite,
    SclFunctionBlock,
    SclRegion,
    SclVar,
    SpecNetwork,
    SpecScenario,
    SpecTag,
    audit_cross_consistency,
    build_ob1_xml,
    int_const,
    locate_template,
    real_const,
    render_hmi_preview,
    scl_analog_scale,
    scl_discrete_pid,
    scl_first_order_filter,
    scl_state_machine_case,
    var_op,
    write_scl_file,
)


def create_demo_spec() -> ProjectSpec:
    return ProjectSpec(
        slug="demo_analog_pump",
        title="工业恒压供水与模拟量监控演示站",
        workflow="plc-auto",
        build_mode="route_a",
        preserve_plc_tag_comments=True,
        preserve_network_titles_and_comments=True,
        hardware=HardwareSpec(),
        iec_dbs=IecDbSpec(ton=("T_StartupCheck",), tof=("T_FanCooldown",), ctd=("C_BatchCycles",)),
        tags=[
            SpecTag("BtnStart", "Bool", "%M20.0", "HMI启动按钮（常开点动）", hmi=True, group="操作输入", polarity="NO"),
            SpecTag("BtnStop", "Bool", "%M20.1", "HMI停止/急停按钮（常开点动，绝对优先）", hmi=True, group="操作输入", polarity="NO"),
            SpecTag("BtnLoadBatch", "Bool", "%M20.2", "批量减计数装载按钮", hmi=True, group="操作输入", polarity="NO"),
            SpecTag("RunLatch", "Bool", "%M21.0", "供水系统运行总自锁", hmi=True, group="内部状态"),
            SpecTag("HighPressTrip", "Bool", "%M21.1", "超压保护联锁标志（>=8.5 bar 停泵报警）", hmi=True, group="内部状态"),
            SpecTag("SensorFault", "Bool", "%M21.2", "模拟量传感器断线/越界故障标志", hmi=True, group="内部状态"),
            SpecTag("BatchDone", "Bool", "%M21.3", "批量计数完成标志（CTD .QD）", hmi=True, group="内部状态"),
            SpecTag("PumpRunQ", "Bool", "%Q0.0", "主水泵物理输出", hmi=True, group="物理输出"),
            SpecTag("CoolFanQ", "Bool", "%Q0.1", "散热风机物理输出（停泵后TOF延时2s停机）", hmi=True, group="物理输出"),
            SpecTag("AlarmLampQ", "Bool", "%Q0.2", "超压或传感器故障报警灯", hmi=True, group="物理输出"),
            SpecTag("ModeSelect", "Int", "%MW100", "运行模式选择（绑定符号I/O域TextList）", hmi=True, group="工艺参数"),
            SpecTag("RawPressAI", "Int", "%MW102", "压力变送器模拟量原始码（0~27648）", hmi=True, group="模拟量"),
            SpecTag("TargetPct", "Int", "%MW104", "目标开度滑块设定（0~100%）", hmi=True, group="工艺参数"),
            SpecTag("BatchRemain", "Int", "%MW106", "批量倒计数剩余次数", hmi=True, group="工艺参数"),
            SpecTag("PressNorm", "Real", "%MD108", "归一化压力值（0.0~1.0）", hmi=False, group="模拟量"),
            SpecTag("PressBar", "Real", "%MD112", "工程压力读数（0.0~10.0 bar）", hmi=True, group="模拟量"),
            SpecTag("PressBarPct", "Int", "%MW116", "压力棒图百分比（0~100）", hmi=True, group="模拟量"),
        ],
        networks=[
            SpecNetwork(1, "模拟量压力标定与超压/断线检测", "NORM_X + SCALE_X 将 0~27648 转为 0.0~10.0 bar 并检测 >=8.5 bar 超压"),
            SpecNetwork(2, "停止优先起保停、启动延时与主泵/风机控制", "急停/超压绝对切断主泵；风机经 TOF 停泵延时 2s 关闭；CTD 统计批量"),
            SpecNetwork(3, "报警输出与压力棒图整型换算", "超压或传感器故障触发报警灯，将工程压力转 0~100 棒图值"),
        ],
        scenarios=[
            SpecScenario("TC-01", "standby", "上电待机态", "默认输入全0", "主泵/风机/报警全灭", "全部物理输出为False"),
            SpecScenario("TC-02", "validation", "传感器负数断线检测", "RawPressAI=-100", "SensorFault=True，阻断启动", "启动被联锁拦截"),
            SpecScenario("TC-03", "cycle", "标准启泵、稳压与停泵风机延时", "RawPressAI=13824(5.0bar)，点启动后停机", "PressBar=5.0，停泵后风机维持2s", "TOF关断延时精确"),
            SpecScenario("TC-04", "interlock", "超压保护硬联锁", "运行中RawPressAI升至24883(9.0bar)", "HighPressTrip=True，主泵立即跳闸", "每扫描周期安全不变量0违例"),
            SpecScenario("TC-05", "estop", "急停优先与批量减计数", "装载3次批量并中途急停后二次启动", "急停瞬间清零主泵，CTD计数到0置QD", "急停绝对优先且支持重启"),
        ],
        hmi_theme="Clean Industrial SCADA (800x420)",
    )


def build_demo_ob1(spec: ProjectSpec, out_xml: Path) -> None:
    syms = spec.plc_symbol_set()
    dbs = spec.iec_db_set()
    ctds = spec.ctd_db_set()

    # Network 1: Analog scaling & sensor/high-pressure guard
    b1 = FlgNetBuilder(valid_symbols=syms, valid_iec_dbs=dbs, ctd_dbs=ctds)
    norm = b1.add_normalize(int_const(0), var_op("RawPressAI"), int_const(27648), "PressNorm")
    scale = b1.add_scale_x(real_const(0.0), var_op("PressNorm"), real_const(10.0), "PressBar")
    cmp_hi = b1.add_cmp("Ge", var_op("PressBar"), real_const(8.5), src_type="Real")
    k_hi = b1.add_coil("HighPressTrip")
    cmp_lo = b1.add_cmp("Lt", var_op("RawPressAI"), int_const(0), src_type="Int")
    k_flt = b1.add_coil("SensorFault")
    b1.wire_powerrail((norm, "en"), (cmp_hi, "pre"), (cmp_lo, "pre"))
    b1.wire_pins(norm, "eno", (scale, "en"))
    b1.wire_pins(cmp_hi, "out", (k_hi, "in"))
    b1.wire_pins(cmp_lo, "out", (k_flt, "in"))

    # Network 2: Stop-priority latch, TON startup check, Pump output, TOF 2s fan cooldown, CTD batch
    b2 = FlgNetBuilder(valid_symbols=syms, valid_iec_dbs=dbs, ctd_dbs=ctds)
    c_start = b2.add_contact("BtnStart")
    c_latch = b2.add_contact("RunLatch")
    or_sr = b2.or_chain([(c_start, "out"), (c_latch, "out")])
    c_stop = b2.add_contact("BtnStop", negated=True)
    c_no_hi = b2.add_contact("HighPressTrip", negated=True)
    c_no_flt = b2.add_contact("SensorFault", negated=True)
    k_run = b2.add_coil("RunLatch")
    ton_st = b2.add_ton("T_StartupCheck", "T#500ms")
    k_pump = b2.add_coil("PumpRunQ")
    tof_fan = b2.add_tof("T_FanCooldown", "T#2s")
    k_fan = b2.add_coil("CoolFanQ")
    ctd_b = b2.add_ctd("C_BatchCycles", 3, ld_var="BtnLoadBatch", cv_var="BatchRemain")
    c_qd = b2.add_contact("C_BatchCycles", "QD")
    k_done = b2.add_coil("BatchDone")
    b2.wire_powerrail((c_start, "in"), (c_latch, "in"), (c_qd, "in"))
    b2.wire_pins(or_sr[0], or_sr[1], (c_stop, "in"))
    b2.wire_pins(c_stop, "out", (c_no_hi, "in"))
    b2.wire_pins(c_no_hi, "out", (c_no_flt, "in"))
    b2.wire_pins(c_no_flt, "out", (k_run, "in"))
    b2.wire_pins(k_run, "out", (ton_st, "IN"))
    b2.wire_pins(ton_st, "Q", (k_pump, "in"), (tof_fan, "IN"), (ctd_b, "CD"))
    b2.wire_pins(tof_fan, "Q", (k_fan, "in"))
    b2.wire_pins(c_qd, "out", (k_done, "in"))

    # Network 3: Alarm coil + Bar percentage (PressNorm * 100 -> Int)
    b3 = FlgNetBuilder(valid_symbols=syms, valid_iec_dbs=dbs, ctd_dbs=ctds)
    c_a1 = b3.add_contact("HighPressTrip")
    c_a2 = b3.add_contact("SensorFault")
    or_a = b3.or_chain([(c_a1, "out"), (c_a2, "out")])
    k_alm = b3.add_coil("AlarmLampQ")
    sc_pct = b3.add_scale_x(real_const(0.0), var_op("PressNorm"), real_const(100.0), "PressBarPct", src_type="Real", dest_type="Int")
    b3.wire_powerrail((c_a1, "in"), (c_a2, "in"), (sc_pct, "en"))
    b3.wire_pins(or_a[0], or_a[1], (k_alm, "in"))

    build_ob1_xml(
        [
            NetworkSpec(spec.networks[0].title, spec.networks[0].comment, b1.to_element()),
            NetworkSpec(spec.networks[1].title, spec.networks[1].comment, b2.to_element()),
            NetworkSpec(spec.networks[2].title, spec.networks[2].comment, b3.to_element()),
        ],
        locate_template("OB1_PureLAD_Template.xml"),
        out_xml,
        template_name="OB1_Ext_Analog_Template.xml",
        preserve_network_comments=True,
        ctd_dbs=ctds,
    )


def build_demo_scl_pid(out_scl: Path) -> None:
    fb = SclFunctionBlock(
        name="FB_PumpPid",
        header_comment="Optional native SCL PID controller companion for constant-pressure pump station",
        inputs=[
            SclVar("i_Enable", "Bool"),
            SclVar("i_EStopNC", "Bool"),
            SclVar("i_RawAI", "Int"),
            SclVar("i_SetpointBar", "Real", "5.0"),
        ],
        outputs=[
            SclVar("q_PressBar", "Real"),
            SclVar("q_DrivePct", "Real"),
        ],
        statics=[
            SclVar("stat_Step", "Int", "0"),
            SclVar("stat_Filtered", "Real", "0.0"),
            SclVar("stat_PidErr", "Real", "0.0"),
            SclVar("stat_PidPrevErr", "Real", "0.0"),
            SclVar("stat_PidInteg", "Real", "0.0"),
        ],
        temps=[SclVar("temp_Norm", "Real"), SclVar("temp_Scaled", "Real"), SclVar("temp_PidRaw", "Real")],
        regions=[
            SclRegion(
                "Analog_Scale_And_Filter",
                scl_analog_scale("#i_RawAI", "#temp_Scaled", eng_min=0.0, eng_max=10.0)
                + "\n"
                + scl_first_order_filter("#temp_Scaled", "#stat_Filtered", alpha=0.2)
                + "\n#q_PressBar := #stat_Filtered;",
            ),
            SclRegion(
                "Safe_State_Machine",
                scl_state_machine_case(
                    "#stat_Step",
                    [
                        (0, "IF #i_Enable AND #i_EStopNC THEN\n   #stat_Step := 10;\nEND_IF;"),
                        (10, "IF (NOT #i_Enable) OR (NOT #i_EStopNC) THEN\n   #stat_Step := 0;\nEND_IF;"),
                    ],
                    else_body="#stat_Step := 0;\n#q_DrivePct := 0.0;",
                ),
            ),
            SclRegion(
                "PID_Loop",
                scl_discrete_pid(
                    enable_expr="(#stat_Step = 10) AND #i_EStopNC",
                    sp_expr="#i_SetpointBar",
                    pv_expr="#stat_Filtered",
                    out_var="#q_DrivePct",
                ),
            ),
        ],
    )
    write_scl_file(fb, out_scl, audit=True)


def build_demo_hmi(spec: ProjectSpec, out_xml: Path) -> None:
    base_xml = locate_template("HMI_Screen_KitchenSink.xml")
    scr = HmiScreenBuilder(
        base_xml,
        tag_whitelist=spec.hmi_tag_whitelist(),
        screen_whitelist={"根画面", "Screen_Alarms", "Screen_Trends"},
        back_color="235, 240, 246",
    )
    # Top navigation bar
    scr.add_rect("topbar", 0, 0, scr.width, 36, "15, 76, 117")
    scr.add_text("title", 14, 6, 360, 24, "工业恒压供水监控系统 (TIA V16 Demo)", fore_color="255, 255, 255", font_size=12)
    scr.add_nav_button("nav_main", 440, 4, 108, 28, "主工艺页", "根画面", back_color="2, 132, 199")
    scr.add_nav_button("nav_alm", 558, 4, 108, 28, "报警视图", "Screen_Alarms", back_color="190, 18, 60")
    scr.add_nav_button("nav_trd", 676, 4, 108, 28, "趋势曲线", "Screen_Trends", back_color="15, 118, 110")

    # Left card: live pressure telemetry & lamps
    scr.add_rect("card_l", 14, 48, 250, 358, "255, 255, 255", border_color="203, 213, 225", border_width=1, round_corner=6)
    scr.add_text("hdr_l", 26, 58, 220, 22, "实时压力与输出状态", fore_color="15, 76, 117", font_size=11)
    scr.add_bar("bar_press", 36, 94, 48, 210, "PressBarPct", orientation="Up", max_val=100)
    scr.add_text("lbl_bar", 100, 102, 140, 20, "管网压力 (bar)", fore_color="71, 85, 105", font_size=10)
    scr.add_io_field("io_bar", 100, 128, 136, 36, "PressBar", mode="Output", fmt="99.99", is_real=True, font_size=15)
    scr.add_text("lbl_rem", 100, 180, 140, 20, "批量剩余次数", fore_color="71, 85, 105", font_size=10)
    scr.add_io_field("io_rem", 100, 204, 136, 32, "BatchRemain", mode="Output", fmt="99", font_size=13)
    scr.add_circle("led_pump", 34, 322, 18, "148, 163, 184", "51, 65, 85", tag_name="PumpRunQ", ranges_spec=[(0, 0, "148, 163, 184", "51, 65, 85"), (1, 1, "16, 185, 129", "255, 255, 255")])
    scr.add_text("txt_pump", 58, 320, 72, 22, "主泵 Q0.0", fore_color="15, 23, 42", font_size=9)
    scr.add_circle("led_fan", 142, 322, 18, "148, 163, 184", "51, 65, 85", tag_name="CoolFanQ", ranges_spec=[(0, 0, "148, 163, 184", "51, 65, 85"), (1, 1, "14, 165, 233", "255, 255, 255")])
    scr.add_text("txt_fan", 166, 320, 84, 22, "风机 Q0.1", fore_color="15, 23, 42", font_size=9)
    scr.add_circle("led_alm", 34, 362, 18, "148, 163, 184", "51, 65, 85", tag_name="AlarmLampQ", ranges_spec=[(0, 0, "148, 163, 184", "51, 65, 85"), (1, 1, "239, 68, 68", "255, 255, 255")])
    scr.add_text("txt_alm", 58, 360, 180, 22, "超压 / 传感器报警 Q0.2", fore_color="185, 28, 28", font_size=9)

    # Middle card: mode dropdown + setpoint slider + conditional alarm banner
    scr.add_rect("card_m", 278, 48, 260, 358, "255, 255, 255", border_color="203, 213, 225", border_width=1, round_corner=6)
    scr.add_text("hdr_m", 290, 58, 230, 22, "工艺模式与阀门开度调节", fore_color="15, 76, 117", font_size=11)
    scr.add_symbolic_io_field("sym_mode", 294, 90, 228, 36, "ModeSelect", "TextList_Mode", font_size=11)
    scr.add_slider("sld_target", 348, 144, 120, 196, "TargetPct", orientation="Up", min_val=0, max_val=100, caption="开度 %")
    scr.add_banner("ban_hi", 290, 352, 236, 40, "警告：管网超压联锁停泵！", "HighPressTrip", font_size=10)

    # Right card: operator controls
    scr.add_rect("card_r", 552, 48, 234, 358, "255, 255, 255", border_color="203, 213, 225", border_width=1, round_corner=6)
    scr.add_text("hdr_r", 564, 58, 210, 22, "设备主控操纵台", fore_color="15, 76, 117", font_size=11)
    scr.add_momentary_button("btn_start", 570, 96, 198, 52, "启动恒压供水", "BtnStart", back_color="5, 150, 105", border_color="16, 185, 129")
    scr.add_momentary_button("btn_stop", 570, 164, 198, 52, "紧急停泵 / 停止", "BtnStop", back_color="190, 18, 60", border_color="244, 63, 94")
    scr.add_momentary_button("btn_load", 570, 232, 198, 44, "装载批量计数 (3次)", "BtnLoadBatch", back_color="29, 78, 216", border_color="96, 165, 250", font_size=11)
    scr.add_text("lbl_ai", 570, 296, 198, 20, "模拟量原始码输入 (演示)", fore_color="71, 85, 105", font_size=9)
    scr.add_io_field("io_ai", 570, 322, 198, 34, "RawPressAI", mode="InOutput", fmt="99999", font_size=12)

    scr.save(out_xml)


def run_demo_5_scenarios(spec: ProjectSpec, ob1_xml: Path) -> list:
    def make_sim() -> PlcSimulator:
        sim = PlcSimulator.from_ob1(ob1_xml, spec=spec, step_ms=50)
        # Continuous per-scan safety invariant: pump must NEVER run during high pressure or sensor fault
        sim.add_invariant(
            "pump_interlock_safe",
            lambda s: not (s.get("PumpRunQ") and (s.get("HighPressTrip") or s.get("SensorFault"))),
        )
        return sim

    suite = ScenarioSuite(spec.title, make_sim)

    def tc01(s: PlcSimulator) -> str:
        s.run_for(200)
        assert not s.get("PumpRunQ") and not s.get("CoolFanQ") and not s.get("AlarmLampQ")
        return "上电待机态 Q0.0~Q0.2 全灭"

    def tc02(s: PlcSimulator) -> str:
        s.set("RawPressAI", -100)
        s.run_for(100)
        assert s.get("SensorFault") is True and s.get("AlarmLampQ") is True
        s.pulse("BtnStart", hold_ms=100)
        s.run_for(600)
        assert s.get("PumpRunQ") is False
        return "RawPressAI=-100 触发断线故障并成功阻断启泵"

    def tc03(s: PlcSimulator) -> str:
        s.set("RawPressAI", 13824)  # 5.0 bar
        s.run_for(100)
        assert math.isclose(s.get("PressBar"), 5.0, rel_tol=1e-4)
        s.pulse("BtnStart", hold_ms=100)
        s.run_for(600)
        assert s.get("PumpRunQ") is True and s.get("CoolFanQ") is True
        s.pulse("BtnStop", hold_ms=100)
        assert s.get("PumpRunQ") is False and s.get("CoolFanQ") is True  # TOF holds fan 2s!
        s.run_for(1200)
        assert s.get("CoolFanQ") is True
        s.run_for(1200)
        assert s.get("CoolFanQ") is False
        return "5.0bar标定准确；停泵后风机经TOF延时2s平滑关闭"

    def tc04(s: PlcSimulator) -> str:
        s.set("RawPressAI", 13824)
        s.pulse("BtnStart", hold_ms=100)
        s.run_for(600)
        assert s.get("PumpRunQ") is True
        s.set("RawPressAI", 24883)  # 9.0 bar >= 8.5 bar
        s.run_for(100)
        assert s.get("HighPressTrip") is True and s.get("PumpRunQ") is False and s.get("AlarmLampQ") is True
        return "9.0bar超压瞬间跳闸停泵并点亮报警灯，安全不变量0违例"

    def tc05(s: PlcSimulator) -> str:
        s.set("RawPressAI", 13824)
        s.pulse("BtnLoadBatch", hold_ms=100)
        assert s.get("BatchRemain") == 3 and not s.get("BatchDone")
        for expected in (2, 1, 0):
            s.pulse("BtnStart", hold_ms=100)
            s.run_for(600)
            assert s.get("PumpRunQ") is True
            assert s.get("BatchRemain") == expected
            s.pulse("BtnStop", hold_ms=100)
            assert s.get("PumpRunQ") is False
        assert s.get("BatchDone") is True
        return "3次启停循环CTD精确递减至0置BatchDone(.QD)，急停绝对优先"

    suite.scenario("TC-01", "standby", "上电待机态", tc01)
    suite.scenario("TC-02", "validation", "传感器负数断线检测", tc02)
    suite.scenario("TC-03", "cycle", "标准启泵、5bar标定与风机TOF延时", tc03)
    suite.scenario("TC-04", "interlock", "9bar超压保护硬联锁", tc04)
    suite.scenario("TC-05", "estop", "急停优先与3次批量CTD减计数", tc05)
    return suite.run()


def run_demo(out_dir: Path | None = None) -> dict[str, object]:
    out = out_dir or (DEMO_DIR / "out")
    out.mkdir(parents=True, exist_ok=True)

    spec = create_demo_spec()
    spec_json = out / f"{spec.slug}_spec.json"
    spec_md = out / f"{spec.slug}_spec.md"
    plc_xml = out / f"PLC_Tags_{spec.slug}.xml"
    hmi_xml = out / f"HMI_Tags_{spec.slug}.xml"
    iec_scl = out / f"route_a_iec_dbs_{spec.slug}.scl"
    ob1_xml = out / f"Main_{spec.slug}.xml"
    pid_scl = out / "FB_PumpPid.scl"
    scr_xml = out / f"HMI_Screen_{spec.slug}.xml"
    prev_png = out / f"preview_{spec.slug}.png"
    sim_md = out / f"sim_report_{spec.slug}.md"

    spec.save(spec_json)
    spec.render_markdown(spec_md)
    spec.build_plc_tags(plc_xml)
    spec.build_hmi_tags(hmi_xml)
    spec.build_iec_dbs(iec_scl)
    build_demo_ob1(spec, ob1_xml)
    build_demo_scl_pid(pid_scl)
    build_demo_hmi(spec, scr_xml)

    audit = audit_cross_consistency(
        spec,
        plc_tags_xml=plc_xml,
        hmi_tags_xml=hmi_xml,
        iec_scl=iec_scl,
        lad_xml=ob1_xml,
        hmi_screen_xml=scr_xml,
        spec_md=spec_md,
    )
    if not audit["ok"]:
        raise RuntimeError(f"Demo SSOT audit failed: {audit['errors']}")

    results = run_demo_5_scenarios(spec, ob1_xml)
    if not all(r.passed for r in results):
        failed = [f"{r.id}: {r.detail}" for r in results if not r.passed]
        raise RuntimeError(f"Demo PLC simulation failed: {failed}")
    sim_md.write_text(ScenarioSuite.to_markdown(spec.title, results), encoding="utf-8")

    preview = render_hmi_preview(scr_xml, prev_png, mode="both", scale=2, tag_whitelist=spec.hmi_tag_whitelist())
    if not preview["ok"]:
        raise RuntimeError(f"Demo HMI preview lint failed: {preview['errors']}")

    return {
        "ok": True,
        "out_dir": str(out),
        "spec_audit_errors": audit["error_count"],
        "scenarios_passed": f"{sum(r.passed for r in results)}/{len(results)}",
        "preview_png": str(prev_png),
        "preview_warnings": preview["warning_count"],
    }


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    info = run_demo()
    print(f"[DEMO OK] out={info['out_dir']}")
    print(f"  SSOT cross-audit errors : {info['spec_audit_errors']}")
    print(f"  Virtual PLC scenarios   : {info['scenarios_passed']} PASSED")
    print(f"  1:1 HMI preview PNG     : {info['preview_png']} (warnings={info['preview_warnings']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
