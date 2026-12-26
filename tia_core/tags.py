"""PLC tag table, Classic WinCC HMI tag table, bit-overlap auditor, and IEC DB SCL builder."""

from __future__ import annotations

import copy
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

from .config import locate_template
from .xml_utils import assert_unique_ids, reassign_hex_ids, serialize_xml_crlf

_RE_BIT = re.compile(r"^%([IQM])(\d+)\.([0-7])$")
_RE_BYTE = re.compile(r"^%([IQM])B(\d+)$")
_RE_WORD = re.compile(r"^%([IQM])W(\d+)$")
_RE_DWORD = re.compile(r"^%([IQM])D(\d+)$")

_HMI_TYPE_ENCODING: dict[str, tuple[str, str]] = {
    "Bool": ("Binary", "1"),
    "Byte": ("Binary", "1"),
    "USInt": ("Binary", "1"),
    "SInt": ("Binary", "1"),
    "Int": ("Binary", "2"),
    "UInt": ("Binary", "2"),
    "Word": ("Binary", "2"),
    "DInt": ("Binary", "4"),
    "UDInt": ("Binary", "4"),
    "DWord": ("Binary", "4"),
    "Real": ("IEEE754Float", "4"),
}


@dataclass(frozen=True)
class TagSpec:
    """Single Source of Truth definition for a global PLC tag (and optional HMI mirror)."""

    name: str
    data_type: str
    address: str
    comment: str = ""
    hmi: bool = False
    hmi_name: str | None = None


@dataclass(frozen=True)
class HmiTagSpec:
    """Explicit Classic WinCC HMI tag binding."""

    hmi_name: str
    plc_name: str
    data_type: str


def address_bits(name: str, data_type: str, addr: str) -> set[tuple[str, int, int]]:
    """Expand a Siemens S7-1200/1500 logical address into exact (area, byte, bit) tuples."""
    addr = addr.strip()
    if m := _RE_BIT.match(addr):
        if data_type != "Bool":
            raise ValueError(f"Bit address must be Bool: {name} ({data_type} {addr})")
        return {(m.group(1), int(m.group(2)), int(m.group(3)))}

    if m := _RE_BYTE.match(addr):
        if data_type not in ("Byte", "USInt", "SInt", "Char"):
            raise ValueError(f"Byte address type mismatch: {name} ({data_type} {addr})")
        area, byte_idx = m.group(1), int(m.group(2))
        return {(area, byte_idx, bit) for bit in range(8)}

    if m := _RE_WORD.match(addr):
        if data_type not in ("Int", "UInt", "Word"):
            raise ValueError(f"Word address type mismatch: {name} ({data_type} {addr})")
        area, base = m.group(1), int(m.group(2))
        if base % 2 != 0:
            raise ValueError(f"Word address must be even-aligned (%MW even): {name} ({addr})")
        return {(area, b, bit) for b in range(base, base + 2) for bit in range(8)}

    if m := _RE_DWORD.match(addr):
        if data_type not in ("Real", "DInt", "UDInt", "DWord", "Time"):
            raise ValueError(f"DWord address type mismatch: {name} ({data_type} {addr})")
        area, base = m.group(1), int(m.group(2))
        if base % 4 != 0:
            raise ValueError(f"DWord/Real/Time address must be +4 aligned (%MD % 4 == 0): {name} ({addr})")
        return {(area, b, bit) for b in range(base, base + 4) for bit in range(8)}

    raise ValueError(f"Unsupported or invalid S7 logical address: {name} ({data_type} {addr})")


