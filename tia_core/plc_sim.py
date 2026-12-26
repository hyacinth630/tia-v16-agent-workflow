"""Offline TIA Portal V16 SimaticML LAD (FlgNet/v4) Scan-Cycle Virtual PLC & 5-Scenario Test Framework.

Directly parses and executes generated `SW.Blocks.OB` and `SW.Blocks.FB` SimaticML XML files
scan-by-scan (NO duplicated Python logic!) with Siemens S7-1500 / S7-1200 semantics:
- Full whitelisted LAD instruction set: Contact (NO/NC), PContact, NContact, O(Card=2),
  Coil, SCoil, RCoil, RBitfield (exact bit-address span), Eq/Lt/Gt/Le/Ge (Int/Real),
  Add/Sub/Mul/Div/Sqrt/Move, TON v1.0, CTU v1.0 (.QU), and Route B <Call> FB + InstanceDB.
- Deterministic millisecond virtual clock driving MB0/MB1 (`FirstScan`, `AlwaysTRUE`, `Clock_10Hz`..`Clock_0.5Hz`).
- Per-scan safety invariant monitoring (catches forbidden dual-green / fwd+rev / E-stop leaks on EVERY scan).
- Structured 5-scenario verification runner (`ScenarioSuite`) with Markdown report export.
"""

from __future__ import annotations

import math
import re
import time
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Sequence

from .tags import address_bits
from .xml_utils import local_tag

if TYPE_CHECKING:
    from .spec import ProjectSpec

_TIME_PART_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(ms|s|m|h|d)", re.IGNORECASE)
_TIME_UNIT_MS = {
    "ms": 1.0,
    "s": 1000.0,
    "m": 60_000.0,
    "h": 3_600_000.0,
    "d": 86_400_000.0,
}


def parse_s7_time_ms(text: str) -> int:
    """Parse Siemens IEC Time literal (e.g. 'T#1s', 'T#500ms', 'T#1m30s') into integer milliseconds."""
    s = text.strip()
    if s.upper().startswith("T#"):
        s = s[2:]
    elif s.upper().startswith("TIME#"):
        s = s[5:]
    neg = s.startswith("-")
    if neg:
        s = s[1:]
    matches = _TIME_PART_RE.findall(s)
    if not matches:
        raise ValueError(f"Unsupported Siemens Time literal: {text!r}")
    total_ms = sum(float(val) * _TIME_UNIT_MS[unit.lower()] for val, unit in matches)
    res = int(round(total_ms))
    return -res if neg else res


def _default_for_type(dt: str) -> Any:
    dt_l = dt.strip().lower()
    if dt_l == "bool":
        return False
    if dt_l in ("real", "lreal"):
        return 0.0
    return 0


def _cast_for_type(val: Any, dt: str | None) -> Any:
    if dt is None:
        return val
    dt_l = dt.strip().lower()
    if dt_l == "bool":
        return bool(val)
    if dt_l in ("real", "lreal"):
        return float(val)
    if dt_l in ("int", "uint", "dint", "udint", "word", "dword", "byte", "sint", "usint", "time"):
        if isinstance(val, float) and (math.isnan(val) or math.isinf(val)):
            return 0
        return int(val)
    return val


# ==============================================================================
# IEC Timer / Counter Runtime States
# ==============================================================================


@dataclass
class TonState:
    running: bool = False
    start_ms: int = 0
    et_ms: int = 0
    q: bool = False
    pt_ms: int = 0
    in_sig: bool = False

    def execute(self, in_sig: bool, pt_ms: int, now_ms: int) -> tuple[bool, int]:
        self.in_sig = bool(in_sig)
        self.pt_ms = int(pt_ms)
        if not self.in_sig:
            self.running = False
            self.et_ms = 0
            self.q = False
            return False, 0
        if not self.running:
            self.running = True
            self.start_ms = now_ms
            self.et_ms = 0
        else:
            self.et_ms = max(0, now_ms - self.start_ms)
        if self.pt_ms <= 0:
            self.et_ms = 0
            self.q = True
        elif self.et_ms >= self.pt_ms:
            self.et_ms = self.pt_ms
            self.q = True
        else:
            self.q = False
        return self.q, self.et_ms

    def read_member(self, member: str) -> Any:
        m = member.upper()
        if m == "Q":
            return self.q
        if m == "ET":
            return self.et_ms
        if m == "PT":
            return self.pt_ms
        if m == "IN":
            return self.in_sig
        raise KeyError(f"Unknown TON_TIME member: {member!r}")


@dataclass
class TofState:
    """IEC 61131-3 Off-Delay Timer (TOF_TIME v1.0)."""

    running: bool = False
    start_ms: int = 0
    et_ms: int = 0
    q: bool = False
    pt_ms: int = 0
    in_sig: bool = False
    in_prev: bool = False

    def execute(self, in_sig: bool, pt_ms: int, now_ms: int) -> tuple[bool, int]:
        cur = bool(in_sig)
        self.in_sig = cur
        self.pt_ms = int(pt_ms)
        if cur:
            self.running = False
            self.et_ms = 0
            self.q = True
        else:
            if self.in_prev:
                # Falling edge of IN starts off-delay countdown
                if self.pt_ms <= 0:
                    self.running = False
                    self.et_ms = 0
                    self.q = False
                else:
                    self.running = True
                    self.start_ms = now_ms
                    self.et_ms = 0
                    self.q = True
            elif self.running:
                self.et_ms = max(0, now_ms - self.start_ms)
                if self.et_ms >= self.pt_ms:
                    self.et_ms = self.pt_ms
                    self.running = False
                    self.q = False
                else:
                    self.q = True
        self.in_prev = cur
        return self.q, self.et_ms

    def read_member(self, member: str) -> Any:
        m = member.upper()
        if m == "Q":
            return self.q
        if m == "ET":
            return self.et_ms
        if m == "PT":
            return self.pt_ms
        if m == "IN":
            return self.in_sig
        raise KeyError(f"Unknown TOF_TIME member: {member!r}")


