"""Machine-Readable Single Source of Truth (spec.json) Driver & Cross-Artifact Consistency Auditor.

Eliminates Markdown <-> Python script drift by making `docs/<slug>_spec.json` the single authoritative
definition from which PLC tag tables, Classic HMI tag tables, Route A IEC DB `.scl` sources,
symbol whitelists (for LAD & HMI builders), and human-readable `docs/<slug>_spec.md` are derived.

CLI usage:
    python -m tia_core.spec generate --spec docs/<slug>_spec.json --out-dir build --md docs/<slug>_spec.md
    python -m tia_core.spec audit --spec docs/<slug>_spec.json --plc-tags ... --hmi-tags ... --lad ... --hmi-screen ... --json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .tags import (
    TagSpec,
    build_hmi_tag_table,
    build_iec_db_scl,
    build_plc_tag_table,
    validate_no_overlap,
)
from .xml_utils import local_tag

SCHEMA_VERSION = "1.0"

STANDARD_MB0_MB1_SYMBOLS: frozenset[str] = frozenset(
    {
        "System_Byte",
        "FirstScan",
        "DiagStatusUpdate",
        "AlwaysTRUE",
        "AlwaysFALSE",
        "Clock_Byte",
        "Clock_10Hz",
        "Clock_5Hz",
        "Clock_2.5Hz",
        "Clock_2Hz",
        "Clock_1.25Hz",
        "Clock_1Hz",
        "Clock_0.625Hz",
        "Clock_0.5Hz",
    }
)

MANDATORY_SCENARIO_CATEGORIES: tuple[str, ...] = (
    "standby",
    "validation",
    "cycle",
    "interlock",
    "estop",
)


@dataclass(frozen=True)
class HardwareSpec:
    plc: str = "PLC_1 [CPU 1511C-1 PN]"
    hmi: str = "HMI_1 [TP700 Comfort]"
    hmi_connection: str = "HMI_连接_1"
    hmi_cycle: str = "100 ms"
    reserve_mb0_mb1: bool = True

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> HardwareSpec:
        d = data or {}
        return cls(
            plc=str(d.get("plc", cls.plc)),
            hmi=str(d.get("hmi", cls.hmi)),
            hmi_connection=str(d.get("hmi_connection", cls.hmi_connection)),
            hmi_cycle=str(d.get("hmi_cycle", cls.hmi_cycle)),
            reserve_mb0_mb1=bool(d.get("reserve_mb0_mb1", True)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "plc": self.plc,
            "hmi": self.hmi,
            "hmi_connection": self.hmi_connection,
            "hmi_cycle": self.hmi_cycle,
            "reserve_mb0_mb1": self.reserve_mb0_mb1,
        }


@dataclass(frozen=True)
class IecDbSpec:
    ton: tuple[str, ...] = ()
    tof: tuple[str, ...] = ()
    tp: tuple[str, ...] = ()
    ctu: tuple[str, ...] = ()
    ctd: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> IecDbSpec:
        d = data or {}
        return cls(
            ton=tuple(str(x).strip() for x in (d.get("ton") or []) if str(x).strip()),
            tof=tuple(str(x).strip() for x in (d.get("tof") or []) if str(x).strip()),
            tp=tuple(str(x).strip() for x in (d.get("tp") or []) if str(x).strip()),
            ctu=tuple(str(x).strip() for x in (d.get("ctu") or []) if str(x).strip()),
            ctd=tuple(str(x).strip() for x in (d.get("ctd") or []) if str(x).strip()),
        )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"ton": list(self.ton), "ctu": list(self.ctu)}
        if self.tof:
            out["tof"] = list(self.tof)
        if self.tp:
            out["tp"] = list(self.tp)
        if self.ctd:
            out["ctd"] = list(self.ctd)
        return out


@dataclass(frozen=True)
class SpecTag:
    name: str
    data_type: str
    address: str
    comment: str = ""
    hmi: bool = False
    hmi_name: str | None = None
    group: str = ""
    polarity: str = ""  # e.g. "NO", "NC", ""

    def to_tag_spec(self) -> TagSpec:
        return TagSpec(
            name=self.name,
            data_type=self.data_type,
            address=self.address,
            comment=self.comment,
            hmi=self.hmi,
            hmi_name=self.hmi_name,
        )

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SpecTag:
        return cls(
            name=str(d["name"]).strip(),
            data_type=str(d["data_type"]).strip(),
            address=str(d["address"]).strip(),
            comment=str(d.get("comment", "")),
            hmi=bool(d.get("hmi", False)),
            hmi_name=(str(d["hmi_name"]).strip() if d.get("hmi_name") else None),
            group=str(d.get("group", "")),
            polarity=str(d.get("polarity", "")),
        )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "data_type": self.data_type,
            "address": self.address,
            "hmi": self.hmi,
        }
        if self.comment:
            out["comment"] = self.comment
        if self.hmi_name:
            out["hmi_name"] = self.hmi_name
        if self.group:
            out["group"] = self.group
        if self.polarity:
            out["polarity"] = self.polarity
        return out


@dataclass(frozen=True)
class SpecNetwork:
    index: int
    title: str
    comment: str = ""
    logic: str = ""

    @classmethod
    def from_dict(cls, d: dict[str, Any], default_index: int = 1) -> SpecNetwork:
        return cls(
            index=int(d.get("index", default_index)),
            title=str(d.get("title", "")).strip(),
            comment=str(d.get("comment", "")).strip(),
            logic=str(d.get("logic", "")).strip(),
        )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"index": self.index, "title": self.title}
        if self.comment:
            out["comment"] = self.comment
        if self.logic:
            out["logic"] = self.logic
        return out


@dataclass(frozen=True)
class SpecScenario:
    id: str
    category: str
    title: str
    inputs: str = ""
    expected: str = ""
    criteria: str = ""

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SpecScenario:
        return cls(
            id=str(d["id"]).strip(),
            category=str(d.get("category", "")).strip(),
            title=str(d["title"]).strip(),
            inputs=str(d.get("inputs", "")).strip(),
            expected=str(d.get("expected", "")).strip(),
            criteria=str(d.get("criteria", "")).strip(),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "category": self.category,
            "title": self.title,
            "inputs": self.inputs,
            "expected": self.expected,
            "criteria": self.criteria,
        }


@dataclass
class ProjectSpec:
    """Authoritative machine-readable project specification (Single Source of Truth)."""

    slug: str
    title: str
    tags: list[SpecTag]
    workflow: str = "plc-auto"
    build_mode: str = "route_a"
    preserve_plc_tag_comments: bool = True
    preserve_network_titles_and_comments: bool = True
    hardware: HardwareSpec = field(default_factory=HardwareSpec)
    iec_dbs: IecDbSpec = field(default_factory=IecDbSpec)
    networks: list[SpecNetwork] = field(default_factory=list)
    scenarios: list[SpecScenario] = field(default_factory=list)
    fb_name: str = ""
    db_name: str = ""
    hmi_theme: str = ""
    notes: str = ""
    schema_version: str = SCHEMA_VERSION

    def validate(self) -> dict[str, int]:
        """Validate schema invariants, bit-level zero overlap, and ASCII IEC DB names."""
        if not re.match(r"^[a-z0-9][a-z0-9_]{0,47}$", self.slug):
            raise ValueError(f"Invalid spec slug {self.slug!r}: expected lowercase ASCII snake_case")
        if self.workflow not in ("standard", "plc-auto"):
            raise ValueError(f"Unsupported workflow {self.workflow!r}: expected 'standard' or 'plc-auto'")
        if self.build_mode not in ("route_a", "route_b"):
            raise ValueError(f"Unsupported build_mode {self.build_mode!r}: expected 'route_a' or 'route_b'")

        ident_re = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
        seen_dbs: set[str] = set()
        for kind, names in (
            ("TON", self.iec_dbs.ton),
            ("TOF", self.iec_dbs.tof),
            ("TP", self.iec_dbs.tp),
            ("CTU", self.iec_dbs.ctu),
            ("CTD", self.iec_dbs.ctd),
        ):
            for db in names:
                if not db.isascii() or not ident_re.match(db):
                    raise ValueError(f"{kind} DB name must be pure ASCII identifier: {db!r}")
                if db in seen_dbs:
                    raise ValueError(f"Duplicate IEC DB name in spec: {db!r}")
                seen_dbs.add(db)

        overlap_stats = validate_no_overlap(
            self.tag_specs(),
            reserve_mb0_mb1=self.hardware.reserve_mb0_mb1,
            require_comments=self.preserve_plc_tag_comments,
        )
        return {
            **overlap_stats,
            "hmi_tags": len(self.hmi_tag_whitelist()) - 1,  # exclude internal Tag_ScreenNumber
            "ton_dbs": len(self.iec_dbs.ton),
            "tof_dbs": len(self.iec_dbs.tof),
            "tp_dbs": len(self.iec_dbs.tp),
            "ctu_dbs": len(self.iec_dbs.ctu),
            "ctd_dbs": len(self.iec_dbs.ctd),
            "networks": len(self.networks),
            "scenarios": len(self.scenarios),
        }

    # --- Derived Whitelists & Views ---

    def tag_specs(self) -> list[TagSpec]:
        return [t.to_tag_spec() for t in self.tags]

    def plc_symbol_set(self, *, include_mb0_mb1: bool = True) -> set[str]:
        syms = {t.name for t in self.tags}
        if include_mb0_mb1 and self.hardware.reserve_mb0_mb1:
            syms |= STANDARD_MB0_MB1_SYMBOLS
        return syms

    def hmi_tag_whitelist(self) -> set[str]:
        wl = {"Tag_ScreenNumber"}
        for t in self.tags:
            if t.hmi and t.data_type != "Time":
                wl.add(t.hmi_name or t.name)
        return wl

    def iec_db_set(self) -> set[str]:
        return (
            set(self.iec_dbs.ton)
            | set(self.iec_dbs.tof)
            | set(self.iec_dbs.tp)
            | set(self.iec_dbs.ctu)
            | set(self.iec_dbs.ctd)
        )

    def ctu_db_set(self) -> set[str]:
        return set(self.iec_dbs.ctu)

    def ctd_db_set(self) -> set[str]:
        return set(self.iec_dbs.ctd)

    # --- Serialization ---

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ProjectSpec:
        spec = cls(
            schema_version=str(data.get("schema_version", SCHEMA_VERSION)),
            slug=str(data["slug"]).strip(),
            title=str(data["title"]).strip(),
            workflow=str(data.get("workflow", "plc-auto")).strip(),
            build_mode=str(data.get("build_mode", "route_a")).strip(),
            preserve_plc_tag_comments=bool(data.get("preserve_plc_tag_comments", True)),
            preserve_network_titles_and_comments=bool(data.get("preserve_network_titles_and_comments", True)),
            hardware=HardwareSpec.from_dict(data.get("hardware")),
            iec_dbs=IecDbSpec.from_dict(data.get("iec_dbs")),
            tags=[SpecTag.from_dict(item) for item in (data.get("tags") or [])],
            networks=[
                SpecNetwork.from_dict(item, default_index=i)
                for i, item in enumerate(data.get("networks") or [], start=1)
            ],
            scenarios=[SpecScenario.from_dict(item) for item in (data.get("scenarios") or [])],
            fb_name=str(data.get("fb_name", "")).strip(),
            db_name=str(data.get("db_name", "")).strip(),
            hmi_theme=str(data.get("hmi_theme", "")).strip(),
            notes=str(data.get("notes", "")).strip(),
        )
        spec.validate()
        return spec

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "schema_version": self.schema_version,
            "slug": self.slug,
            "title": self.title,
            "workflow": self.workflow,
            "build_mode": self.build_mode,
            "preserve_plc_tag_comments": self.preserve_plc_tag_comments,
            "preserve_network_titles_and_comments": self.preserve_network_titles_and_comments,
            "hardware": self.hardware.to_dict(),
            "iec_dbs": self.iec_dbs.to_dict(),
            "tags": [t.to_dict() for t in self.tags],
            "networks": [n.to_dict() for n in self.networks],
            "scenarios": [s.to_dict() for s in self.scenarios],
        }
        if self.fb_name:
            out["fb_name"] = self.fb_name
        if self.db_name:
            out["db_name"] = self.db_name
        if self.hmi_theme:
            out["hmi_theme"] = self.hmi_theme
        if self.notes:
            out["notes"] = self.notes
        return out

    @classmethod
    def load(cls, path: Path) -> ProjectSpec:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls.from_dict(raw)

    def save(self, path: Path) -> Path:
        self.validate()
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return out

    # --- Deterministic Artifact Generators ---

    def build_plc_tags(
        self,
        out_path: Path,
        *,
        base_xml: Path | None = None,
        table_name: str = "默认变量表",
        workspace_root: Path | None = None,
    ) -> dict[str, int | str]:
        return build_plc_tag_table(
            self.tag_specs(),
            out_path,
            preserve_comments=self.preserve_plc_tag_comments,
            base_xml=base_xml,
            table_name=table_name,
            reserve_mb0_mb1=self.hardware.reserve_mb0_mb1,
            workspace_root=workspace_root,
        )

    def build_hmi_tags(
        self,
        out_path: Path,
        *,
        base_hmi_xml: Path | None = None,
        table_name: str = "默认变量表",
        workspace_root: Path | None = None,
    ) -> dict[str, int | str]:
        return build_hmi_tag_table(
            self.tag_specs(),
            out_path,
            base_hmi_xml=base_hmi_xml,
            connection_name=self.hardware.hmi_connection,
            table_name=table_name,
            acquisition_cycle=self.hardware.hmi_cycle,
            skip_time_tags=True,
            workspace_root=workspace_root,
        )

    def build_iec_dbs(
        self,
        out_path: Path,
        *,
        workspace_root: Path | None = None,
    ) -> dict[str, int | str] | None:
        if not any((self.iec_dbs.ton, self.iec_dbs.tof, self.iec_dbs.tp, self.iec_dbs.ctu, self.iec_dbs.ctd)):
            return None
        return build_iec_db_scl(
            self.iec_dbs.ton,
            self.iec_dbs.ctu,
            out_path,
            tof_dbs=self.iec_dbs.tof,
            tp_dbs=self.iec_dbs.tp,
            ctd_dbs=self.iec_dbs.ctd,
            workspace_root=workspace_root,
        )

    def render_markdown(self, out_path: Path | None = None) -> str:
        """Render a 100%-consistent human-readable docs/<slug>_spec.md directly from spec.json."""
        self.validate()
        lines: list[str] = [
            "---",
            f"workflow: {self.workflow}",
            f"build_mode: {self.build_mode}",
            f"preserve_plc_tag_comments: {'true' if self.preserve_plc_tag_comments else 'false'}",
            f"preserve_network_titles_and_comments: {'true' if self.preserve_network_titles_and_comments else 'false'}",
            f'hardware_plc: "{self.hardware.plc}"',
            f'hardware_hmi: "{self.hardware.hmi}"',
            f'ssot_spec: "docs/{self.slug}_spec.json"',
        ]
        if self.hmi_theme:
            lines.append(f'hmi_theme: "{self.hmi_theme}"')
        lines.extend(["---", "", f"# {self.title}", ""])
        if self.notes:
            lines.extend([f"> {self.notes}", ""])

        # Section 1: Environment & Blocks
        lines.extend([
            "## 1. 环境、模式与块声明",
            "",
            f"- **工程代号（slug）**：`{self.slug}`（单一真相源：`docs/{self.slug}_spec.json`）",
            f"- **交付模式 / 架构**：`{self.workflow}` / `{self.build_mode}`",
            f"- **目标 PLC**：`{self.hardware.plc}`（保留 `MB0`/`MB1`：`{'是' if self.hardware.reserve_mb0_mb1 else '否'}`）",
            f"- **目标 HMI**：`{self.hardware.hmi}`（连接 `{self.hardware.hmi_connection}`，采集周期 `{self.hardware.hmi_cycle}`）",
        ])
        if self.fb_name:
            lines.append(f"- **功能块 / 背景 DB**：`{self.fb_name}` / `{self.db_name or 'InstanceDB'}`")
        lines.append("")

        # Section 2: PLC & HMI Tags
        hmi_count = len(self.hmi_tag_whitelist()) - 1
        lines.extend([
            f"## 2. 外部 PLC 全局变量与 I/O 分配表（共 {len(self.tags)} 个用户变量，映射 HMI {hmi_count} 个）",
            "",
        ])
        if self.preserve_plc_tag_comments:
            lines.append("| 序号 | 分区 | 变量名 | 类型 | 地址 | 极性 | 映射 HMI | 中文注释 |")
            lines.append("| :---: | :--- | :--- | :---: | :---: | :---: | :---: | :--- |")
            for idx, t in enumerate(self.tags, start=1):
                hmi_flag = "是" if (t.hmi and t.data_type != "Time") else "否"
                lines.append(
                    f"| {idx} | {t.group or '-'} | `{t.name}` | `{t.data_type}` | `{t.address}` | "
                    f"{t.polarity or '-'} | {hmi_flag} | {t.comment} |"
                )
        else:
            lines.append("| 序号 | 变量名 | 类型 | 地址 | 映射 HMI |")
            lines.append("| :---: | :--- | :---: | :---: | :---: |")
            for idx, t in enumerate(self.tags, start=1):
                hmi_flag = "是" if (t.hmi and t.data_type != "Time") else "否"
                lines.append(f"| {idx} | `{t.name}` | `{t.data_type}` | `{t.address}` | {hmi_flag} |")
        lines.append("")

        # Section 3: IEC DBs
        lines.extend(["## 3. 独立 IEC 定时器 / 计数器 DB 清单", ""])
        if not any((self.iec_dbs.ton, self.iec_dbs.tof, self.iec_dbs.tp, self.iec_dbs.ctu, self.iec_dbs.ctd)):
            lines.append("- 本工程不使用独立外部源 `TON`/`TOF`/`TP`/`CTU`/`CTD` 单背景 DB。")
        else:
            for name in self.iec_dbs.ton:
                lines.append(f"- `TON_TIME` v1.0：`{name}`")
            for name in self.iec_dbs.tof:
                lines.append(f"- `TOF_TIME` v1.0：`{name}`")
            for name in self.iec_dbs.tp:
                lines.append(f"- `TP_TIME` v1.0：`{name}`")
            for name in self.iec_dbs.ctu:
                lines.append(f"- `CTU_INT` v1.0：`{name}`（跨网络触点访问到达位必须使用 `.QU`）")
            for name in self.iec_dbs.ctd:
                lines.append(f"- `CTD_INT` v1.0：`{name}`（跨网络触点访问到达位必须使用 `.QD`）")
        lines.append("")

        # Section 4: Networks
        lines.extend([f"## 4. 程序段清单（共 {len(self.networks)} 段）", ""])
        if not self.networks:
            lines.append("- 待补充程序段定义。")
        else:
            for net in self.networks:
                if self.preserve_network_titles_and_comments:
                    cmt = f" — {net.comment}" if net.comment else ""
                    lines.append(f"{net.index}. **Network {net.index}**：`{net.title}`{cmt}")
                else:
                    lines.append(f"{net.index}. **Network {net.index}**：{net.logic or net.title}")
        lines.append("")

        # Section 5: PLCSIM Scenarios
        lines.extend(["## 5. PLCSIM 联合仿真验收用例表", ""])
        if not self.scenarios:
            lines.append("- 尚未声明仿真场景（建议覆盖 standby / validation / cycle / interlock / estop 5 类场景）。")
        else:
            lines.append("| 用例编号 | 类别 | 测试场景 | 输入操作与等待时间 | 预期输出与状态 | 通过判定标准 |")
            lines.append("| :---: | :---: | :--- | :--- | :--- | :--- |")
            for sc in self.scenarios:
                lines.append(
                    f"| `{sc.id}` | `{sc.category}` | {sc.title} | {sc.inputs or '-'} | "
                    f"{sc.expected or '-'} | {sc.criteria or '-'} |"
                )
        lines.append("")

        text = "\n".join(lines)
        if out_path is not None:
            out = Path(out_path)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text, encoding="utf-8")
        return text

    @classmethod
    def from_existing_artifacts(
        cls,
        *,
        slug: str,
        title: str,
        plc_tags_xml: Path,
        hmi_tags_xml: Path | None = None,
        iec_scl: Path | None = None,
        lad_xml: Path | None = None,
        workflow: str = "plc-auto",
        build_mode: str = "route_a",
    ) -> ProjectSpec:
        """Bootstrap a spec.json from existing generated PLC/HMI XML & SCL artifacts."""
        hmi_plc_names: set[str] = set()
        hmi_conn = "HMI_连接_1"
        hmi_cycle = "100 ms"
        if hmi_tags_xml is not None and Path(hmi_tags_xml).is_file():
            hroot = ET.parse(hmi_tags_xml).getroot()
            for tag in hroot.findall("./Hmi.Tag.TagTable/ObjectList/Hmi.Tag.Tag"):
                conn_el = tag.find("./LinkList/Connection/Name")
                ctrl_el = tag.find("./LinkList/ControllerTag/Name")
                cyc_el = tag.find("./LinkList/AcquisitionCycle/Name")
                if conn_el is not None and conn_el.text:
                    hmi_conn = conn_el.text.strip()
                if cyc_el is not None and cyc_el.text:
                    hmi_cycle = cyc_el.text.strip()
                if ctrl_el is not None and ctrl_el.text:
                    hmi_plc_names.add(ctrl_el.text.strip())

        proot = ET.parse(plc_tags_xml).getroot()
        spec_tags: list[SpecTag] = []
        has_comments = False
        for tag in proot.findall("./SW.Tags.PlcTagTable/ObjectList/SW.Tags.PlcTag"):
            al = tag.find("AttributeList")
            if al is None:
                continue
            addr = (al.findtext("LogicalAddress") or "").strip()
            if addr.startswith("%MB0") or addr.startswith("%MB1") or addr.startswith("%M0.") or addr.startswith("%M1."):
                continue
            name = (al.findtext("Name") or "").strip()
            dt = (al.findtext("DataTypeName") or "").strip()
            cmt_el = tag.find(
                "./ObjectList/MultilingualText[@CompositionName='Comment']"
                "/ObjectList/MultilingualTextItem/AttributeList/Text"
            )
            cmt = (cmt_el.text or "").strip() if cmt_el is not None else ""
            if cmt:
                has_comments = True
            spec_tags.append(
                SpecTag(
                    name=name,
                    data_type=dt,
                    address=addr,
                    comment=cmt,
                    hmi=(name in hmi_plc_names),
                )
            )

        tons: list[str] = []
        tofs: list[str] = []
        tps: list[str] = []
        ctus: list[str] = []
        ctds: list[str] = []
        if iec_scl is not None and Path(iec_scl).is_file():
            scl_text = Path(iec_scl).read_text(encoding="ascii")
            for m in re.finditer(
                r'DATA_BLOCK\s+"([^"]+)"\s+\{[^}]*InstructionName\s*:=\s*\'([^\']+)\'[^}]*\}',
                scl_text,
                re.S,
            ):
                db_name, db_type = m.group(1), m.group(2).upper()
                if db_type.startswith("TON"):
                    tons.append(db_name)
                elif db_type.startswith("TOF"):
                    tofs.append(db_name)
                elif db_type.startswith("TP"):
                    tps.append(db_name)
                elif db_type.startswith("CTU"):
                    ctus.append(db_name)
                elif db_type.startswith("CTD"):
                    ctds.append(db_name)

        networks: list[SpecNetwork] = []
        has_net_titles = False
        if lad_xml is not None and Path(lad_xml).is_file():
            lroot = ET.parse(lad_xml).getroot()
            for idx, cu in enumerate(lroot.findall(".//SW.Blocks.CompileUnit"), start=1):
                t_el = cu.find(
                    "./ObjectList/MultilingualText[@CompositionName='Title']"
                    "/ObjectList/MultilingualTextItem/AttributeList/Text"
                )
                c_el = cu.find(
                    "./ObjectList/MultilingualText[@CompositionName='Comment']"
                    "/ObjectList/MultilingualTextItem/AttributeList/Text"
                )
                t_txt = (t_el.text or "").strip() if t_el is not None else ""
                c_txt = (c_el.text or "").strip() if c_el is not None else ""
                if t_txt or c_txt:
                    has_net_titles = True
                networks.append(SpecNetwork(index=idx, title=t_txt or f"Network {idx}", comment=c_txt))

        return cls(
            slug=slug,
            title=title,
            workflow=workflow,
            build_mode=build_mode,
            preserve_plc_tag_comments=has_comments,
            preserve_network_titles_and_comments=has_net_titles,
            hardware=HardwareSpec(hmi_connection=hmi_conn, hmi_cycle=hmi_cycle),
            iec_dbs=IecDbSpec(ton=tuple(tons), tof=tuple(tofs), tp=tuple(tps), ctu=tuple(ctus), ctd=tuple(ctds)),
            tags=spec_tags,
            networks=networks,
        )


# ==============================================================================
# Cross-Artifact Consistency Auditor
# ==============================================================================


def audit_cross_consistency(
    spec: ProjectSpec,
    *,
    plc_tags_xml: Path | None = None,
    hmi_tags_xml: Path | None = None,
    iec_scl: Path | None = None,
    lad_xml: Path | None = None,
    hmi_screen_xml: Path | None = None,
    spec_md: Path | None = None,
) -> dict[str, Any]:
    """Cross-verify all generated PLC/HMI/SCL/MD artifacts against spec.json."""
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    checked: list[str] = []

    try:
        spec.validate()
    except Exception as exc:
        errors.append({"artifact": "spec.json", "code": "spec_invalid", "detail": str(exc)})

    expected_plc = {t.name: (t.data_type, t.address) for t in spec.tags}
    expected_hmi_ext = {(t.hmi_name or t.name): (t.name, t.data_type) for t in spec.tags if t.hmi and t.data_type != "Time"}
    valid_plc_syms = spec.plc_symbol_set(include_mb0_mb1=True)
    valid_dbs = spec.iec_db_set()
    valid_hmi_wl = spec.hmi_tag_whitelist()

    # 1. PLC Tags XML
    if plc_tags_xml is not None:
        p = Path(plc_tags_xml)
        checked.append(f"plc_tags:{p.name}")
        if not p.is_file():
            errors.append({"artifact": str(p), "code": "missing_file", "detail": "PLC tag XML not found"})
        else:
            root = ET.parse(p).getroot()
            actual_plc: dict[str, tuple[str, str]] = {}
            for el in root.findall("./SW.Tags.PlcTagTable/ObjectList/SW.Tags.PlcTag"):
                al = el.find("AttributeList")
                if al is None:
                    continue
                addr = (al.findtext("LogicalAddress") or "").strip()
                if addr.startswith("%MB0") or addr.startswith("%MB1") or addr.startswith("%M0.") or addr.startswith("%M1."):
                    continue
                name = (al.findtext("Name") or "").strip()
                dt = (al.findtext("DataTypeName") or "").strip()
                actual_plc[name] = (dt, addr)

            missing = sorted(set(expected_plc) - set(actual_plc))
            extra = sorted(set(actual_plc) - set(expected_plc))
            if missing:
                errors.append({"artifact": p.name, "code": "plc_tags_missing", "detail": f"Missing in XML: {missing}"})
            if extra:
                errors.append({"artifact": p.name, "code": "plc_tags_extra", "detail": f"Undeclared in spec.json: {extra}"})
            for name in sorted(set(expected_plc) & set(actual_plc)):
                if expected_plc[name] != actual_plc[name]:
                    errors.append({
                        "artifact": p.name,
                        "code": "plc_tag_mismatch",
                        "detail": f"{name}: spec={expected_plc[name]} vs xml={actual_plc[name]}",
                    })

    # 2. HMI Tags XML
    if hmi_tags_xml is not None:
        p = Path(hmi_tags_xml)
        checked.append(f"hmi_tags:{p.name}")
        if not p.is_file():
            errors.append({"artifact": str(p), "code": "missing_file", "detail": "HMI tag XML not found"})
        else:
            root = ET.parse(p).getroot()
            actual_hmi_ext: dict[str, tuple[str, str]] = {}
            has_screen_num_uint = False
            for el in root.findall("./Hmi.Tag.TagTable/ObjectList/Hmi.Tag.Tag"):
                name = (el.findtext("./AttributeList/Name") or "").strip()
                conn = el.find("./LinkList/Connection/Name")
                dt = (el.findtext("./LinkList/DataType/Name") or "").strip()
                if conn is None:
                    if name == "Tag_ScreenNumber" and dt == "UInt":
                        has_screen_num_uint = True
                    continue
                ctrl = (el.findtext("./LinkList/ControllerTag/Name") or "").strip()
                coding = (el.findtext("./AttributeList/Coding") or "").strip()
                length = (el.findtext("./AttributeList/Length") or "").strip()
                cycle = (el.findtext("./LinkList/AcquisitionCycle/Name") or "").strip()
                actual_hmi_ext[name] = (ctrl, dt)
                if dt == "Real" and (coding != "IEEE754Float" or length != "4"):
                    errors.append({
                        "artifact": p.name,
                        "code": "hmi_real_coding",
                        "detail": f"Real HMI tag {name!r} has Coding={coding}, Length={length}",
                    })
                if cycle != spec.hardware.hmi_cycle:
                    warnings.append({
                        "artifact": p.name,
                        "code": "hmi_cycle_diff",
                        "detail": f"HMI tag {name!r} cycle={cycle!r} != spec {spec.hardware.hmi_cycle!r}",
                    })

            if not has_screen_num_uint:
                errors.append({
                    "artifact": p.name,
                    "code": "missing_tag_screen_number",
                    "detail": "Internal UInt Tag_ScreenNumber missing (risks 模板_1 compile error)",
                })
            missing = sorted(set(expected_hmi_ext) - set(actual_hmi_ext))
            extra = sorted(set(actual_hmi_ext) - set(expected_hmi_ext))
            if missing:
                errors.append({"artifact": p.name, "code": "hmi_tags_missing", "detail": f"Missing in HMI XML: {missing}"})
            if extra:
                errors.append({"artifact": p.name, "code": "hmi_tags_extra", "detail": f"Extra in HMI XML: {extra}"})
            for name in sorted(set(expected_hmi_ext) & set(actual_hmi_ext)):
                if expected_hmi_ext[name] != actual_hmi_ext[name]:
                    errors.append({
                        "artifact": p.name,
                        "code": "hmi_tag_mismatch",
                        "detail": f"{name}: spec={expected_hmi_ext[name]} vs xml={actual_hmi_ext[name]}",
                    })

    # 3. Route A IEC DB SCL
    if iec_scl is not None:
        p = Path(iec_scl)
        checked.append(f"iec_scl:{p.name}")
        if not p.is_file():
            errors.append({"artifact": str(p), "code": "missing_file", "detail": "IEC DB SCL file not found"})
        else:
            raw = p.read_bytes()
            if raw.startswith(b"\xef\xbb\xbf"):
                errors.append({"artifact": p.name, "code": "scl_has_bom", "detail": "SCL must be pure ASCII without BOM"})
            try:
                text = raw.decode("ascii")
            except UnicodeDecodeError as exc:
                errors.append({"artifact": p.name, "code": "scl_non_ascii", "detail": str(exc)})
                text = ""
            found_tons: set[str] = set()
            found_tofs: set[str] = set()
            found_tps: set[str] = set()
            found_ctus: set[str] = set()
            found_ctds: set[str] = set()
            for m in re.finditer(
                r'DATA_BLOCK\s+"([^"]+)"\s+\{[^}]*InstructionName\s*:=\s*\'([^\']+)\'[^}]*\}',
                text,
                re.S,
            ):
                db_n, db_t = m.group(1), m.group(2).upper()
                if db_t.startswith("TON"):
                    found_tons.add(db_n)
                elif db_t.startswith("TOF"):
                    found_tofs.add(db_n)
                elif db_t.startswith("TP"):
                    found_tps.add(db_n)
                elif db_t.startswith("CTU"):
                    found_ctus.add(db_n)
                elif db_t.startswith("CTD"):
                    found_ctds.add(db_n)
            for label, expected_set, actual_set in (
                ("TON", set(spec.iec_dbs.ton), found_tons),
                ("TOF", set(spec.iec_dbs.tof), found_tofs),
                ("TP", set(spec.iec_dbs.tp), found_tps),
                ("CTU", set(spec.iec_dbs.ctu), found_ctus),
                ("CTD", set(spec.iec_dbs.ctd), found_ctds),
            ):
                if actual_set != expected_set:
                    errors.append({
                        "artifact": p.name,
                        "code": f"scl_{label.lower()}_mismatch",
                        "detail": f"{label} DBs mismatch: spec={sorted(expected_set)} vs scl={sorted(actual_set)}",
                    })

    # 4. LAD Block XML (GlobalVariable accesses & IEC Instances)
    if lad_xml is not None:
        p = Path(lad_xml)
        checked.append(f"lad:{p.name}")
        if not p.is_file():
            errors.append({"artifact": str(p), "code": "missing_file", "detail": "LAD XML not found"})
        else:
            root = ET.parse(p).getroot()
            unknown_syms: set[str] = set()
            unknown_dbs: set[str] = set()
            for elem in root.iter():
                tag = local_tag(elem.tag)
                if tag == "Access" and elem.attrib.get("Scope") == "GlobalVariable":
                    comps = [c.attrib["Name"] for c in elem.iter() if local_tag(c.tag) == "Component" and "Name" in c.attrib]
                    if len(comps) == 1:
                        if comps[0] not in valid_plc_syms:
                            unknown_syms.add(comps[0])
                    elif len(comps) >= 2:
                        if comps[0] not in valid_dbs and comps[0] not in valid_plc_syms:
                            unknown_dbs.add(comps[0])
                elif tag == "Instance" and elem.attrib.get("Scope") == "GlobalVariable":
                    comps = [c.attrib["Name"] for c in elem.iter() if local_tag(c.tag) == "Component" and "Name" in c.attrib]
                    if comps and comps[0] not in valid_dbs and comps[0] != spec.db_name:
                        unknown_dbs.add(comps[0])
            if unknown_syms:
                errors.append({
                    "artifact": p.name,
                    "code": "lad_unknown_global_symbols",
                    "detail": f"LAD references symbols missing from spec.json: {sorted(unknown_syms)}",
                })
            if unknown_dbs:
                errors.append({
                    "artifact": p.name,
                    "code": "lad_unknown_dbs",
                    "detail": f"LAD references DBs missing from spec.json: {sorted(unknown_dbs)}",
                })

    # 5. HMI Screen XML
    if hmi_screen_xml is not None:
        p = Path(hmi_screen_xml)
        checked.append(f"hmi_screen:{p.name}")
        if not p.is_file():
            errors.append({"artifact": str(p), "code": "missing_file", "detail": "HMI screen XML not found"})
        else:
            root = ET.parse(p).getroot()
            bad_tags: set[str] = set()
            for el in root.findall(".//LinkList/Tag/Name"):
                if el.text and el.text.strip():
                    tname = el.text.strip()
                    if tname not in valid_hmi_wl:
                        bad_tags.add(tname)
            # Only treat FunctionListEntryParameter <Value> as an HMI tag when parameter Name == 'Tag'
            # (excludes ActivateScreen 'Screen name' navigation targets!)
            for param in root.findall(".//Hmi.Event.FunctionListEntryParameter"):
                pname = (param.findtext("./AttributeList/Name") or "").strip()
                if pname == "Tag":
                    for el in param.findall("./LinkList/Value/Name"):
                        if el.text and el.text.strip():
                            tname = el.text.strip()
                            if tname not in valid_hmi_wl:
                                bad_tags.add(tname)
            if bad_tags:
                errors.append({
                    "artifact": p.name,
                    "code": "hmi_screen_unknown_tags",
                    "detail": f"HMI screen references tags not in spec HMI whitelist: {sorted(bad_tags)}",
                })

    # 6. Markdown Spec cross-check
    if spec_md is not None:
        p = Path(spec_md)
        checked.append(f"spec_md:{p.name}")
        if not p.is_file():
            errors.append({"artifact": str(p), "code": "missing_file", "detail": "Markdown spec not found"})
        else:
            md_text = p.read_text(encoding="utf-8")
            missing_in_md = [t.name for t in spec.tags if t.name not in md_text]
            if missing_in_md:
                errors.append({
                    "artifact": p.name,
                    "code": "md_missing_tags",
                    "detail": f"Markdown spec omits {len(missing_in_md)} tags from spec.json: {missing_in_md[:10]}",
                })

    # Check 5-scenario coverage warning
    if spec.scenarios:
        cats = {s.category for s in spec.scenarios}
        missing_cats = [c for c in MANDATORY_SCENARIO_CATEGORIES if c not in cats]
        if missing_cats:
            warnings.append({
                "artifact": "spec.json",
                "code": "incomplete_scenarios",
                "detail": f"Missing recommended PLCSIM scenario categories: {missing_cats}",
            })

    return {
        "ok": len(errors) == 0,
        "slug": spec.slug,
        "checked_artifacts": checked,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
    }


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    parser = argparse.ArgumentParser(description="tia_core Single Source of Truth (spec.json) CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_gen = sub.add_parser("generate", help="Generate PLC tags, HMI tags, IEC DB SCL, and spec.md from spec.json")
    p_gen.add_argument("--spec", type=Path, required=True)
    p_gen.add_argument("--out-dir", type=Path, default=Path("build"))
    p_gen.add_argument("--base-plc-tags", type=Path, default=None)
    p_gen.add_argument("--base-hmi-tags", type=Path, default=None)
    p_gen.add_argument("--md", type=Path, default=None, help="Optional output path for rendered docs/<slug>_spec.md")
    p_gen.add_argument("--json", action="store_true")

    p_aud = sub.add_parser("audit", help="Cross-verify all artifacts against spec.json")
    p_aud.add_argument("--spec", type=Path, required=True)
    p_aud.add_argument("--plc-tags", type=Path, default=None)
    p_aud.add_argument("--hmi-tags", type=Path, default=None)
    p_aud.add_argument("--scl", type=Path, default=None)
    p_aud.add_argument("--lad", type=Path, default=None)
    p_aud.add_argument("--hmi-screen", type=Path, default=None)
    p_aud.add_argument("--md", type=Path, default=None)
    p_aud.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    spec = ProjectSpec.load(args.spec)

    if args.cmd == "generate":
        out_dir = args.out_dir
        res: dict[str, Any] = {"ok": True, "slug": spec.slug}
        res["plc_tags"] = spec.build_plc_tags(out_dir / f"PLC_Tags_{spec.slug}.xml", base_xml=args.base_plc_tags)
        if len(spec.hmi_tag_whitelist()) > 1:
            res["hmi_tags"] = spec.build_hmi_tags(out_dir / f"HMI_Tags_{spec.slug}.xml", base_hmi_xml=args.base_hmi_tags)
        scl_res = spec.build_iec_dbs(out_dir / f"route_a_iec_dbs_{spec.slug}.scl")
        if scl_res is not None:
            res["iec_dbs"] = scl_res
        if args.md is not None:
            spec.render_markdown(args.md)
            res["spec_md"] = str(args.md)
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(f"[SPEC GENERATE OK] slug={spec.slug} -> {out_dir}")
        return 0

    report = audit_cross_consistency(
        spec,
        plc_tags_xml=args.plc_tags,
        hmi_tags_xml=args.hmi_tags,
        iec_scl=args.scl,
        lad_xml=args.lad,
        hmi_screen_xml=args.hmi_screen,
        spec_md=args.md,
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        status = "PASS" if report["ok"] else "FAIL"
        print(
            f"[SPEC AUDIT {status}] slug={spec.slug} checked={len(report['checked_artifacts'])} "
            f"errors={report['error_count']} warnings={report['warning_count']}"
        )
        for err in report["errors"]:
            print(f"  [ERROR] {err['artifact']}::{err['code']} -> {err['detail']}")
        for warn in report["warnings"]:
            print(f"  [WARN]  {warn['artifact']}::{warn['code']} -> {warn['detail']}")
    return 0 if report["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