def validate_no_overlap(
    user_tags: Sequence[TagSpec],
    *,
    system_tags: Sequence[tuple[str, str, str]] = (),
    reserve_mb0_mb1: bool = True,
    require_comments: bool = False,
) -> dict[str, int]:
    """Audit bit-level zero overlap, alignment, MB0/MB1 protection, and unique tag names."""
    reserved: dict[tuple[str, int, int], str] = {}
    seen_names: set[str] = set()

    for name, dt, addr in system_tags:
        seen_names.add(name)
        for bit_key in address_bits(name, dt, addr):
            reserved.setdefault(bit_key, name)

    if reserve_mb0_mb1:
        for byte_idx in (0, 1):
            for bit in range(8):
                reserved.setdefault(("M", byte_idx, bit), f"MB{byte_idx}_system_clock_reserved")

    occupied: dict[tuple[str, int, int], str] = {}
    for tag in user_tags:
        if not tag.name or not tag.name.strip():
            raise ValueError("Empty PLC tag name detected")
        if tag.name in seen_names:
            raise ValueError(f"Duplicate PLC tag name: {tag.name}")
        seen_names.add(tag.name)

        if require_comments and not tag.comment.strip():
            raise ValueError(f"PLC tag missing required comment in comment-enabled mode: {tag.name}")

        for bit_key in address_bits(tag.name, tag.data_type, tag.address):
            if bit_key in reserved:
                raise ValueError(
                    f"Address overlap with reserved/system bit {bit_key}: "
                    f"{tag.name} ({tag.address}) collides with {reserved[bit_key]}"
                )
            if bit_key in occupied:
                raise ValueError(
                    f"Bit-level address overlap at {bit_key}: "
                    f"{tag.name} ({tag.address}) collides with {occupied[bit_key]}"
                )
            occupied[bit_key] = f"{tag.name}({tag.address})"

    return {
        "system_tags": len(system_tags),
        "user_tags": len(user_tags),
        "occupied_bits": len(occupied),
    }


def _set_plc_tag_comment(tag_el: ET.Element, text: str | None) -> None:
    for el in tag_el.findall(
        "./ObjectList/MultilingualText[@CompositionName='Comment']"
        "/ObjectList/MultilingualTextItem/AttributeList/Text"
    ):
        el.text = text if text else None


def _is_mb0_mb1_address(addr: str) -> bool:
    return (
        addr.startswith("%MB0")
        or addr.startswith("%MB1")
        or addr.startswith("%M0.")
        or addr.startswith("%M1.")
    )


def build_plc_tag_table(
    user_tags: Sequence[TagSpec],
    out_path: Path,
    *,
    preserve_comments: bool = False,
    base_xml: Path | None = None,
    table_name: str = "默认变量表",
    reserve_mb0_mb1: bool = True,
    workspace_root: Path | None = None,
) -> dict[str, int | str]:
    """Generate a TIA Portal V16 SW.Tags.PlcTagTable XML with bit-level zero-overlap auditing."""
    tpl_name = "PLC_Tags_Comment_Template.xml" if preserve_comments else "PLC_Tags_Template.xml"
    tpl_path = locate_template(tpl_name, workspace_root)
    src_path = Path(base_xml) if base_xml is not None and Path(base_xml).is_file() else tpl_path

    root = ET.parse(src_path).getroot()
    table = root.find("SW.Tags.PlcTagTable")
    if table is None:
        raise ValueError(f"No SW.Tags.PlcTagTable element in {src_path}")
    name_el = table.find("./AttributeList/Name")
    if name_el is not None:
        name_el.text = table_name

    obj_list = table.find("ObjectList")
    if obj_list is None:
        raise ValueError("SW.Tags.PlcTagTable missing ObjectList")

    tpl_root = ET.parse(tpl_path).getroot()
    sample_tag = tpl_root.find("./SW.Tags.PlcTagTable/ObjectList/SW.Tags.PlcTag")
    if sample_tag is None:
        raise ValueError(f"No SW.Tags.PlcTag sample in {tpl_path}")

    preserved_system: list[tuple[str, str, str]] = []
    for el in list(obj_list):
        if el.tag != "SW.Tags.PlcTag":
            continue
        al = el.find("AttributeList")
        if al is None:
            obj_list.remove(el)
            continue
        t_name = (al.findtext("Name") or "").strip()
        t_dt = (al.findtext("DataTypeName") or "").strip()
        t_addr = (al.findtext("LogicalAddress") or "").strip()
        if reserve_mb0_mb1 and _is_mb0_mb1_address(t_addr):
            if not preserve_comments:
                _set_plc_tag_comment(el, None)
            preserved_system.append((t_name, t_dt, t_addr))
        else:
            obj_list.remove(el)

    audit = validate_no_overlap(
        user_tags,
        system_tags=preserved_system,
        reserve_mb0_mb1=reserve_mb0_mb1,
        require_comments=preserve_comments,
    )

    for tag in user_tags:
        new_tag = copy.deepcopy(sample_tag)
        al = new_tag.find("AttributeList")
        assert al is not None
        al.find("Name").text = tag.name  # type: ignore[union-attr]
        al.find("DataTypeName").text = tag.data_type  # type: ignore[union-attr]
        al.find("LogicalAddress").text = tag.address  # type: ignore[union-attr]
        _set_plc_tag_comment(new_tag, tag.comment if preserve_comments else None)
        obj_list.append(new_tag)

    total_ids = reassign_hex_ids(root)
    assert_unique_ids(root)
    if not preserve_comments:
        for text_el in root.iter("Text"):
            if text_el.text and text_el.text.strip():
                raise ValueError(f"Non-empty comment found in zero-comment PLC tag mode: {text_el.text!r}")

    serialize_xml_crlf(root, out_path, assert_no_ns0=True)
    return {
        "output": str(out_path),
        "preserved_system": len(preserved_system),
        "user_tags": len(user_tags),
        "total_tags": len(preserved_system) + len(user_tags),
        "occupied_bits": audit["occupied_bits"],
        "ids": total_ids,
    }