@dataclass
class TpState:
    """IEC 61131-3 Pulse Timer (TP_TIME v1.0)."""

    running: bool = False
    start_ms: int = 0
    et_ms: int = 0
    q: bool = False
    pt_ms: int = 0
    in_sig: bool = False
    in_prev: bool = False

    def execute(self, in_sig: bool, pt_ms: int, now_ms: int) -> tuple[bool, int]:
        cur = bool(in_sig)
        self.in_sig = cur
        self.pt_ms = int(pt_ms)
        if not self.running:
            if cur and not self.in_prev and self.pt_ms > 0:
                self.running = True
                self.start_ms = now_ms
                self.et_ms = 0
                self.q = True
            elif not cur:
                self.et_ms = 0
                self.q = False
        else:
            self.et_ms = max(0, now_ms - self.start_ms)
            if self.et_ms >= self.pt_ms:
                self.et_ms = self.pt_ms if cur else 0
                self.running = False
                self.q = False
            else:
                self.q = True
        self.in_prev = cur
        return self.q, self.et_ms

    def read_member(self, member: str) -> Any:
        m = member.upper()
        if m == "Q":
            return self.q
        if m == "ET":
            return self.et_ms
        if m == "PT":
            return self.pt_ms
        if m == "IN":
            return self.in_sig
        raise KeyError(f"Unknown TP_TIME member: {member!r}")


@dataclass
class CtuState:
    cu_prev: bool = False
    cv: int = 0
    qu: bool = False
    pv: int = 0
    r_sig: bool = False

    def execute(self, cu: bool, r_sig: bool, pv: int) -> tuple[bool, int]:
        cu_b = bool(cu)
        r_b = bool(r_sig)
        self.pv = int(pv)
        self.r_sig = r_b
        if r_b:
            self.cv = 0
        elif cu_b and not self.cu_prev:
            self.cv += 1
        self.cu_prev = cu_b
        self.qu = self.cv >= self.pv
        return self.qu, self.cv

    def read_member(self, member: str) -> Any:
        m = member.upper()
        if m == "QU":
            return self.qu
        if m == "Q":
            raise RuntimeError(
                "Cross-network CTU contact read '.Q' instead of '.QU' (rejected by TIA Portal V16 compiler!)"
            )
        if m == "CV":
            return self.cv
        if m == "PV":
            return self.pv
        if m == "R":
            return self.r_sig
        raise KeyError(f"Unknown CTU_INT member: {member!r}")


@dataclass
class CtdState:
    """IEC 61131-3 Count-Down Counter (CTD_INT v1.0)."""

    cd_prev: bool = False
    cv: int = 0
    qd: bool = True
    pv: int = 0
    ld_sig: bool = False

    def execute(self, cd: bool, ld_sig: bool, pv: int) -> tuple[bool, int]:
        cd_b = bool(cd)
        ld_b = bool(ld_sig)
        self.pv = int(pv)
        self.ld_sig = ld_b
        if ld_b:
            self.cv = self.pv
        elif cd_b and not self.cd_prev:
            self.cv -= 1
        self.cd_prev = cd_b
        self.qd = self.cv <= 0
        return self.qd, self.cv

    def read_member(self, member: str) -> Any:
        m = member.upper()
        if m == "QD":
            return self.qd
        if m == "Q":
            raise RuntimeError(
                "Cross-network CTD contact read '.Q' instead of '.QD' (rejected by TIA Portal V16 compiler!)"
            )
        if m == "CV":
            return self.cv
        if m == "PV":
            return self.pv
        if m == "LD":
            return self.ld_sig
        raise KeyError(f"Unknown CTD_INT member: {member!r}")


# ==============================================================================
# Compiled FlgNet IR
# ==============================================================================


@dataclass(frozen=True)
class AccessNode:
    uid: str
    kind: str  # GlobalVariable | LocalVariable | Literal | Time
    payload: Any  # tuple[str,...] for vars, scalar for Literal/Time
    const_type: str = ""


@dataclass(frozen=True)
class PartNode:
    uid: str
    kind: str  # "Part" or "Call"
    name: str  # Part@Name or CallInfo@Name
    negated_pins: frozenset[str] = frozenset()
    template_values: dict[str, str] = field(default_factory=dict)
    instance: tuple[str, str] | None = None  # (scope, name)
    call_params: tuple[tuple[str, str, str], ...] = ()  # (name, section, type)


@dataclass
class CompiledNetwork:
    index: int
    title: str
    accesses: dict[str, AccessNode]
    parts: dict[str, PartNode]
    eval_order: list[str]
    powerrail_pins: list[tuple[str, str]]
    input_bindings: dict[tuple[str, str], str]  # (part_uid, pin) -> access_uid
    output_bindings: dict[tuple[str, str], str]  # (part_uid, pin) -> access_uid
    pin_links: dict[tuple[str, str], list[tuple[str, str]]]  # (src_uid, src_pin) -> [(dst_uid, dst_pin), ...]


@dataclass
class CompiledBlock:
    block_type: str  # "OB" or "FB"
    name: str
    networks: list[CompiledNetwork]
    # Interface metadata (for FB)
    input_types: dict[str, str] = field(default_factory=dict)
    output_types: dict[str, str] = field(default_factory=dict)
    inout_types: dict[str, str] = field(default_factory=dict)
    static_types: dict[str, str] = field(default_factory=dict)
    temp_types: dict[str, str] = field(default_factory=dict)


