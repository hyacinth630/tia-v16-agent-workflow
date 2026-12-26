"""Self-contained automated test suite for tia-v16-agent-workflow (works both locally with TIA V16 XSD and in offline CI)."""

from __future__ import annotations

import json
import math
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tia_core import (  # noqa: E402
    GOLDEN_TEMPLATES,
    FlgNetBuilder,
    HardwareSpec,
    HmiScreenBuilder,
    IecDbSpec,
    InvariantViolationError,
    NetworkSpec,
    PlcSimulator,
    ProjectSpec,
    SclDataBlock,
    SclFunction,
    SclFunctionBlock,
    SclRegion,
    SclUdt,
    SclVar,
    SpecTag,
    TagSpec,
    audit_cross_consistency,
    audit_lad_document,
    audit_scl_source,
    build_fb_xml,
    build_hmi_tag_table,
    build_iec_db_scl,
    build_instance_db_xml,
    build_interface_sections,
    build_ob1_call_fb_xml,
    build_ob1_xml,
    build_plc_tag_table,
    int_const,
    lint_hmi_screen,
    local_op,
    locate_template,
    parse_s7_time_ms,
    real_const,
    render_hmi_preview,
    scl_analog_scale,
    scl_discrete_pid,
    scl_first_order_filter,
    scl_state_machine_case,
    time_const,
    validate_no_overlap,
    var_op,
    write_scl_file,
)


class TestGoldenTemplatesAndSetup(unittest.TestCase):
    def test_all_20_golden_templates_exist(self) -> None:
        self.assertEqual(len(GOLDEN_TEMPLATES), 20)
        for name in GOLDEN_TEMPLATES:
            self.assertTrue(locate_template(name).is_file(), f"Missing golden template: {name}")

    def test_setup_check_only_cli(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "setup.py"), "--check-only", "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        data = json.loads(proc.stdout)
        self.assertTrue(data["offline_ready"])
        self.assertEqual(data["templates"]["present"], 20)