def _find_hmi_sample(xml_path: Path, expected_type: str) -> ET.Element:
    root = ET.parse(xml_path).getroot()
    for tag in root.findall("./Hmi.Tag.TagTable/ObjectList/Hmi.Tag.Tag"):
        conn = tag.find("./LinkList/Connection/Name")
        ctrl = tag.find("./LinkList/ControllerTag/Name")
        dt = tag.find("./LinkList/DataType/Name")
        if (
            conn is not None
            and conn.text
            and ctrl is not None
            and ctrl.text
            and dt is not None
            and dt.text == expected_type
        ):
            return copy.deepcopy(tag)
    raise ValueError(f"No PLC-linked {expected_type} Hmi.Tag.Tag sample found in {xml_path}")


def _find_internal_uint_sample(xml_path: Path) -> ET.Element:
    root = ET.parse(xml_path).getroot()
    for tag in root.findall("./Hmi.Tag.TagTable/ObjectList/Hmi.Tag.Tag"):
        conn = tag.find("./LinkList/Connection")
        dt = tag.find("./LinkList/DataType/Name")
        if conn is None and dt is not None and dt.text == "UInt":
            return copy.deepcopy(tag)
    raise ValueError(f"No internal UInt Hmi.Tag.Tag sample found in {xml_path}")


def _clear_hmi_tag_texts(tag_el: ET.Element) -> None:
    for comp_name in ("Comment", "DisplayName", "TagValue"):
        for text_el in tag_el.findall(
            f"./ObjectList/MultilingualText[@CompositionName='{comp_name}']"
            "/ObjectList/MultilingualTextItem/AttributeList/Text"
        ):
            text_el.text = None