def _compile_flgnet(flg: ET.Element, index: int, title: str) -> CompiledNetwork:
    parts_el = next((c for c in flg if local_tag(c.tag) == "Parts"), None)
    wires_el = next((c for c in flg if local_tag(c.tag) == "Wires"), None)
    if parts_el is None or wires_el is None:
        return CompiledNetwork(index, title, {}, {}, [], [], {}, {}, {})

    accesses: dict[str, AccessNode] = {}
    parts: dict[str, PartNode] = {}
    decl_order: list[str] = []

    for child in parts_el:
        ctag = local_tag(child.tag)
        uid = child.attrib.get("UId", "")
        if ctag == "Access":
            scope = child.attrib.get("Scope", "")
            if scope in ("GlobalVariable", "LocalVariable"):
                comps = tuple(
                    c.attrib["Name"] for c in child.iter() if local_tag(c.tag) == "Component" and "Name" in c.attrib
                )
                accesses[uid] = AccessNode(uid=uid, kind=scope, payload=comps)
            elif scope == "LiteralConstant":
                ctype = ""
                cval = ""
                for sub in child.iter():
                    st = local_tag(sub.tag)
                    if st == "ConstantType":
                        ctype = (sub.text or "").strip()
                    elif st == "ConstantValue":
                        cval = (sub.text or "").strip()
                if ctype in ("Real", "LReal"):
                    val: Any = float(cval)
                elif ctype == "Bool":
                    val = cval.lower() in ("true", "1")
                else:
                    val = int(cval)
                accesses[uid] = AccessNode(uid=uid, kind="Literal", payload=val, const_type=ctype)
            elif scope == "TypedConstant":
                cval = ""
                for sub in child.iter():
                    if local_tag(sub.tag) == "ConstantValue":
                        cval = (sub.text or "").strip()
                if cval.upper().startswith(("T#", "TIME#")):
                    accesses[uid] = AccessNode(uid=uid, kind="Time", payload=parse_s7_time_ms(cval), const_type="Time")
                elif "#" in cval:
                    # e.g. Int#5, Real#2.0
                    tpart, vpart = cval.split("#", 1)
                    if tpart.lower() in ("real", "lreal"):
                        accesses[uid] = AccessNode(uid=uid, kind="Literal", payload=float(vpart), const_type=tpart)
                    else:
                        accesses[uid] = AccessNode(uid=uid, kind="Literal", payload=int(vpart), const_type=tpart)
                else:
                    accesses[uid] = AccessNode(uid=uid, kind="Literal", payload=cval)

        elif ctag == "Part":
            pname = child.attrib.get("Name", "")
            negs: set[str] = set()
            tvals: dict[str, str] = {}
            inst_pair: tuple[str, str] | None = None
            for sub in child:
                st = local_tag(sub.tag)
                if st == "Negated" and "Name" in sub.attrib:
                    negs.add(sub.attrib["Name"])
                elif st == "TemplateValue" and "Name" in sub.attrib:
                    tvals[sub.attrib["Name"]] = (sub.text or "").strip()
                elif st == "Instance":
                    isc = sub.attrib.get("Scope", "GlobalVariable")
                    comps = [c.attrib["Name"] for c in sub if local_tag(c.tag) == "Component" and "Name" in c.attrib]
                    if comps:
                        inst_pair = (isc, comps[0])
            parts[uid] = PartNode(
                uid=uid,
                kind="Part",
                name=pname,
                negated_pins=frozenset(negs),
                template_values=tvals,
                instance=inst_pair,
            )
            decl_order.append(uid)

        elif ctag == "Call":
            cinfo = next((s for s in child if local_tag(s.tag) == "CallInfo"), None)
            assert cinfo is not None
            fb_name = cinfo.attrib.get("Name", "")
            inst_pair = None
            params: list[tuple[str, str, str]] = []
            for sub in cinfo:
                st = local_tag(sub.tag)
                if st == "Instance":
                    isc = sub.attrib.get("Scope", "GlobalVariable")
                    comps = [c.attrib["Name"] for c in sub if local_tag(c.tag) == "Component" and "Name" in c.attrib]
                    if comps:
                        inst_pair = (isc, comps[0])
                elif st == "Parameter":
                    params.append(
                        (
                            sub.attrib.get("Name", ""),
                            sub.attrib.get("Section", ""),
                            sub.attrib.get("Type", ""),
                        )
                    )
            parts[uid] = PartNode(
                uid=uid,
                kind="Call",
                name=fb_name,
                instance=inst_pair,
                call_params=tuple(params),
            )
            decl_order.append(uid)

    powerrail_pins: list[tuple[str, str]] = []
    input_bindings: dict[tuple[str, str], str] = {}
    output_bindings: dict[tuple[str, str], str] = {}
    pin_links: dict[tuple[str, str], list[tuple[str, str]]] = defaultdict(list)

    for wire in wires_el:
        if local_tag(wire.tag) != "Wire":
            continue
        elems = list(wire)
        if not elems:
            continue
        first_tag = local_tag(elems[0].tag)
        if first_tag == "Powerrail":
            for nc in elems[1:]:
                if local_tag(nc.tag) == "NameCon":
                    powerrail_pins.append((nc.attrib["UId"], nc.attrib["Name"]))
        elif first_tag == "IdentCon":
            acc_uid = elems[0].attrib["UId"]
            for nc in elems[1:]:
                if local_tag(nc.tag) == "NameCon":
                    input_bindings[(nc.attrib["UId"], nc.attrib["Name"])] = acc_uid
        elif first_tag == "NameCon":
            src_uid, src_pin = elems[0].attrib["UId"], elems[0].attrib["Name"]
            for dst in elems[1:]:
                dtag = local_tag(dst.tag)
                if dtag == "IdentCon":
                    output_bindings[(src_uid, src_pin)] = dst.attrib["UId"]
                elif dtag == "NameCon":
                    pin_links[(src_uid, src_pin)].append((dst.attrib["UId"], dst.attrib["Name"]))

    # Topological sort over Parts respecting declaration order for ties
    order_pos = {u: i for i, u in enumerate(decl_order)}
    indeg: dict[str, int] = {u: 0 for u in decl_order}
    adj: dict[str, list[str]] = defaultdict(list)
    for (src_u, _), dsts in pin_links.items():
        if src_u not in parts:
            continue
        for dst_u, _ in dsts:
            if dst_u in parts and dst_u != src_u:
                adj[src_u].append(dst_u)
                indeg[dst_u] += 1

    ready = sorted([u for u, d in indeg.items() if d == 0], key=lambda u: order_pos[u])
    eval_order: list[str] = []
    while ready:
        cur = ready.pop(0)
        eval_order.append(cur)
        for nxt in adj[cur]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                ready.append(nxt)
                ready.sort(key=lambda u: order_pos[u])

    if len(eval_order) < len(decl_order):
        for u in decl_order:
            if u not in eval_order:
                eval_order.append(u)

    return CompiledNetwork(
        index=index,
        title=title,
        accesses=accesses,
        parts=parts,
        eval_order=eval_order,
        powerrail_pins=powerrail_pins,
        input_bindings=input_bindings,
        output_bindings=output_bindings,
        pin_links=dict(pin_links),
    )