class TestTagsAndSSOT(unittest.TestCase):
    def test_plc_hmi_tags_iec_scl_and_guardrails(self) -> None:
        tags = [
            TagSpec("StartBtn", "Bool", "%M20.0", "Start button", hmi=True),
            TagSpec("StepNum", "Int", "%MW100", "Current step", hmi=True),
            TagSpec("Setpoint", "Real", "%MD104", "Target bar", hmi=True),
            TagSpec("DynTime", "Time", "%MD108", "Internal timer preset", hmi=True),
            TagSpec("PumpQ", "Bool", "%Q0.0", "Pump output", hmi=True),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            plc_xml = td / "plc.xml"
            hmi_xml = td / "hmi.xml"
            scl_file = td / "dbs.scl"

            st_p = build_plc_tag_table(tags, plc_xml, preserve_comments=True)
            self.assertEqual(st_p["user_tags"], 5)

            st_h = build_hmi_tag_table(tags, hmi_xml)
            self.assertEqual(st_h["mapped_tags"], 4)  # Time auto-skipped
            root = ET.parse(hmi_xml).getroot()
            by_name = {
                t.findtext("./AttributeList/Name"): t
                for t in root.findall("./Hmi.Tag.TagTable/ObjectList/Hmi.Tag.Tag")
            }
            self.assertEqual(by_name["Tag_ScreenNumber"].findtext("./LinkList/DataType/Name"), "UInt")
            self.assertEqual(by_name["Setpoint"].findtext("./AttributeList/Coding"), "IEEE754Float")

            st_s = build_iec_db_scl(["T_On"], ["C_Up"], scl_file, tof_dbs=["T_Off"], tp_dbs=["T_Pulse"], ctd_dbs=["C_Down"])
            self.assertEqual(st_s["ton_count"], 1)
            self.assertEqual(st_s["tof_count"], 1)
            self.assertEqual(st_s["tp_count"], 1)
            self.assertEqual(st_s["ctu_count"], 1)
            self.assertEqual(st_s["ctd_count"], 1)

        with self.assertRaises(ValueError):
            validate_no_overlap([TagSpec("BadMB0", "Bool", "%M0.1")])
        with self.assertRaises(ValueError):
            validate_no_overlap([TagSpec("OddMW", "Int", "%MW101")])
        with self.assertRaises(ValueError):
            validate_no_overlap([TagSpec("BadMD", "Real", "%MD102")])
        with self.assertRaises(ValueError):
            validate_no_overlap([TagSpec("WordA", "Int", "%MW100"), TagSpec("OverlapBit", "Bool", "%M101.0")])


class TestLadSclAndVirtualPlc(unittest.TestCase):
    def setUp(self) -> None:
        self.base_ob1 = locate_template("OB1_PureLAD_Template.xml")

    def test_route_a_full_instructions_and_virtual_plc(self) -> None:
        spec = ProjectSpec(
            slug="unit_lad",
            title="LAD Unit Test",
            preserve_plc_tag_comments=False,
            preserve_network_titles_and_comments=False,
            iec_dbs=IecDbSpec(ton=("T_On",), tof=("T_Off",), tp=("T_Tp",), ctu=("C_Up",), ctd=("C_Dn",)),
            tags=[
                SpecTag("InA", "Bool", "%M20.0"),
                SpecTag("InRst", "Bool", "%M20.1"),
                SpecTag("Bit0", "Bool", "%M30.6"),
                SpecTag("Bit1", "Bool", "%M30.7"),
                SpecTag("Bit2", "Bool", "%M31.0"),
                SpecTag("BitKeep", "Bool", "%M31.1"),
                SpecTag("OutQu", "Bool", "%Q0.0"),
                SpecTag("OutQd", "Bool", "%Q0.1"),
                SpecTag("RawAI", "Int", "%MW100"),
                SpecTag("NormV", "Real", "%MD104"),
                SpecTag("EngV", "Real", "%MD108"),
                SpecTag("ConvV", "Real", "%MD112"),
            ],
        )

        b1 = FlgNetBuilder(valid_symbols=spec.plc_symbol_set(), valid_iec_dbs=spec.iec_db_set(), ctu_dbs={"C_Up"}, ctd_dbs={"C_Dn"})
        c_a = b1.add_contact("InA")
        c_r = b1.add_contact("InRst")
        ctu = b1.add_ctu("C_Up", 2)
        ctd = b1.add_ctd("C_Dn", 2, ld_var="InRst")
        rbf = b1.add_rbitfield("Bit0", 3)
        c_qu = b1.add_contact("C_Up", "QU")
        k_qu = b1.add_coil("OutQu")
        c_qd = b1.add_contact("C_Dn", "QD")
        k_qd = b1.add_coil("OutQd")
        b1.wire_powerrail((c_a, "in"), (c_r, "in"), (c_qu, "in"), (c_qd, "in"))
        b1.wire_pins(c_a, "out", (ctu, "CU"), (ctd, "CD"))
        b1.wire_pins(c_r, "out", (ctu, "R"), (rbf, "en"))
        b1.wire_pins(c_qu, "out", (k_qu, "in"))
        b1.wire_pins(c_qd, "out", (k_qd, "in"))

        b2 = FlgNetBuilder(valid_symbols=spec.plc_symbol_set(), valid_iec_dbs=spec.iec_db_set())
        nrm = b2.add_normalize(int_const(0), var_op("RawAI"), int_const(27648), "NormV")
        scl = b2.add_scale_x(real_const(0.0), var_op("NormV"), real_const(100.0), "EngV")
        cnv = b2.add_convert(var_op("RawAI"), "ConvV")
        b2.wire_powerrail((nrm, "en"))
        b2.wire_pins(nrm, "eno", (scl, "en"))
        b2.wire_pins(scl, "eno", (cnv, "en"))

        with tempfile.TemporaryDirectory() as tmp:
            ob_xml = Path(tmp) / "Main.xml"
            build_ob1_xml(
                [NetworkSpec(None, None, b1.to_element()), NetworkSpec(None, None, b2.to_element())],
                self.base_ob1,
                ob_xml,
                preserve_network_comments=False,
                ctu_dbs={"C_Up"},
                ctd_dbs={"C_Dn"},
            )
            sim = PlcSimulator.from_ob1(ob_xml, spec=spec, step_ms=50)
            sim.set("Bit0", True)
            sim.set("Bit1", True)
            sim.set("Bit2", True)
            sim.set("BitKeep", True)
            sim.set("RawAI", 13824)
            sim.pulse("InRst", hold_ms=50)
            self.assertFalse(sim.get("Bit0") or sim.get("Bit1") or sim.get("Bit2"))
            self.assertTrue(sim.get("BitKeep"))
            self.assertTrue(math.isclose(sim.get("EngV"), 50.0, rel_tol=1e-4))
            self.assertTrue(math.isclose(sim.get("ConvV"), 13824.0, rel_tol=1e-4))
            sim.pulse("InA", hold_ms=50)
            sim.pulse("InA", hold_ms=50)
            self.assertTrue(sim.get("OutQu"))
            self.assertTrue(sim.get("OutQd"))

            sim.add_invariant("must_fail_demo", lambda s: not s.get("BitKeep"))
            with self.assertRaises(InvariantViolationError):
                sim.scan()

    def test_route_b_fb_call_and_s7_1200_memory_reserve_strip(self) -> None:
        iface = build_interface_sections(
            inputs=[("i_En", "Bool")],
            outputs=[("q_Done", "Bool")],
            inouts=[("io_Acc", "Int")],
            statics=[("inst_T1", "TON_TIME", "1.0")],
            temps=[("temp_Tmp", "Bool")],
        )
        b = FlgNetBuilder(default_scope="LocalVariable", valid_iec_dbs={"inst_T1"})
        c_en = b.add_contact("i_En")
        ton = b.add_ton("inst_T1", time_const("T#200ms"))
        k_t = b.add_coil("temp_Tmp")
        k_d = b.add_coil("q_Done")
        add_p = b.add_math("Add", local_op("io_Acc"), int_const(1), "io_Acc")
        b.wire_powerrail((c_en, "in"))
        b.wire_pins(c_en, "out", (ton, "IN"))
        b.wire_pins(ton, "Q", (k_t, "in"))
        b.wire_pins(k_t, "out", (k_d, "in"), (add_p, "en"))

        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            fb_xml = td / "FB_Unit.xml"
            db_xml = td / "DB_Unit.xml"
            ob_xml = td / "Main.xml"
            build_fb_xml("FB_Unit", iface, [NetworkSpec(None, None, b.to_element())], fb_xml, target_cpu="S7-1200")
            self.assertNotIn("MemoryReserve", fb_xml.read_text(encoding="utf-8"))
            build_instance_db_xml("DB_Unit", "FB_Unit", iface, db_xml, block_number=10)
            build_ob1_call_fb_xml(
                "FB_Unit",
                "DB_Unit",
                inputs=[("i_En", "Bool", "G_En")],
                inouts=[("io_Acc", "Int", "G_Acc")],
                outputs=[("q_Done", "Bool", "G_Done")],
                backup_main_path=self.base_ob1,
                out_path=ob_xml,
            )
            sim = PlcSimulator.from_route_b(ob_xml, [fb_xml], step_ms=50)
            sim.set("G_En", True)
            sim.run_for(250)
            self.assertTrue(sim.get("G_Done"))
            self.assertGreaterEqual(sim.get("G_Acc"), 1)

    def test_real_exported_ext_analog_template_and_electrical_guardrails(self) -> None:
        tpl = locate_template("OB1_Ext_Analog_Template.xml")
        audit_lad_document(ET.parse(tpl).getroot())
        with self.assertRaises(ValueError):
            FlgNetBuilder(ctu_dbs={"C1"}).add_contact("C1", "Q")
        with self.assertRaises(ValueError):
            FlgNetBuilder(ctd_dbs={"C2"}).add_contact("C2", "Q")
        with self.assertRaises(ValueError):
            real_const("5")
        self.assertEqual(parse_s7_time_ms("T#1m30s"), 90000)

    def test_scl_generator_and_safety_linter(self) -> None:
        udt = SclUdt("UDT_Cfg", [SclVar("Sp", "Real", "5.0")])
        fc = SclFunction("FC_Id", "Real", inputs=[SclVar("i_X", "Real")], regions=[SclRegion("Ret", "#FC_Id := #i_X;")])
        fb = SclFunctionBlock(
            name="FB_SclUnit",
            inputs=[SclVar("i_Raw", "Int"), SclVar("i_Run", "Bool")],
            outputs=[SclVar("q_Out", "Real")],
            statics=[SclVar("stat_Step", "Int", "0"), SclVar("stat_Filt", "Real", "0.0"), SclVar("stat_PidErr", "Real"), SclVar("stat_PidPrevErr", "Real"), SclVar("stat_PidInteg", "Real"), SclVar("inst_T1", "TON_TIME")],
            temps=[SclVar("temp_Norm", "Real"), SclVar("temp_PidRaw", "Real")],
            regions=[
                SclRegion("Timers", "#inst_T1(IN := #i_Run, PT := T#1s);"),
                SclRegion("Scale", scl_analog_scale("#i_Raw", "#stat_Filt") + "\n" + scl_first_order_filter("#stat_Filt", "#stat_Filt")),
                SclRegion("SM", scl_state_machine_case("#stat_Step", [(0, "#stat_Step := 0;")], else_body="#stat_Step := 0;")),
                SclRegion("PID", scl_discrete_pid(enable_expr="#i_Run", sp_expr="50.0", pv_expr="#stat_Filt", out_var="#q_Out")),
            ],
        )
        db = SclDataBlock("DB_SclUnit", instance_of="FB_SclUnit")
        with tempfile.TemporaryDirectory() as tmp:
            info = write_scl_file([udt, fc, fb, db], Path(tmp) / "suite.scl", audit=True)
            self.assertTrue(info["ok"])

        self.assertFalse(audit_scl_source('FUNCTION_BLOCK "FB_X"\nBEGIN\nCASE #s OF\n 0: #a:=1;\nEND_CASE;\nEND_FUNCTION_BLOCK')["ok"])
        self.assertFalse(audit_scl_source('FUNCTION "FC_X" : Void\nBEGIN\n#a := SM0.0;\nEND_FUNCTION')["ok"])


class TestDemoHmiAndDeliverableGate(unittest.TestCase):
    def test_fullstack_offline_demo_and_deliverable_gate(self) -> None:
        from examples.demo_analog_pump.build_demo import run_demo

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            res = run_demo(out_dir=out_dir)
            self.assertTrue(res["ok"])
            self.assertEqual(res["spec_audit_errors"], 0)
            self.assertEqual(res["scenarios_passed"], "5/5")
            self.assertTrue(Path(str(res["preview_png"])).is_file())

            # Verify check_deliverable.py --plc-spec passes cleanly on generated demo
            proc = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "scripts" / "check_deliverable.py"),
                    "--plc-spec",
                    str(out_dir / "demo_analog_pump_spec.json"),
                    "--plc-build-dir",
                    str(out_dir),
                    "--json",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(proc.returncode, 0, proc.stdout)
            self.assertTrue(json.loads(proc.stdout)["ok"])

    def test_pdf_placeholder_gate_catches_leaks(self) -> None:
        from pypdf import PdfWriter

        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            bad_pdf = td / "report.pdf"
            w = PdfWriter()
            w.add_blank_page(width=200, height=200)
            w.add_metadata({"/Title": "课程报告 你的姓名"})
            with bad_pdf.open("wb") as f:
                w.write(f)
            proc = subprocess.run(
                [sys.executable, str(REPO_ROOT / "scripts" / "check_deliverable.py"), "--dir", str(td), "--all", "--json"],
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(proc.returncode, 2)
            self.assertFalse(json.loads(proc.stdout)["ok"])

    def test_advanced_hmi_template_lint_ok(self) -> None:
        res = lint_hmi_screen(locate_template("HMI_Screen_Advanced_KitchenSink.xml"))
        self.assertTrue(res["ok"], f"Advanced HMI template lint failed: {res['errors']}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
