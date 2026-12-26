"""Shared SimaticML & WinCC XML serialization, namespace, and ID primitives."""

from __future__ import annotations

import copy
import xml.etree.ElementTree as ET
from pathlib import Path

from .config import INTERFACE_NS


def local_tag(tag: str) -> str:
    """Strip Clark namespace prefix '{uri}LocalName' -> 'LocalName'."""
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def strip_ns_clone(elem: ET.Element, target_xmlns: str | None = None) -> ET.Element:
    """Deep-copy an ElementTree element while stripping Clark namespaces to prevent ns0: pollution."""
    clone = ET.Element(local_tag(elem.tag), dict(elem.attrib))
    if target_xmlns:
        clone.attrib["xmlns"] = target_xmlns
    clone.text = elem.text
    clone.tail = elem.tail
    for child in elem:
        clone.append(strip_ns_clone(child, target_xmlns=None))
    return clone


def reassign_hex_ids(root: ET.Element) -> int:
    """Assign globally unique uppercase hexadecimal IDs ('0'..'9','A'..) in document order."""
    counter = 0
    for elem in root.iter():
        if "ID" in elem.attrib:
            elem.attrib["ID"] = f"{counter:X}"
            counter += 1
    return counter


def assert_unique_ids(root: ET.Element) -> int:
    """Verify every ID attribute in the XML document is non-empty and globally unique."""
    seen: set[str] = set()
    for elem in root.iter():
        if "ID" in elem.attrib:
            oid = elem.attrib["ID"]
            if not oid or oid in seen:
                raise ValueError(f"Duplicate or empty XML object ID detected: {oid!r} on <{elem.tag}>")
            seen.add(oid)
    return len(seen)


def make_ml_text(composition_name: str, text: str | None = None, culture: str = "zh-CN") -> ET.Element:
    """Build a TIA V16 MultilingualText node (Title/Comment) with optional zh-CN text."""
    ml = ET.Element("MultilingualText", {"ID": "0", "CompositionName": composition_name})
    ol = ET.SubElement(ml, "ObjectList")
    item = ET.SubElement(ol, "MultilingualTextItem", {"ID": "0", "CompositionName": "Items"})
    al = ET.SubElement(item, "AttributeList")
    ET.SubElement(al, "Culture").text = culture
    text_el = ET.SubElement(al, "Text")
    if text:
        text_el.text = text
    return ml


def load_clean_native_interface(backup_main_path: Path) -> ET.Element:
    """Extract target CPU native OB1 <Sections> from backup_Main.xml with comments stripped."""
    if not Path(backup_main_path).is_file():
        raise FileNotFoundError(f"Backup Main XML not found: {backup_main_path}")
    root = ET.parse(backup_main_path).getroot()
    iface = root.find("./SW.Blocks.OB/AttributeList/Interface")
    if iface is None or len(iface) == 0:
        raise ValueError(f"No <Interface><Sections> found in backup Main XML: {backup_main_path}")
    sections = strip_ns_clone(iface[0], target_xmlns=INTERFACE_NS)
    # Strip Member <Comment> nodes so zero-comment & clean-interface rules hold across CPUs
    for parent in sections.iter():
        for child in list(parent):
            if local_tag(child.tag) == "Comment":
                parent.remove(child)
    return sections


def serialize_xml_crlf(
    root: ET.Element,
    out_path: Path | None = None,
    *,
    indent: bool = True,
    assert_no_ns0: bool = True,
    assert_no_escaped_body: bool = False,
) -> str:
    """Format an ElementTree root as clean UTF-8 XML with CRLF endings and safety assertions."""
    work = copy.deepcopy(root)
    if indent and hasattr(ET, "indent"):
        ET.indent(work, space="  ")

    xml_text = ET.tostring(work, encoding="utf-8", xml_declaration=True).decode("utf-8").replace(
        "<?xml version='1.0' encoding='utf-8'?>",
        '<?xml version="1.0" encoding="utf-8"?>',
        1,
    )
    if assert_no_ns0 and ("ns0:" in xml_text or "xmlns:ns0=" in xml_text):
        raise ValueError("ElementTree namespace pollution ('ns0:') detected in serialized XML")
    if assert_no_escaped_body and ("&lt;body&gt;" in xml_text or "&lt;p&gt;" in xml_text):
        raise ValueError("Escaped rich-text HTML ('&lt;body&gt;' / '&lt;p&gt;') detected in HMI XML")

    xml_crlf = xml_text.replace("\r\n", "\n").replace("\n", "\r\n") + "\r\n"
    if out_path is not None:
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(xml_crlf.encode("utf-8"))
    return xml_crlf