def compile_lad_block(xml_path: Path) -> CompiledBlock:
    """Compile a TIA Portal V16 SW.Blocks.OB or SW.Blocks.FB XML file into executable scan IR."""
    root = ET.parse(xml_path).getroot()
    block_el = root.find("SW.Blocks.OB")
    block_type = "OB"
    if block_el is None:
        block_el = root.find("SW.Blocks.FB")
        block_type = "FB"
    if block_el is None:
        raise ValueError(f"No SW.Blocks.OB or SW.Blocks.FB found in {xml_path}")

    al = block_el.find("AttributeList")
    assert al is not None
    block_name = (al.findtext("Name") or block_type).strip()

    input_types: dict[str, str] = {}
    output_types: dict[str, str] = {}
    inout_types: dict[str, str] = {}
    static_types: dict[str, str] = {}
    temp_types: dict[str, str] = {}
    sec_map = {
        "Input": input_types,
        "Output": output_types,
        "InOut": inout_types,
        "Static": static_types,
        "Temp": temp_types,
    }
    iface = al.find("Interface")
    if iface is not None:
        for sec in iface.iter():
            if local_tag(sec.tag) == "Section":
                target = sec_map.get(sec.attrib.get("Name", ""))
                if target is not None:
                    for m in sec:
                        if local_tag(m.tag) == "Member":
                            mname = m.attrib.get("Name", "")
                            mdt = m.attrib.get("Datatype", "")
                            if mname:
                                target[mname] = mdt

    networks: list[CompiledNetwork] = []
    ol = block_el.find("ObjectList")
    if ol is not None:
        for idx, cu in enumerate(ol.findall("SW.Blocks.CompileUnit"), start=1):
            t_el = cu.find(
                "./ObjectList/MultilingualText[@CompositionName='Title']"
                "/ObjectList/MultilingualTextItem/AttributeList/Text"
            )
            title = (t_el.text or "").strip() if t_el is not None else f"Network {idx}"
            ns_el = cu.find("./AttributeList/NetworkSource")
            if ns_el is None or len(ns_el) == 0:
                continue
            flg = next((c for c in ns_el if local_tag(c.tag) == "FlgNet"), None)
            if flg is not None:
                networks.append(_compile_flgnet(flg, idx, title))

    return CompiledBlock(
        block_type=block_type,
        name=block_name,
        networks=networks,
        input_types=input_types,
        output_types=output_types,
        inout_types=inout_types,
        static_types=static_types,
        temp_types=temp_types,
    )


# ==============================================================================
# Virtual S7-1500 / S7-1200 PLC Simulator
# ==============================================================================


class InvariantViolationError(AssertionError):
    """Raised immediately when a safety invariant fails during any virtual PLC scan."""