def build_hmi_tag_table(
    tags: Iterable[TagSpec | HmiTagSpec],
    out_path: Path,
    *,
    base_hmi_xml: Path | None = None,
    connection_name: str | None = None,
    table_name: str = "默认变量表",
    acquisition_cycle: str = "100 ms",
    skip_time_tags: bool = True,
    workspace_root: Path | None = None,
) -> dict[str, int | str]:
    """Generate a Classic WinCC HMI tag table XML (100 ms, Symbolic, zero comments, Tag_ScreenNumber safe)."""
    bool_tpl = locate_template("HMI_Tags_Template.xml", workspace_root)
    real_tpl = locate_template("HMI_Tags_Real_Template.xml", workspace_root)
    src_path = Path(base_hmi_xml) if base_hmi_xml is not None and Path(base_hmi_xml).is_file() else bool_tpl

    root = ET.parse(src_path).getroot()
    table = root.find("Hmi.Tag.TagTable")
    if table is None:
        raise ValueError(f"No Hmi.Tag.TagTable element in {src_path}")
    name_el = table.find("./AttributeList/Name")
    if name_el is not None:
        name_el.text = table_name
    obj_list = table.find("ObjectList")
    if obj_list is None:
        raise ValueError("Hmi.Tag.TagTable missing ObjectList")

    # Resolve real HMI connection name from exported XML unless explicitly provided
    resolved_conn = connection_name
    if not resolved_conn:
        for tag in obj_list.findall("Hmi.Tag.Tag"):
            c_el = tag.find("./LinkList/Connection/Name")
            if c_el is not None and c_el.text and c_el.text.strip():
                resolved_conn = c_el.text.strip()
                break

    real_sample = _find_hmi_sample(real_tpl, "Real")
    bool_sample = _find_hmi_sample(bool_tpl, "Bool")
    internal_uint_sample = _find_internal_uint_sample(bool_tpl)

    if not resolved_conn:
        c_el = real_sample.find("./LinkList/Connection/Name")
        assert c_el is not None and c_el.text
        resolved_conn = c_el.text.strip()

    # Preserve internal tags (tags without LinkList/Connection), repair Tag_ScreenNumber if corrupted
    preserved_internal: list[ET.Element] = []
    preserved_names: set[str] = set()
    for el in list(obj_list):
        if el.tag == "Hmi.Tag.Tag" and el.find("./LinkList/Connection") is None:
            t_name = (el.findtext("./AttributeList/Name") or "").strip()
            t_dt = (el.findtext("./LinkList/DataType/Name") or "").strip()
            if t_name == "Tag_ScreenNumber" and t_dt != "UInt":
                obj_list.remove(el)
                continue
            _clear_hmi_tag_texts(el)
            preserved_names.add(t_name)
            preserved_internal.append(copy.deepcopy(el))
        obj_list.remove(el)

    if "Tag_ScreenNumber" not in preserved_names:
        screen_tag = copy.deepcopy(internal_uint_sample)
        screen_tag.find("./AttributeList/Name").text = "Tag_ScreenNumber"  # type: ignore[union-attr]
        _clear_hmi_tag_texts(screen_tag)
        preserved_internal.insert(0, screen_tag)
        preserved_names.add("Tag_ScreenNumber")

    for internal_el in preserved_internal:
        obj_list.append(internal_el)

    # Normalize incoming tag specs
    mapped_specs: list[HmiTagSpec] = []
    for item in tags:
        if isinstance(item, TagSpec):
            if not item.hmi:
                continue
            if item.data_type == "Time":
                if skip_time_tags:
                    continue
                raise ValueError(f"Classic HMI tag table does not accept PLC Time tag: {item.name}")
            mapped_specs.append(
                HmiTagSpec(
                    hmi_name=item.hmi_name or item.name,
                    plc_name=item.name,
                    data_type=item.data_type,
                )
            )
        else:
            if item.data_type == "Time":
                if skip_time_tags:
                    continue
                raise ValueError(f"Classic HMI tag table does not accept PLC Time tag: {item.hmi_name}")
            mapped_specs.append(item)

    seen_hmi_names = set(preserved_names)
    for spec in mapped_specs:
        if spec.hmi_name in seen_hmi_names:
            raise ValueError(f"Duplicate HMI tag name: {spec.hmi_name}")
        seen_hmi_names.add(spec.hmi_name)

        if spec.data_type not in _HMI_TYPE_ENCODING:
            raise ValueError(f"Unsupported Classic HMI tag DataType '{spec.data_type}' for {spec.hmi_name}")
        coding, byte_len = _HMI_TYPE_ENCODING[spec.data_type]

        sample = real_sample if spec.data_type == "Real" else bool_sample
        new_tag = copy.deepcopy(sample)
        al = new_tag.find("AttributeList")
        ll = new_tag.find("LinkList")
        assert al is not None and ll is not None

        al.find("Name").text = spec.hmi_name  # type: ignore[union-attr]
        al.find("Coding").text = coding  # type: ignore[union-attr]
        al.find("Length").text = byte_len  # type: ignore[union-attr]
        al.find("AddressAccessMode").text = "Symbolic"  # type: ignore[union-attr]

        ll.find("./AcquisitionCycle/Name").text = acquisition_cycle  # type: ignore[union-attr]
        ll.find("./Connection/Name").text = resolved_conn  # type: ignore[union-attr]
        ll.find("./ControllerTag/Name").text = spec.plc_name  # type: ignore[union-attr]
        ll.find("./DataType/Name").text = spec.data_type  # type: ignore[union-attr]
        ll.find("./HmiDataType/Name").text = spec.data_type  # type: ignore[union-attr]

        _clear_hmi_tag_texts(new_tag)
        obj_list.append(new_tag)

    total_ids = reassign_hex_ids(root)
    assert_unique_ids(root)
    for text_el in root.iter("Text"):
        if text_el.text and text_el.text.strip():
            raise ValueError(f"Non-empty MultilingualText found in HMI tag table: {text_el.text!r}")

    serialize_xml_crlf(root, out_path, assert_no_ns0=True)
    return {
        "output": str(out_path),
        "connection": resolved_conn,
        "cycle": acquisition_cycle,
        "preserved_internal": len(preserved_internal),
        "mapped_tags": len(mapped_specs),
        "total_tags": len(preserved_internal) + len(mapped_specs),
        "ids": total_ids,
    }