class PlcSimulator:
    """Deterministic scan-cycle S7-1500/S7-1200 simulator executing real SimaticML XML."""

    def __init__(
        self,
        main_block: CompiledBlock,
        *,
        fb_blocks: dict[str, CompiledBlock] | None = None,
        tag_types: dict[str, str] | None = None,
        bit_to_tag: dict[tuple[str, int, int], str] | None = None,
        tag_to_bit: dict[str, tuple[str, int, int]] | None = None,
        step_ms: int = 25,
    ) -> None:
        self.main_block = main_block
        self.fb_blocks: dict[str, CompiledBlock] = dict(fb_blocks or {})
        self.tag_types: dict[str, str] = dict(tag_types or {})
        self.bit_to_tag: dict[tuple[str, int, int], str] = dict(bit_to_tag or {})
        self.tag_to_bit: dict[str, tuple[str, int, int]] = dict(tag_to_bit or {})
        self.default_step_ms = int(step_ms)

        self.now_ms: int = 0
        self.scan_count: int = 0
        self.globals: dict[str, Any] = {}
        self.global_iec: dict[str, TonState | TofState | TpState | CtuState | CtdState] = {}
        self.instance_dbs: dict[str, dict[str, Any]] = {}
        self._invariants: list[tuple[str, Callable[[PlcSimulator], bool]]] = []

        # Pre-seed declared global tags with S7 zero values
        for name, dt in self.tag_types.items():
            self.globals[name] = _default_for_type(dt)

        # If directly testing an FB block, allocate its local state dict as primary memory
        self._standalone_fb_mem: dict[str, Any] | None = None
        if main_block.block_type == "FB":
            self._standalone_fb_mem = self._create_fb_instance_memory(main_block)

    @classmethod
    def _load_tag_metadata(
        cls,
        plc_tags_xml: Path | None,
        spec: ProjectSpec | None,
    ) -> tuple[dict[str, str], dict[tuple[str, int, int], str], dict[str, tuple[str, int, int]]]:
        tag_types: dict[str, str] = {}
        bit_to_tag: dict[tuple[str, int, int], str] = {}
        tag_to_bit: dict[str, tuple[str, int, int]] = {}

        def _register(name: str, dt: str, addr: str) -> None:
            tag_types[name] = dt
            if dt == "Bool" and addr:
                try:
                    bits = address_bits(name, dt, addr)
                    if len(bits) == 1:
                        bkey = next(iter(bits))
                        bit_to_tag[bkey] = name
                        tag_to_bit[name] = bkey
                except ValueError:
                    pass

        if spec is not None:
            for t in spec.tags:
                _register(t.name, t.data_type, t.address)
        elif plc_tags_xml is not None and Path(plc_tags_xml).is_file():
            root = ET.parse(plc_tags_xml).getroot()
            for el in root.findall("./SW.Tags.PlcTagTable/ObjectList/SW.Tags.PlcTag"):
                al = el.find("AttributeList")
                if al is None:
                    continue
                name = (al.findtext("Name") or "").strip()
                dt = (al.findtext("DataTypeName") or "").strip()
                addr = (al.findtext("LogicalAddress") or "").strip()
                if name:
                    _register(name, dt, addr)

        return tag_types, bit_to_tag, tag_to_bit

    @classmethod
    def from_ob1(
        cls,
        main_xml: Path,
        *,
        plc_tags_xml: Path | None = None,
        spec: ProjectSpec | None = None,
        step_ms: int = 25,
    ) -> PlcSimulator:
        main_block = compile_lad_block(main_xml)
        tag_types, b2t, t2b = cls._load_tag_metadata(plc_tags_xml, spec)
        return cls(main_block, tag_types=tag_types, bit_to_tag=b2t, tag_to_bit=t2b, step_ms=step_ms)

    @classmethod
    def from_route_b(
        cls,
        ob1_xml: Path,
        fb_xmls: Sequence[Path],
        *,
        plc_tags_xml: Path | None = None,
        spec: ProjectSpec | None = None,
        step_ms: int = 25,
    ) -> PlcSimulator:
        main_block = compile_lad_block(ob1_xml)
        fb_blocks: dict[str, CompiledBlock] = {}
        for p in fb_xmls:
            fb = compile_lad_block(p)
            fb_blocks[fb.name] = fb
        tag_types, b2t, t2b = cls._load_tag_metadata(plc_tags_xml, spec)
        return cls(
            main_block,
            fb_blocks=fb_blocks,
            tag_types=tag_types,
            bit_to_tag=b2t,
            tag_to_bit=t2b,
            step_ms=step_ms,
        )

    @classmethod
    def from_fb(cls, fb_xml: Path, *, step_ms: int = 25) -> PlcSimulator:
        fb_block = compile_lad_block(fb_xml)
        if fb_block.block_type != "FB":
            raise ValueError(f"Expected SW.Blocks.FB XML, got {fb_block.block_type}")
        return cls(fb_block, step_ms=step_ms)

    def _create_fb_instance_memory(self, fb: CompiledBlock) -> dict[str, Any]:
        mem: dict[str, Any] = {}
        for sec in (fb.input_types, fb.output_types, fb.inout_types, fb.static_types, fb.temp_types):
            for name, dt in sec.items():
                dt_u = dt.upper()
                if dt_u.startswith("TON"):
                    mem[name] = TonState()
                elif dt_u.startswith("TOF"):
                    mem[name] = TofState()
                elif dt_u.startswith("TP"):
                    mem[name] = TpState()
                elif dt_u.startswith("CTU"):
                    mem[name] = CtuState()
                elif dt_u.startswith("CTD"):
                    mem[name] = CtdState()
                else:
                    mem[name] = _default_for_type(dt)
        return mem

    # --- Public Ergonomic Control API ---

    def _primary_mem(self) -> dict[str, Any]:
        return self._standalone_fb_mem if self._standalone_fb_mem is not None else self.globals

    def set(self, name: str, value: Any) -> None:
        mem = self._primary_mem()
        if "." in name:
            root_n, sub_n = name.split(".", 1)
            if root_n in self.instance_dbs:
                self.instance_dbs[root_n][sub_n] = value
                return
        mem[name] = value

    def get(self, name: str, default: Any = None) -> Any:
        if "." in name:
            root_n, sub_n = name.split(".", 1)
            if root_n in self.global_iec:
                return self.global_iec[root_n].read_member(sub_n)
            if root_n in self.instance_dbs:
                val = self.instance_dbs[root_n].get(sub_n, default)
                return val
            if self._standalone_fb_mem is not None and root_n in self._standalone_fb_mem:
                obj = self._standalone_fb_mem[root_n]
                if isinstance(obj, (TonState, TofState, TpState, CtuState, CtdState)):
                    return obj.read_member(sub_n)
        mem = self._primary_mem()
        if name in mem:
            return mem[name]
        if name in self.globals:
            return self.globals[name]
        return default

    def snapshot(self, names: Sequence[str]) -> dict[str, Any]:
        return {n: self.get(n) for n in names}

    def add_invariant(self, name: str, predicate: Callable[[PlcSimulator], bool]) -> None:
        """Register a safety invariant asserted automatically at the end of EVERY scan."""
        self._invariants.append((name, predicate))

    def _update_system_and_clocks(self) -> None:
        t = self.now_ms
        self.globals["FirstScan"] = self.scan_count == 1
        self.globals["DiagStatusUpdate"] = False
        self.globals["AlwaysTRUE"] = True
        self.globals["AlwaysFALSE"] = False
        self.globals["Clock_10Hz"] = (t // 50) % 2 == 1
        self.globals["Clock_5Hz"] = (t // 100) % 2 == 1
        self.globals["Clock_2.5Hz"] = (t // 200) % 2 == 1
        self.globals["Clock_2Hz"] = (t // 250) % 2 == 1
        self.globals["Clock_1.25Hz"] = (t // 400) % 2 == 1
        self.globals["Clock_1Hz"] = (t // 500) % 2 == 1
        self.globals["Clock_0.625Hz"] = (t // 800) % 2 == 1
        self.globals["Clock_0.5Hz"] = (t // 1000) % 2 == 1

    def scan(self, dt_ms: int | None = None) -> None:
        """Advance virtual clock by dt_ms (0 on very first scan unless explicitly passed) and execute 1 scan."""
        if self.scan_count > 0:
            self.now_ms += self.default_step_ms if dt_ms is None else int(dt_ms)
        elif dt_ms is not None:
            self.now_ms += int(dt_ms)

        self.scan_count += 1
        self._update_system_and_clocks()

        if self.main_block.block_type == "FB":
            assert self._standalone_fb_mem is not None
            # Reset Temp variables at start of FB execution
            for tname, tdt in self.main_block.temp_types.items():
                self._standalone_fb_mem[tname] = _default_for_type(tdt)
            # Mirror clock/firstscan if standalone FB inputs follow common conventions? Caller sets FB inputs directly!
            self._execute_block(self.main_block, local_mem=self._standalone_fb_mem)
        else:
            self._execute_block(self.main_block, local_mem=None)

        for inv_name, pred in self._invariants:
            if not pred(self):
                raise InvariantViolationError(
                    f"Safety invariant '{inv_name}' VIOLATED at t={self.now_ms}ms (scan #{self.scan_count})!"
                )

    def pulse(self, button_name: str, *, hold_ms: int = 100, settle_scans: int = 2) -> None:
        """Simulate pressing an HMI momentary button (NO) for hold_ms and releasing it."""
        self.set(button_name, True)
        self.run_for(hold_ms)
        self.set(button_name, False)
        for _ in range(settle_scans):
            self.scan()

    def run_for(
        self,
        ms: int,
        *,
        step_ms: int | None = None,
        on_scan: Callable[[PlcSimulator], None] | None = None,
    ) -> None:
        """Advance virtual PLC by ms milliseconds, executing full scan cycles and invariants."""
        step = self.default_step_ms if step_ms is None else int(step_ms)
        if step <= 0:
            raise ValueError(f"step_ms must be positive: {step}")
        target = self.now_ms + int(ms)
        if self.scan_count == 0:
            self.scan(0)
            if on_scan is not None:
                on_scan(self)
        while self.now_ms < target:
            delta = min(step, target - self.now_ms)
            self.scan(delta)
            if on_scan is not None:
                on_scan(self)

    def run_until(
        self,
        predicate: Callable[[PlcSimulator], bool],
        *,
        timeout_ms: int = 60_000,
        step_ms: int | None = None,
        desc: str = "",
    ) -> int:
        """Scan until predicate(sim) becomes True; returns elapsed ms or raises TimeoutError."""
        step = self.default_step_ms if step_ms is None else int(step_ms)
        start = self.now_ms
        if self.scan_count == 0:
            self.scan(0)
        if predicate(self):
            return 0
        while (self.now_ms - start) < timeout_ms:
            self.scan(step)
            if predicate(self):
                return self.now_ms - start
        raise TimeoutError(
            f"Condition {desc or '<predicate>'} did not become True within {timeout_ms}ms "
            f"(now={self.now_ms}ms, scans={self.scan_count})"
        )

    # --- Execution Engine ---

    def _read_access(self, acc: AccessNode, local_mem: dict[str, Any] | None) -> Any:
        if acc.kind in ("Literal", "Time"):
            return acc.payload
        comps: tuple[str, ...] = acc.payload
        if acc.kind == "LocalVariable":
            assert local_mem is not None
            if len(comps) == 1:
                return local_mem.get(comps[0], False)
            obj = local_mem.get(comps[0])
            if isinstance(obj, (TonState, TofState, TpState, CtuState, CtdState)):
                return obj.read_member(comps[1])
            raise KeyError(f"Unsupported LocalVariable structured access: {comps}")

        # GlobalVariable
        if len(comps) == 1:
            return self.globals.get(comps[0], False)
        root_n, sub_n = comps[0], comps[1]
        if root_n in self.global_iec:
            return self.global_iec[root_n].read_member(sub_n)
        if root_n in self.instance_dbs:
            return self.instance_dbs[root_n].get(sub_n, False)
        # Lazy default if accessed before box runs on scan 1
        if sub_n.upper() in ("Q", "QU", "QD"):
            return False
        if sub_n.upper() in ("ET", "CV"):
            return 0
        return self.globals.get(".".join(comps), False)

    def _write_access(
        self,
        acc: AccessNode,
        value: Any,
        local_mem: dict[str, Any] | None,
        local_types: dict[str, str] | None = None,
    ) -> None:
        comps: tuple[str, ...] = acc.payload
        if acc.kind == "LocalVariable":
            assert local_mem is not None
            dt = local_types.get(comps[0]) if local_types else None
            local_mem[comps[0]] = _cast_for_type(value, dt)
        elif acc.kind == "GlobalVariable":
            if len(comps) == 1:
                dt = self.tag_types.get(comps[0])
                self.globals[comps[0]] = _cast_for_type(value, dt)
            elif comps[0] in self.instance_dbs:
                self.instance_dbs[comps[0]][comps[1]] = value
            else:
                self.globals[".".join(comps)] = value

    def _get_or_create_iec(
        self,
        scope: str,
        inst_name: str,
        kind: str,
        local_mem: dict[str, Any] | None,
    ) -> TonState | TofState | TpState | CtuState | CtdState:
        cls_map = {
            "TON": TonState,
            "TOF": TofState,
            "TP": TpState,
            "CTU": CtuState,
            "CTD": CtdState,
        }
        factory = cls_map[kind]
        if scope == "LocalVariable":
            assert local_mem is not None
            obj = local_mem.get(inst_name)
            if obj is None:
                obj = factory()
                local_mem[inst_name] = obj
            return obj
        obj = self.global_iec.get(inst_name)
        if obj is None:
            obj = factory()
            self.global_iec[inst_name] = obj
        return obj

    def _execute_rbitfield(self, acc: AccessNode, count: int, local_mem: dict[str, Any] | None) -> None:
        if acc.kind != "GlobalVariable" or len(acc.payload) != 1:
            self._write_access(acc, False, local_mem)
            return
        start_name = acc.payload[0]
        bkey = self.tag_to_bit.get(start_name)
        if bkey is None:
            self.globals[start_name] = False
            return
        area, byte_idx, bit_idx = bkey
        for offset in range(count):
            total_bit = bit_idx + offset
            cur_key = (area, byte_idx + (total_bit // 8), total_bit % 8)
            tname = self.bit_to_tag.get(cur_key)
            if tname is not None:
                self.globals[tname] = False

    def _execute_block(self, block: CompiledBlock, local_mem: dict[str, Any] | None) -> None:
        local_types: dict[str, str] | None = None
        if block.block_type == "FB":
            local_types = {
                **block.input_types,
                **block.output_types,
                **block.inout_types,
                **block.static_types,
                **block.temp_types,
            }

        for net in block.networks:
            pin_val: dict[tuple[str, str], bool] = {}
            for p_uid, pin in net.powerrail_pins:
                pin_val[(p_uid, pin)] = True

            def _propagate(src_uid: str, src_pin: str, sig: bool) -> None:
                for dst_u, dst_p in net.pin_links.get((src_uid, src_pin), ()):
                    pin_val[(dst_u, dst_p)] = bool(sig)

            def _bind_in(p_uid: str, pin: str) -> Any:
                acc_uid = net.input_bindings.get((p_uid, pin))
                if acc_uid is None:
                    return False
                return self._read_access(net.accesses[acc_uid], local_mem)

            def _bind_out(p_uid: str, pin: str, val: Any) -> None:
                acc_uid = net.output_bindings.get((p_uid, pin))
                if acc_uid is not None:
                    self._write_access(net.accesses[acc_uid], val, local_mem, local_types)

            for uid in net.eval_order:
                node = net.parts[uid]
                if node.kind == "Call":
                    en = pin_val.get((uid, "en"), True)
                    if en:
                        self._execute_fb_call(node, net, local_mem, local_types)
                    _propagate(uid, "eno", en)
                    continue

                pname = node.name

                if pname == "Contact":
                    p_in = pin_val.get((uid, "in"), False)
                    op = bool(_bind_in(uid, "operand"))
                    if "operand" in node.negated_pins:
                        op = not op
                    _propagate(uid, "out", p_in and op)

                elif pname == "PContact":
                    pre = pin_val.get((uid, "pre"), False)
                    op_val = bool(_bind_in(uid, "operand"))
                    bit_acc = net.accesses[net.input_bindings[(uid, "bit")]]
                    prev_bit = bool(self._read_access(bit_acc, local_mem))
                    self._write_access(bit_acc, op_val, local_mem, local_types)
                    _propagate(uid, "out", pre and op_val and (not prev_bit))

                elif pname == "NContact":
                    pre = pin_val.get((uid, "pre"), False)
                    op_val = bool(_bind_in(uid, "operand"))
                    bit_acc = net.accesses[net.input_bindings[(uid, "bit")]]
                    prev_bit = bool(self._read_access(bit_acc, local_mem))
                    self._write_access(bit_acc, op_val, local_mem, local_types)
                    _propagate(uid, "out", pre and (not op_val) and prev_bit)

                elif pname == "O":
                    card = int(node.template_values.get("Card", "2"))
                    res = any(pin_val.get((uid, f"in{i}"), False) for i in range(1, card + 1))
                    _propagate(uid, "out", res)

                elif pname == "Coil":
                    p_in = pin_val.get((uid, "in"), False)
                    op_acc = net.accesses[net.input_bindings[(uid, "operand")]]
                    out_sig = (not p_in) if "operand" in node.negated_pins else p_in
                    self._write_access(op_acc, out_sig, local_mem, local_types)
                    _propagate(uid, "out", p_in)

                elif pname == "SCoil":
                    p_in = pin_val.get((uid, "in"), False)
                    if p_in:
                        op_acc = net.accesses[net.input_bindings[(uid, "operand")]]
                        self._write_access(op_acc, True, local_mem, local_types)
                    _propagate(uid, "out", p_in)

                elif pname == "RCoil":
                    p_in = pin_val.get((uid, "in"), False)
                    if p_in:
                        op_acc = net.accesses[net.input_bindings[(uid, "operand")]]
                        self._write_access(op_acc, False, local_mem, local_types)
                    _propagate(uid, "out", p_in)

                elif pname == "RBitfield":
                    en = pin_val.get((uid, "en"), False)
                    if en:
                        op_acc = net.accesses[net.input_bindings[(uid, "operand")]]
                        cnt = int(_bind_in(uid, "n"))
                        self._execute_rbitfield(op_acc, cnt, local_mem)
                    _propagate(uid, "eno", en)

                elif pname in ("Eq", "Ne", "Lt", "Gt", "Le", "Ge"):
                    pre = pin_val.get((uid, "pre"), True)
                    v1 = _bind_in(uid, "in1")
                    v2 = _bind_in(uid, "in2")
                    src_t = node.template_values.get("SrcType", "Int")
                    if src_t in ("Real", "LReal"):
                        v1, v2 = float(v1), float(v2)
                    else:
                        v1, v2 = int(v1), int(v2)
                    if pname == "Eq":
                        ok = v1 == v2
                    elif pname == "Ne":
                        ok = v1 != v2
                    elif pname == "Lt":
                        ok = v1 < v2
                    elif pname == "Gt":
                        ok = v1 > v2
                    elif pname == "Le":
                        ok = v1 <= v2
                    else:
                        ok = v1 >= v2
                    _propagate(uid, "out", pre and ok)

                elif pname == "Move":
                    en = pin_val.get((uid, "en"), False)
                    if en:
                        val = _bind_in(uid, "in")
                        _bind_out(uid, "out1", val)
                    _propagate(uid, "eno", en)

                elif pname in ("Add", "Sub", "Mul", "Div"):
                    en = pin_val.get((uid, "en"), False)
                    eno = en
                    if en:
                        v1 = _bind_in(uid, "in1")
                        v2 = _bind_in(uid, "in2")
                        is_real = isinstance(v1, float) or isinstance(v2, float)
                        if pname == "Add":
                            res_val = (float(v1) + float(v2)) if is_real else (int(v1) + int(v2))
                        elif pname == "Sub":
                            res_val = (float(v1) - float(v2)) if is_real else (int(v1) - int(v2))
                        elif pname == "Mul":
                            res_val = (float(v1) * float(v2)) if is_real else (int(v1) * int(v2))
                        else:
                            if (float(v2) == 0.0) if is_real else (int(v2) == 0):
                                eno = False
                                res_val = float("nan") if is_real else None
                            else:
                                res_val = (float(v1) / float(v2)) if is_real else int(int(v1) / int(v2))
                        if res_val is not None:
                            _bind_out(uid, "out", res_val)
                    _propagate(uid, "eno", eno)

                elif pname == "Sqrt":
                    en = pin_val.get((uid, "en"), False)
                    eno = en
                    if en:
                        v = float(_bind_in(uid, "in"))
                        if v < 0.0:
                            eno = False
                            _bind_out(uid, "out", float("nan"))
                        else:
                            _bind_out(uid, "out", math.sqrt(v))
                    _propagate(uid, "eno", eno)

                elif pname == "Normalize":
                    en = pin_val.get((uid, "en"), False)
                    eno = en
                    if en:
                        v_min = float(_bind_in(uid, "min"))
                        v_val = float(_bind_in(uid, "value"))
                        v_max = float(_bind_in(uid, "max"))
                        span = v_max - v_min
                        if span == 0.0:
                            eno = False
                        else:
                            _bind_out(uid, "out", (v_val - v_min) / span)
                    _propagate(uid, "eno", eno)

                elif pname == "Scale_X":
                    en = pin_val.get((uid, "en"), False)
                    eno = en
                    if en:
                        v_min = float(_bind_in(uid, "min"))
                        v_val = float(_bind_in(uid, "value"))
                        v_max = float(_bind_in(uid, "max"))
                        dest_t = node.template_values.get("DestType", "Real")
                        scaled = v_val * (v_max - v_min) + v_min
                        _bind_out(uid, "out", _cast_for_type(round(scaled) if dest_t in ("Int", "DInt", "UInt") else scaled, dest_t))
                    _propagate(uid, "eno", eno)

                elif pname == "Convert":
                    en = pin_val.get((uid, "en"), False)
                    if en:
                        raw_v = _bind_in(uid, "in")
                        dest_t = node.template_values.get("DestType", "Real")
                        if dest_t in ("Int", "DInt", "UInt", "SInt", "USInt"):
                            conv = int(round(float(raw_v)))
                        elif dest_t in ("Real", "LReal"):
                            conv = float(raw_v)
                        elif dest_t == "Bool":
                            conv = bool(raw_v)
                        else:
                            conv = raw_v
                        _bind_out(uid, "out", conv)
                    _propagate(uid, "eno", en)

                elif pname in ("TON", "TOF", "TP"):
                    assert node.instance is not None
                    inst_scope, inst_name = node.instance
                    tmr = self._get_or_create_iec(inst_scope, inst_name, pname, local_mem)
                    assert isinstance(tmr, (TonState, TofState, TpState))
                    in_sig = pin_val.get((uid, "IN"), False)
                    pt_ms = int(_bind_in(uid, "PT"))
                    q_val, et_val = tmr.execute(in_sig, pt_ms, self.now_ms)
                    _bind_out(uid, "ET", et_val)
                    _propagate(uid, "Q", q_val)

                elif pname == "CTU":
                    assert node.instance is not None
                    inst_scope, inst_name = node.instance
                    ctu = self._get_or_create_iec(inst_scope, inst_name, "CTU", local_mem)
                    assert isinstance(ctu, CtuState)
                    cu_sig = pin_val.get((uid, "CU"), False)
                    r_sig = pin_val[(uid, "R")] if (uid, "R") in pin_val else bool(_bind_in(uid, "R"))
                    pv_val = int(_bind_in(uid, "PV"))
                    qu_val, cv_val = ctu.execute(cu_sig, r_sig, pv_val)
                    _bind_out(uid, "CV", cv_val)
                    _propagate(uid, "Q", qu_val)

                elif pname == "CTD":
                    assert node.instance is not None
                    inst_scope, inst_name = node.instance
                    ctd = self._get_or_create_iec(inst_scope, inst_name, "CTD", local_mem)
                    assert isinstance(ctd, CtdState)
                    cd_sig = pin_val.get((uid, "CD"), False)
                    ld_sig = pin_val[(uid, "LD")] if (uid, "LD") in pin_val else bool(_bind_in(uid, "LD"))
                    pv_val = int(_bind_in(uid, "PV"))
                    qd_val, cv_val = ctd.execute(cd_sig, ld_sig, pv_val)
                    _bind_out(uid, "CV", cv_val)
                    _propagate(uid, "Q", qd_val)

                else:
                    raise NotImplementedError(
                        f"LAD Part '{pname}' in Network {net.index} is not implemented in PlcSimulator"
                    )

    def _execute_fb_call(
        self,
        call_node: PartNode,
        net: CompiledNetwork,
        caller_local: dict[str, Any] | None,
        caller_types: dict[str, str] | None,
    ) -> None:
        fb_name = call_node.name
        if fb_name not in self.fb_blocks:
            raise KeyError(f"FB '{fb_name}' referenced by <Call> was not loaded into PlcSimulator")
        fb = self.fb_blocks[fb_name]
        assert call_node.instance is not None
        _isc, db_name = call_node.instance
        if db_name not in self.instance_dbs:
            self.instance_dbs[db_name] = self._create_fb_instance_memory(fb)
        idb = self.instance_dbs[db_name]

        # Reset FB Temp variables every call (S7-1500/1200 Optimized FB behavior)
        for tname, tdt in fb.temp_types.items():
            idb[tname] = _default_for_type(tdt)

        # Copy Input & InOut parameters in
        for param_name, section, param_dt in call_node.call_params:
            if section in ("Input", "InOut"):
                acc_uid = net.input_bindings.get((call_node.uid, param_name))
                if acc_uid is not None:
                    val = self._read_access(net.accesses[acc_uid], caller_local)
                    idb[param_name] = _cast_for_type(val, param_dt)

        # Execute FB body
        self._execute_block(fb, local_mem=idb)

        # Copy InOut & Output parameters back out
        for param_name, section, _param_dt in call_node.call_params:
            if section == "InOut":
                acc_uid = net.input_bindings.get((call_node.uid, param_name))
                if acc_uid is not None:
                    self._write_access(net.accesses[acc_uid], idb.get(param_name), caller_local, caller_types)
            elif section == "Output":
                acc_uid = net.output_bindings.get((call_node.uid, param_name))
                if acc_uid is not None:
                    self._write_access(net.accesses[acc_uid], idb.get(param_name), caller_local, caller_types)


# ==============================================================================
# Structured 5-Scenario Test Runner & Report Exporter
# ==============================================================================


@dataclass
class ScenarioResult:
    id: str
    category: str
    title: str
    passed: bool
    duration_ms: float
    sim_time_ms: int
    scans: int
    detail: str = ""


class ScenarioSuite:
    """Structured PLCSIM-equivalent offline acceptance runner covering all 5 mandatory scenarios."""

    def __init__(self, title: str, sim_factory: Callable[[], PlcSimulator]) -> None:
        self.title = title
        self.sim_factory = sim_factory
        self._cases: list[tuple[str, str, str, Callable[[PlcSimulator], str | None]]] = []

    def scenario(
        self,
        case_id: str,
        category: str,
        title: str,
        fn: Callable[[PlcSimulator], str | None],
    ) -> ScenarioSuite:
        self._cases.append((case_id, category, title, fn))
        return self

    def run(self) -> list[ScenarioResult]:
        results: list[ScenarioResult] = []
        for case_id, category, title, fn in self._cases:
            sim = self.sim_factory()
            t0 = time.perf_counter()
            try:
                note = fn(sim) or "All assertions & per-scan safety invariants passed."
                elapsed = (time.perf_counter() - t0) * 1000.0
                results.append(
                    ScenarioResult(
                        id=case_id,
                        category=category,
                        title=title,
                        passed=True,
                        duration_ms=round(elapsed, 2),
                        sim_time_ms=sim.now_ms,
                        scans=sim.scan_count,
                        detail=note,
                    )
                )
            except Exception as exc:
                elapsed = (time.perf_counter() - t0) * 1000.0
                results.append(
                    ScenarioResult(
                        id=case_id,
                        category=category,
                        title=title,
                        passed=False,
                        duration_ms=round(elapsed, 2),
                        sim_time_ms=sim.now_ms,
                        scans=sim.scan_count,
                        detail=f"{type(exc).__name__}: {exc}",
                    )
                )
        return results

    @staticmethod
    def to_markdown(title: str, results: Sequence[ScenarioResult]) -> str:
        passed_n = sum(1 for r in results if r.passed)
        lines = [
            f"### 离线 PLC 扫描周期逻辑仿真报告：{title}",
            "",
            f"- **执行结论**：`{passed_n}/{len(results)}` 场景通过（直接解释执行 SimaticML `FlgNet/v4` XML）",
            "",
            "| 用例编号 | 类别 | 测试场景 | 结论 | 仿真时长 | 扫描周期 | 实测详情 |",
            "| :---: | :---: | :--- | :---: | :---: | :---: | :--- |",
        ]
        for r in results:
            badge = "PASS" if r.passed else "FAIL"
            lines.append(
                f"| `{r.id}` | `{r.category}` | {r.title} | **{badge}** | "
                f"{r.sim_time_ms / 1000:.2f}s | {r.scans} | {r.detail} |"
            )
        return "\n".join(lines) + "\n"