def build_iec_db_scl(
    ton_dbs: Sequence[str],
    ctu_dbs: Sequence[str],
    out_path: Path,
    *,
    tof_dbs: Sequence[str] = (),
    tp_dbs: Sequence[str] = (),
    ctd_dbs: Sequence[str] = (),
    workspace_root: Path | None = None,
) -> dict[str, int | str]:
    """Generate a pure-ASCII, BOM-free .scl external source for Route A TON/TOF/TP/CTU/CTD DBs."""
    groups: list[tuple[str, Sequence[str], str]] = [
        ("TON", ton_dbs, "DB_TON_Template.scl"),
        ("TOF", tof_dbs, "DB_TOF_Template.scl"),
        ("TP", tp_dbs, "DB_TP_Template.scl"),
        ("CTU", ctu_dbs, "DB_CTU_Template.scl"),
        ("CTD", ctd_dbs, "DB_CTD_Template.scl"),
    ]

    seen: set[str] = set()
    sections: list[str] = []
    ident_re = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

    for kind, names, tpl_file in groups:
        if not names:
            continue
        tpl = locate_template(tpl_file, workspace_root).read_text(encoding="ascii").strip()
        for name in names:
            if not name.isascii() or not ident_re.match(name):
                raise ValueError(f"Route A {kind} DB name must be pure ASCII identifier: {name!r}")
            if name in seen:
                raise ValueError(f"Duplicate IEC DB name: {name!r}")
            seen.add(name)
            sections.append(tpl.replace("{{DB_NAME}}", name))

    if not sections:
        raise ValueError("At least one TON/TOF/TP/CTU/CTD DB name is required to build SCL external source")

    content = ("\n\n".join(sections) + "\n").replace("\r\n", "\n").replace("\n", "\r\n")
    raw = content.encode("ascii")

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(raw)
    return {
        "output": str(out_path),
        "ton_count": len(ton_dbs),
        "tof_count": len(tof_dbs),
        "tp_count": len(tp_dbs),
        "ctu_count": len(ctu_dbs),
        "ctd_count": len(ctd_dbs),
        "bytes": len(raw),
    }
