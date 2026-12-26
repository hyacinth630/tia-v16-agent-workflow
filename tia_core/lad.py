"""Unified TIA Portal V16 SimaticML FlgNet/v4 LAD builder, Route A/B block generators, and XSD auditor."""

from __future__ import annotations

import copy
import os
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

from .config import FLGNET_NS, INTERFACE_NS, locate_template, locate_tia_v16_schemas, locate_tia_v16_schemas_optional
from .xml_utils import (
    assert_unique_ids,
    load_clean_native_interface,
    local_tag,
    make_ml_text,
    reassign_hex_ids,
    serialize_xml_crlf,
)

# Operand tuple format: (kind, payload)
#   ("GlobalVariable", ("TagName", ...))
#   ("LocalVariable", ("stat_Foo", ...))
#   ("LiteralConstant", ("Int"|"UInt"|"Real"|"Bool", "value"))
#   ("TypedConstant", ("T#5s",))
Operand = tuple[str, tuple[str, ...]]

_WHITELIST_INT_CMPS = {"Eq", "Ne", "Lt", "Gt", "Le", "Ge"}
_WHITELIST_REAL_CMPS = {"Ne", "Gt", "Lt", "Le", "Ge"}
_WHITELIST_MATH = {"Add", "Sub", "Mul", "Div"}


def var_op(*components: str) -> Operand:
    """Create a GlobalVariable operand (supports dotted string or separate components)."""
    parts = _split_components(components)
    return ("GlobalVariable", parts)


def local_op(*components: str) -> Operand:
    """Create a LocalVariable operand for FB blocks (rejects leading '#')."""
    parts = _split_components(components)
    for p in parts:
        if p.startswith("#"):
            raise ValueError(f"LocalVariable component must NOT include leading '#': {p!r}")
    return ("LocalVariable", parts)


def int_const(value: int) -> Operand:
    return ("LiteralConstant", ("Int", str(int(value))))


def uint_const(value: int) -> Operand:
    if int(value) < 0:
        raise ValueError(f"UInt constant cannot be negative: {value}")
    return ("LiteralConstant", ("UInt", str(int(value))))


def real_const(value: float | str) -> Operand:
    s = str(float(value)) if isinstance(value, (int, float)) else str(value).strip()
    if "." not in s:
        raise ValueError(f"Real literal constant MUST contain a decimal point (e.g. '0.0'): {value!r}")
    return ("LiteralConstant", ("Real", s))


def time_const(value: str) -> Operand:
    s = value.strip()
    if not s.upper().startswith("T#"):
        raise ValueError(f"Time typed constant must start with 'T#': {value!r}")
    return ("TypedConstant", (s,))


def _split_components(components: Sequence[str]) -> tuple[str, ...]:
    out: list[str] = []
    for item in components:
        for seg in item.split("."):
            seg = seg.strip()
            if seg:
                out.append(seg)
    if not out:
        raise ValueError("Empty variable component path")
    return tuple(out)


@dataclass(frozen=True)
class NetworkSpec:
    """A single compiled LAD network with optional zh-CN title and comment."""

    title: str | None
    comment: str | None
    flgnet: ET.Element


class FlgNetBuilder:
    """Deterministic TIA Portal V16 FlgNet/v4 builder with auto Parts-order wire alignment."""

    def __init__(
        self,
        *,
        default_scope: str = "GlobalVariable",
        valid_symbols: set[str] | None = None,
        valid_iec_dbs: set[str] | None = None,
        ctu_dbs: set[str] | None = None,
        ctd_dbs: set[str] | None = None,
    ) -> None:
        if default_scope not in ("GlobalVariable", "LocalVariable"):
            raise ValueError(f"Unsupported default_scope: {default_scope}")
        self.default_scope = default_scope
        self.valid_symbols = valid_symbols
        self.valid_iec_dbs = valid_iec_dbs
        self.ctu_dbs = ctu_dbs or set()
        self.ctd_dbs = ctd_dbs or set()

        self._uid = 21
        self.accesses: list[ET.Element] = []
        self.parts: list[ET.Element] = []
        self._powerrail_targets: list[tuple[str, str]] = []
        self._raw_wires: list[list[tuple[str, dict[str, str]]]] = []

    def next_uid(self) -> str:
        val = str(self._uid)
        self._uid += 1
        return val

    def _validate_symbol_access(self, scope: str, parts: tuple[str, ...]) -> None:
        if scope == "LocalVariable":
            for p in parts:
                if p.startswith("#"):
                    raise ValueError(f"LocalVariable component must NOT include '#': {parts}")
        if len(parts) >= 2 and parts[0] in self.ctu_dbs and parts[1] == "Q":
            raise ValueError(
                f"Cross-network CTU contact '{'.'.join(parts)}' is invalid in TIA V16; use '.QU' instead!"
            )
        if len(parts) >= 2 and parts[0] in self.ctd_dbs and parts[1] == "Q":
            raise ValueError(
                f"Cross-network CTD contact '{'.'.join(parts)}' is invalid in TIA V16; use '.QD' instead!"
            )
        if len(parts) == 1:
            if self.valid_symbols is not None and parts[0] not in self.valid_symbols:
                raise ValueError(f"Undeclared {scope} symbol: {parts[0]!r}")
        else:
            root_sym = parts[0]
            if self.valid_iec_dbs is not None and self.valid_symbols is not None:
                if root_sym not in self.valid_iec_dbs and root_sym not in self.valid_symbols:
                    raise ValueError(f"Undeclared structured/IEC DB symbol: {'.'.join(parts)!r}")
            elif self.valid_iec_dbs is not None and root_sym not in self.valid_iec_dbs:
                if self.valid_symbols is None or root_sym not in self.valid_symbols:
                    raise ValueError(f"Undeclared IEC DB symbol: {'.'.join(parts)!r}")

    def add_var(self, *components: str, scope: str | None = None) -> str:
        eff_scope = scope or self.default_scope
        parts = _split_components(components)
        self._validate_symbol_access(eff_scope, parts)
        uid = self.next_uid()
        acc = ET.Element("Access", {"Scope": eff_scope, "UId": uid})
        sym = ET.SubElement(acc, "Symbol")
        for comp in parts:
            ET.SubElement(sym, "Component", {"Name": comp})
        self.accesses.append(acc)
        return uid

    def add_global_var(self, *components: str) -> str:
        return self.add_var(*components, scope="GlobalVariable")

    def add_local_var(self, *components: str) -> str:
        return self.add_var(*components, scope="LocalVariable")

    def add_typed_constant(self, value: str) -> str:
        uid = self.next_uid()
        acc = ET.Element("Access", {"Scope": "TypedConstant", "UId": uid})
        const = ET.SubElement(acc, "Constant")
        ET.SubElement(const, "ConstantValue").text = value
        self.accesses.append(acc)
        return uid

    def add_literal_constant(self, const_type: str, value: str) -> str:
        if const_type == "Real" and "." not in value:
            raise ValueError(f"Real literal constant MUST contain decimal point: {value!r}")
        uid = self.next_uid()
        acc = ET.Element("Access", {"Scope": "LiteralConstant", "UId": uid})
        const = ET.SubElement(acc, "Constant")
        ET.SubElement(const, "ConstantType").text = const_type
        ET.SubElement(const, "ConstantValue").text = value
        self.accesses.append(acc)
        return uid

    def add_operand(self, op: Operand | str) -> str:
        if isinstance(op, str):
            return self.add_var(op)
        kind, payload = op
        if kind in ("GlobalVariable", "LocalVariable"):
            return self.add_var(*payload, scope=kind)
        if kind == "LiteralConstant":
            return self.add_literal_constant(payload[0], payload[1])
        if kind == "TypedConstant":
            return self.add_typed_constant(payload[0])
        raise ValueError(f"Unsupported operand kind: {kind!r}")

    # --- Basic Contacts, Coils, Logic ---

    def add_contact(self, *components: str, negated: bool = False, scope: str | None = None) -> str:
        var_uid = self.add_var(*components, scope=scope)
        part_uid = self.next_uid()
        part = ET.Element("Part", {"Name": "Contact", "UId": part_uid})
        if negated:
            ET.SubElement(part, "Negated", {"Name": "operand"})
        self.parts.append(part)
        self.wire_ident_to_pin(var_uid, part_uid, "operand")
        return part_uid

    def add_pcontact(self, operand_var: str, bit_var: str, *, scope: str | None = None) -> str:
        return self._add_edge_contact("PContact", operand_var, bit_var, scope=scope)

    def add_ncontact(self, operand_var: str, bit_var: str, *, scope: str | None = None) -> str:
        return self._add_edge_contact("NContact", operand_var, bit_var, scope=scope)

    def _add_edge_contact(self, part_name: str, operand_var: str, bit_var: str, *, scope: str | None) -> str:
        op_uid = self.add_var(operand_var, scope=scope)
        bit_uid = self.add_var(bit_var, scope=scope)
        part_uid = self.next_uid()
        self.parts.append(ET.Element("Part", {"Name": part_name, "UId": part_uid}))
        self.wire_ident_to_pin(bit_uid, part_uid, "bit")
        self.wire_ident_to_pin(op_uid, part_uid, "operand")
        return part_uid

    def add_coil(self, *components: str, kind: str = "Coil", scope: str | None = None) -> str:
        if kind not in ("Coil", "SCoil", "RCoil"):
            raise ValueError(f"Unsupported coil kind: {kind!r}")
        var_uid = self.add_var(*components, scope=scope)
        part_uid = self.next_uid()
        self.parts.append(ET.Element("Part", {"Name": kind, "UId": part_uid}))
        self.wire_ident_to_pin(var_uid, part_uid, "operand")
        return part_uid

    def add_rbitfield(self, start_var: str, count: int, *, scope: str | None = None) -> str:
        if count <= 0:
            raise ValueError(f"RBitfield count must be positive: {count}")
        op_uid = self.add_var(start_var, scope=scope)
        n_uid = self.add_literal_constant("UInt", str(count))
        part_uid = self.next_uid()
        self.parts.append(ET.Element("Part", {"Name": "RBitfield", "UId": part_uid}))
        self.wire_ident_to_pin(n_uid, part_uid, "n")
        self.wire_ident_to_pin(op_uid, part_uid, "operand")
        return part_uid

    def add_or2(self) -> str:
        part_uid = self.next_uid()
        part = ET.Element("Part", {"Name": "O", "UId": part_uid})
        ET.SubElement(part, "TemplateValue", {"Name": "Card", "Type": "Cardinality"}).text = "2"
        self.parts.append(part)
        return part_uid

    def or_chain(self, sources: Sequence[tuple[str, str]]) -> tuple[str, str]:
        """Cascade 2 or more branches into whitelisted 2-input O(Card=2) parts."""
        if len(sources) < 2:
            raise ValueError("or_chain requires at least 2 input branches")
        cur = sources[0]
        for nxt in sources[1:]:
            o_uid = self.add_or2()
            self.wire_pins(cur[0], cur[1], (o_uid, "in1"))
            self.wire_pins(nxt[0], nxt[1], (o_uid, "in2"))
            cur = (o_uid, "out")
        return cur

    # --- Comparators, Move, Math ---

    def add_cmp(self, op_name: str, in1: Operand | str, in2: Operand | str, *, src_type: str = "Int") -> str:
        if src_type == "Int" and op_name not in _WHITELIST_INT_CMPS:
            raise ValueError(f"Int comparator '{op_name}' not in whitelist {_WHITELIST_INT_CMPS}")
        if src_type == "Real" and op_name not in _WHITELIST_REAL_CMPS:
            raise ValueError(f"Real comparator '{op_name}' not in whitelist {_WHITELIST_REAL_CMPS}")
        if src_type not in ("Int", "Real"):
            raise ValueError(f"Comparator SrcType '{src_type}' not in whitelist ('Int', 'Real')")

        u1 = self.add_operand(in1)
        u2 = self.add_operand(in2)
        part_uid = self.next_uid()
        part = ET.Element("Part", {"Name": op_name, "UId": part_uid})
        ET.SubElement(part, "TemplateValue", {"Name": "SrcType", "Type": "Type"}).text = src_type
        self.parts.append(part)
        self.wire_ident_to_pin(u1, part_uid, "in1")
        self.wire_ident_to_pin(u2, part_uid, "in2")
        return part_uid

    def add_move(self, in_op: Operand | str, out_var: str, *, out_scope: str | None = None) -> str:
        u_in = self.add_operand(in_op)
        u_out = self.add_var(out_var, scope=out_scope)
        part_uid = self.next_uid()
        part = ET.Element("Part", {"Name": "Move", "UId": part_uid, "DisabledENO": "true"})
        ET.SubElement(part, "TemplateValue", {"Name": "Card", "Type": "Cardinality"}).text = "1"
        self.parts.append(part)
        self.wire_ident_to_pin(u_in, part_uid, "in")
        self.wire_pin_to_ident(part_uid, "out1", u_out)
        return part_uid

    def add_math(
        self,
        op_name: str,
        in1: Operand | str,
        in2: Operand | str,
        out_var: str,
        *,
        out_scope: str | None = None,
    ) -> str:
        if op_name not in _WHITELIST_MATH:
            raise ValueError(f"Math instruction '{op_name}' not in whitelist {_WHITELIST_MATH}")
        u1 = self.add_operand(in1)
        u2 = self.add_operand(in2)
        u_out = self.add_var(out_var, scope=out_scope)
        part_uid = self.next_uid()
        part = ET.Element("Part", {"Name": op_name, "UId": part_uid, "DisabledENO": "true"})
        if op_name in ("Add", "Mul"):
            ET.SubElement(part, "TemplateValue", {"Name": "Card", "Type": "Cardinality"}).text = "2"
        ET.SubElement(part, "AutomaticTyped", {"Name": "SrcType"})
        self.parts.append(part)
        self.wire_ident_to_pin(u1, part_uid, "in1")
        self.wire_ident_to_pin(u2, part_uid, "in2")
        self.wire_pin_to_ident(part_uid, "out", u_out)
        return part_uid

    def add_sqrt(self, in_op: Operand | str, out_var: str, *, out_scope: str | None = None) -> str:
        u_in = self.add_operand(in_op)
        u_out = self.add_var(out_var, scope=out_scope)
        part_uid = self.next_uid()
        part = ET.Element("Part", {"Name": "Sqrt", "UId": part_uid, "DisabledENO": "true"})
        ET.SubElement(part, "TemplateValue", {"Name": "SrcType", "Type": "Type"}).text = "Real"
        self.parts.append(part)
        self.wire_ident_to_pin(u_in, part_uid, "in")
        self.wire_pin_to_ident(part_uid, "out", u_out)
        return part_uid

    def add_normalize(
        self,
        min_op: Operand | str,
        val_op: Operand | str,
        max_op: Operand | str,
        out_var: str,
        *,
        src_type: str = "Int",
        dest_type: str = "Real",
        out_scope: str | None = None,
    ) -> str:
        """Emit TIA V16 NORM_X (<Part Name='Normalize'> with min/value/max/out pins)."""
        u_min = self.add_operand(min_op)
        u_val = self.add_operand(val_op)
        u_max = self.add_operand(max_op)
        u_out = self.add_var(out_var, scope=out_scope)
        part_uid = self.next_uid()
        part = ET.Element("Part", {"Name": "Normalize", "UId": part_uid, "DisabledENO": "true"})
        ET.SubElement(part, "TemplateValue", {"Name": "SrcType", "Type": "Type"}).text = src_type
        ET.SubElement(part, "TemplateValue", {"Name": "DestType", "Type": "Type"}).text = dest_type
        self.parts.append(part)
        self.wire_ident_to_pin(u_min, part_uid, "min")
        self.wire_ident_to_pin(u_val, part_uid, "value")
        self.wire_ident_to_pin(u_max, part_uid, "max")
        self.wire_pin_to_ident(part_uid, "out", u_out)
        return part_uid

    def add_scale_x(
        self,
        min_op: Operand | str,
        val_op: Operand | str,
        max_op: Operand | str,
        out_var: str,
        *,
        src_type: str = "Real",
        dest_type: str = "Real",
        out_scope: str | None = None,
    ) -> str:
        """Emit TIA V16 SCALE_X (<Part Name='Scale_X'> with min/value/max/out pins)."""
        u_min = self.add_operand(min_op)
        u_val = self.add_operand(val_op)
        u_max = self.add_operand(max_op)
        u_out = self.add_var(out_var, scope=out_scope)
        part_uid = self.next_uid()
        part = ET.Element("Part", {"Name": "Scale_X", "UId": part_uid, "DisabledENO": "true"})
        ET.SubElement(part, "TemplateValue", {"Name": "SrcType", "Type": "Type"}).text = src_type
        ET.SubElement(part, "TemplateValue", {"Name": "DestType", "Type": "Type"}).text = dest_type
        self.parts.append(part)
        self.wire_ident_to_pin(u_min, part_uid, "min")
        self.wire_ident_to_pin(u_val, part_uid, "value")
        self.wire_ident_to_pin(u_max, part_uid, "max")
        self.wire_pin_to_ident(part_uid, "out", u_out)
        return part_uid

    def add_convert(
        self,
        in_op: Operand | str,
        out_var: str,
        *,
        src_type: str = "Int",
        dest_type: str = "Real",
        out_scope: str | None = None,
    ) -> str:
        """Emit TIA V16 CONVERT (<Part Name='Convert'> with SrcType/DestType and in/out pins)."""
        u_in = self.add_operand(in_op)
        u_out = self.add_var(out_var, scope=out_scope)
        part_uid = self.next_uid()
        part = ET.Element("Part", {"Name": "Convert", "UId": part_uid, "DisabledENO": "true"})
        ET.SubElement(part, "TemplateValue", {"Name": "SrcType", "Type": "Type"}).text = src_type
        ET.SubElement(part, "TemplateValue", {"Name": "DestType", "Type": "Type"}).text = dest_type
        self.parts.append(part)
        self.wire_ident_to_pin(u_in, part_uid, "in")
        self.wire_pin_to_ident(part_uid, "out", u_out)
        return part_uid

    # --- IEC Timers & Counters ---

    def _add_iec_timer(
        self,
        part_name: str,
        instance_name: str,
        pt: Operand | str,
        *,
        et_var: str | None = None,
        scope: str | None = None,
    ) -> str:
        eff_scope = scope or self.default_scope
        if eff_scope == "LocalVariable" and instance_name.startswith("#"):
            raise ValueError(f"Multi-instance {part_name} name must NOT start with '#': {instance_name!r}")
        if self.valid_iec_dbs is not None and instance_name not in self.valid_iec_dbs:
            raise ValueError(f"Undeclared {part_name} instance: {instance_name!r}")

        pt_uid = self.add_typed_constant(pt) if isinstance(pt, str) and pt.upper().startswith("T#") else self.add_operand(pt)
        part_uid = self.next_uid()
        inst_uid = self.next_uid()
        part = ET.Element("Part", {"Name": part_name, "Version": "1.0", "UId": part_uid})
        inst = ET.SubElement(part, "Instance", {"Scope": eff_scope, "UId": inst_uid})
        ET.SubElement(inst, "Component", {"Name": instance_name})
        ET.SubElement(part, "TemplateValue", {"Name": "time_type", "Type": "Type"}).text = "Time"
        self.parts.append(part)
        self.wire_ident_to_pin(pt_uid, part_uid, "PT")
        if et_var is not None:
            et_uid = self.add_var(et_var, scope=eff_scope)
            self.wire_pin_to_ident(part_uid, "ET", et_uid)
        else:
            self.wire_pin_to_open(part_uid, "ET")
        return part_uid

    def add_ton(
        self,
        instance_name: str,
        pt: Operand | str,
        *,
        et_var: str | None = None,
        scope: str | None = None,
    ) -> str:
        return self._add_iec_timer("TON", instance_name, pt, et_var=et_var, scope=scope)

    def add_tof(
        self,
        instance_name: str,
        pt: Operand | str,
        *,
        et_var: str | None = None,
        scope: str | None = None,
    ) -> str:
        return self._add_iec_timer("TOF", instance_name, pt, et_var=et_var, scope=scope)

    def add_tp(
        self,
        instance_name: str,
        pt: Operand | str,
        *,
        et_var: str | None = None,
        scope: str | None = None,
    ) -> str:
        return self._add_iec_timer("TP", instance_name, pt, et_var=et_var, scope=scope)

    def add_ctu(
        self,
        instance_name: str,
        pv: Operand | int | str,
        *,
        cv_var: str | None = None,
        scope: str | None = None,
    ) -> str:
        eff_scope = scope or self.default_scope
        if eff_scope == "LocalVariable" and instance_name.startswith("#"):
            raise ValueError(f"Multi-instance CTU name must NOT start with '#': {instance_name!r}")
        if self.valid_iec_dbs is not None and instance_name not in self.valid_iec_dbs:
            raise ValueError(f"Undeclared CTU instance: {instance_name!r}")

        pv_uid = self.add_literal_constant("Int", str(pv)) if isinstance(pv, int) else self.add_operand(pv)
        part_uid = self.next_uid()
        inst_uid = self.next_uid()
        part = ET.Element("Part", {"Name": "CTU", "Version": "1.0", "UId": part_uid})
        inst = ET.SubElement(part, "Instance", {"Scope": eff_scope, "UId": inst_uid})
        ET.SubElement(inst, "Component", {"Name": instance_name})
        ET.SubElement(part, "TemplateValue", {"Name": "value_type", "Type": "Type"}).text = "Int"
        self.parts.append(part)
        self.wire_ident_to_pin(pv_uid, part_uid, "PV")
        if cv_var is not None:
            cv_uid = self.add_var(cv_var, scope=eff_scope)
            self.wire_pin_to_ident(part_uid, "CV", cv_uid)
        else:
            self.wire_pin_to_open(part_uid, "CV")
        return part_uid

    def add_ctd(
        self,
        instance_name: str,
        pv: Operand | int | str,
        *,
        ld_var: Operand | str | None = None,
        cv_var: str | None = None,
        scope: str | None = None,
    ) -> str:
        """Emit TIA V16 CTD v1.0 (CD power input, LD load input, PV preset, Q/QD output, CV)."""
        eff_scope = scope or self.default_scope
        if eff_scope == "LocalVariable" and instance_name.startswith("#"):
            raise ValueError(f"Multi-instance CTD name must NOT start with '#': {instance_name!r}")
        if self.valid_iec_dbs is not None and instance_name not in self.valid_iec_dbs:
            raise ValueError(f"Undeclared CTD instance: {instance_name!r}")

        pv_uid = self.add_literal_constant("Int", str(pv)) if isinstance(pv, int) else self.add_operand(pv)
        part_uid = self.next_uid()
        inst_uid = self.next_uid()
        part = ET.Element("Part", {"Name": "CTD", "Version": "1.0", "UId": part_uid})
        inst = ET.SubElement(part, "Instance", {"Scope": eff_scope, "UId": inst_uid})
        ET.SubElement(inst, "Component", {"Name": instance_name})
        ET.SubElement(part, "TemplateValue", {"Name": "value_type", "Type": "Type"}).text = "Int"
        self.parts.append(part)
        if ld_var is not None:
            ld_uid = self.add_operand(ld_var) if isinstance(ld_var, tuple) else self.add_var(ld_var, scope=eff_scope)
            self.wire_ident_to_pin(ld_uid, part_uid, "LD")
        self.wire_ident_to_pin(pv_uid, part_uid, "PV")
        if cv_var is not None:
            cv_uid = self.add_var(cv_var, scope=eff_scope)
            self.wire_pin_to_ident(part_uid, "CV", cv_uid)
        else:
            self.wire_pin_to_open(part_uid, "CV")
        return part_uid

    # --- FB Call (for Route B OB1) ---

    def add_fb_call(
        self,
        fb_name: str,
        db_name: str,
        *,
        inputs: Sequence[tuple[str, str, Operand | str | None]] = (),
        inouts: Sequence[tuple[str, str, Operand | str | None]] = (),
        outputs: Sequence[tuple[str, str, str | None]] = (),
    ) -> str:
        """Build a <Call> box to invoke an FB with its InstanceDB from OB1."""
        in_uids: list[tuple[str, str | None]] = []
        for pname, _dt, binding in inputs:
            in_uids.append((pname, None if binding is None else self.add_operand(binding)))

        io_uids: list[tuple[str, str | None]] = []
        for pname, _dt, binding in inouts:
            io_uids.append((pname, None if binding is None else self.add_operand(binding)))

        out_uids: list[tuple[str, str | None]] = []
        for pname, _dt, binding in outputs:
            out_uids.append((pname, None if binding is None else self.add_global_var(binding)))

        call_uid = self.next_uid()
        inst_uid = self.next_uid()
        call_el = ET.Element("Call", {"UId": call_uid})
        cinfo = ET.SubElement(call_el, "CallInfo", {"Name": fb_name, "BlockType": "FB"})
        inst_el = ET.SubElement(cinfo, "Instance", {"Scope": "GlobalVariable", "UId": inst_uid})
        ET.SubElement(inst_el, "Component", {"Name": db_name})

        for pname, dt, _ in inputs:
            ET.SubElement(cinfo, "Parameter", {"Name": pname, "Section": "Input", "Type": dt})
        for pname, dt, _ in outputs:
            ET.SubElement(cinfo, "Parameter", {"Name": pname, "Section": "Output", "Type": dt})
        for pname, dt, _ in inouts:
            ET.SubElement(cinfo, "Parameter", {"Name": pname, "Section": "InOut", "Type": dt})

        self.parts.append(call_el)

        for pname, acc_u in in_uids + io_uids:
            if acc_u is None:
                self.wire_open_to_pin(call_uid, pname)
            else:
                self.wire_ident_to_pin(acc_u, call_uid, pname)

        for pname, acc_u in out_uids:
            if acc_u is None:
                self.wire_pin_to_open(call_uid, pname)
            else:
                self.wire_pin_to_ident(call_uid, pname, acc_u)

        return call_uid

    # --- Wires ---

    def wire_powerrail(self, *targets: tuple[str, str]) -> None:
        self._powerrail_targets.extend(targets)

    def wire_ident_to_pin(self, ident_uid: str, part_uid: str, pin: str) -> None:
        self._raw_wires.append([("IdentCon", {"UId": ident_uid}), ("NameCon", {"UId": part_uid, "Name": pin})])

    def wire_pin_to_ident(self, part_uid: str, pin: str, ident_uid: str) -> None:
        self._raw_wires.append([("NameCon", {"UId": part_uid, "Name": pin}), ("IdentCon", {"UId": ident_uid})])

    def wire_pin_to_open(self, part_uid: str, pin: str) -> None:
        open_uid = self.next_uid()
        self._raw_wires.append([("NameCon", {"UId": part_uid, "Name": pin}), ("OpenCon", {"UId": open_uid})])

    def wire_open_to_pin(self, part_uid: str, pin: str) -> None:
        open_uid = self.next_uid()
        self._raw_wires.append([("OpenCon", {"UId": open_uid}), ("NameCon", {"UId": part_uid, "Name": pin})])

    def wire_pins(self, src_uid: str, src_pin: str, *dsts: tuple[str, str]) -> None:
        nodes: list[tuple[str, dict[str, str]]] = [("NameCon", {"UId": src_uid, "Name": src_pin})]
        for dst_uid, dst_pin in dsts:
            nodes.append(("NameCon", {"UId": dst_uid, "Name": dst_pin}))
        self._raw_wires.append(nodes)

    def to_element(self) -> ET.Element:
        """Finalize into a V16 <FlgNet> element with strict Parts-order Powerrail & fan-out alignment."""
        flg = ET.Element("FlgNet", {"xmlns": FLGNET_NS})
        parts_el = ET.SubElement(flg, "Parts")
        for acc in self.accesses:
            parts_el.append(acc)
        part_order: dict[str, int] = {}
        for idx, p in enumerate(self.parts):
            parts_el.append(p)
            part_order[p.attrib["UId"]] = idx

        wires_el = ET.SubElement(flg, "Wires")

        # Emit single consolidated Powerrail wire sorted by Parts order
        if self._powerrail_targets:
            sorted_pr = sorted(self._powerrail_targets, key=lambda t: part_order.get(t[0], 999999))
            w_pr = ET.SubElement(wires_el, "Wire", {"UId": self.next_uid()})
            ET.SubElement(w_pr, "Powerrail")
            for p_uid, pin in sorted_pr:
                ET.SubElement(w_pr, "NameCon", {"UId": p_uid, "Name": pin})

        # Emit remaining wires; sort fan-out NameCon destinations by Parts order
        for nodes in self._raw_wires:
            final_nodes = list(nodes)
            if len(final_nodes) > 2 and all(t == "NameCon" for t, _ in final_nodes):
                head = final_nodes[0]
                tails = sorted(final_nodes[1:], key=lambda item: part_order.get(item[1]["UId"], 999999))
                final_nodes = [head, *tails]
            w = ET.SubElement(wires_el, "Wire", {"UId": self.next_uid()})
            for tag, attrs in final_nodes:
                ET.SubElement(w, tag, attrs)

        return flg


# ==============================================================================
# Static Electrical & Local TIA Portal V16 XSD Auditor
# ==============================================================================


def audit_lad_document(
    doc_root: ET.Element,
    *,
    schema_dir: Path | None = None,
    ctu_dbs: set[str] | None = None,
    ctd_dbs: set[str] | None = None,
    check_zero_comments: bool = False,
    require_xsd: bool | None = None,
) -> dict[str, int]:
    """Run whole-block electrical safety, SimaticML wire-order, and local TIA V16 XSD checks.

    When TIA Portal V16 Schemas are installed locally (and TIA_SKIP_XSD != '1'), validates every
    <Sections> and <FlgNet> fragment against Siemens official V16 XSDs. On headless CI runners
    without TIA Portal installed, all structural and electrical safety checks still run in full.
    """
    from lxml import etree as LET

    id_count = assert_unique_ids(doc_root)
    skip_env = os.environ.get("TIA_SKIP_XSD", "").strip() == "1"
    resolved_schema: Path | None = None
    if not skip_env:
        if require_xsd:
            resolved_schema = locate_tia_v16_schemas(schema_dir)
        else:
            resolved_schema = locate_tia_v16_schemas_optional(schema_dir)

    iface_xsd = (
        LET.XMLSchema(LET.parse(str(resolved_schema / "SW.InterfaceSections_v4.xsd")))
        if resolved_schema is not None
        else None
    )
    flg_xsd = (
        LET.XMLSchema(LET.parse(str(resolved_schema / "SW.PlcBlocks.LADFBD_v4.xsd")))
        if resolved_schema is not None
        else None
    )

    def _strip_lxml_ns(el: LET._Element) -> LET._Element:
        clone = copy.deepcopy(el)
        for node in clone.iter():
            if isinstance(node.tag, str) and node.tag.startswith("{"):
                node.tag = LET.QName(node).localname
        LET.cleanup_namespaces(clone)
        return clone

    xml_bytes = ET.tostring(doc_root, encoding="utf-8")
    lxml_root = LET.fromstring(xml_bytes)

    if check_zero_comments:
        for text_el in lxml_root.xpath("//*[local-name()='Text']"):
            if text_el.text and text_el.text.strip():
                raise ValueError(f"Zero-comment violation: non-empty <Text>: {text_el.text!r}")

    sections = lxml_root.xpath(".//*[local-name()='Sections']")
    if len(sections) != 1:
        raise ValueError(f"Expected exactly 1 <Sections> block, found {len(sections)}")
    if iface_xsd is not None and not iface_xsd.validate(_strip_lxml_ns(sections[0])):
        raise ValueError(f"TIA V16 Interface XSD validation failed:\n{iface_xsd.error_log}")

    flgnets = lxml_root.xpath(".//*[local-name()='FlgNet']")
    coil_targets: list[str] = []
    sr_targets: set[str] = set()
    edge_bits: list[str] = []
    ctu_set = ctu_dbs or set()
    ctd_set = ctd_dbs or set()

    for nw_idx, fn in enumerate(flgnets, start=1):
        if flg_xsd is not None and not flg_xsd.validate(_strip_lxml_ns(fn)):
            raise ValueError(f"Network {nw_idx} TIA V16 FlgNet XSD failed:\n{flg_xsd.error_log}")

        seen_uids: set[int] = set()
        acc_map: dict[int, str] = {}
        part_map: dict[int, str] = {}
        part_order: dict[int, int] = {}

        parts_node = fn.xpath("./*[local-name()='Parts']")
        wires_node = fn.xpath("./*[local-name()='Wires']")
        if not parts_node or not wires_node:
            raise ValueError(f"Network {nw_idx} missing <Parts> or <Wires>")

        pos = 0
        for child in parts_node[0]:
            cname = LET.QName(child).localname
            if cname in ("Part", "Call"):
                part_order[int(child.get("UId"))] = pos
                pos += 1

        for el in fn.xpath(".//*[@UId]"):
            tname = LET.QName(el).localname
            u = int(el.get("UId"))
            if tname in ("IdentCon", "NameCon"):
                continue
            if u < 21 or u in seen_uids:
                raise ValueError(f"Network {nw_idx}: invalid or duplicate UId={u}")
            seen_uids.add(u)
            if tname == "Access":
                comps = [c.get("Name") for c in el.xpath(".//*[local-name()='Component']") if c.get("Name")]
                if comps:
                    sym = ".".join(comps)
                    acc_map[u] = sym
                    if len(comps) >= 2 and comps[0] in ctu_set and comps[1] == "Q":
                        raise ValueError(f"Network {nw_idx}: invalid CTU contact '{sym}' (must use '.QU')")
                    if len(comps) >= 2 and comps[0] in ctd_set and comps[1] == "Q":
                        raise ValueError(f"Network {nw_idx}: invalid CTD contact '{sym}' (must use '.QD')")
                ctype = el.xpath(".//*[local-name()='ConstantType']/text()")
                cval = el.xpath(".//*[local-name()='ConstantValue']/text()")
                if ctype and ctype[0] == "Real" and cval and "." not in cval[0]:
                    raise ValueError(f"Network {nw_idx}: Real literal missing decimal point: {cval[0]!r}")
            elif tname == "Part":
                part_map[u] = el.get("Name") or ""
            elif tname == "Call":
                part_map[u] = "Call"

        seen_out_sources: set[tuple[int, str]] = set()
        for w in wires_node[0].xpath("./*[local-name()='Wire']"):
            has_pr = bool(w.xpath("./*[local-name()='Powerrail']"))
            ncs = w.xpath("./*[local-name()='NameCon']")
            ics = w.xpath("./*[local-name()='IdentCon']")
            if has_pr:
                orders = [part_order[int(nc.get("UId"))] for nc in ncs]
                if orders != sorted(orders):
                    raise ValueError(f"Network {nw_idx}: Powerrail targets out of Parts order: {orders}")
            elif len(ncs) >= 2:
                src_key = (int(ncs[0].get("UId")), ncs[0].get("Name") or "")
                if src_key in seen_out_sources:
                    raise ValueError(f"Network {nw_idx}: duplicate wire from same output pin {src_key}")
                seen_out_sources.add(src_key)
                if len(ncs) > 2:
                    orders = [part_order[int(nc.get("UId"))] for nc in ncs[1:]]
                    if orders != sorted(orders):
                        raise ValueError(f"Network {nw_idx}: fan-out targets out of Parts order: {orders}")
            if ics and ncs:
                pname = part_map.get(int(ncs[0].get("UId")), "")
                vname = acc_map.get(int(ics[0].get("UId")), "")
                pin = ncs[0].get("Name") or ""
                if pin == "operand":
                    if pname == "Coil":
                        coil_targets.append(vname)
                    elif pname in ("SCoil", "RCoil", "RBitfield"):
                        sr_targets.add(vname)
                elif pname in ("PContact", "NContact") and pin == "bit":
                    edge_bits.append(vname)

    dup_coils = {v for v in coil_targets if coil_targets.count(v) > 1}
    if dup_coils:
        raise ValueError(f"Double Coil (=) violation: {sorted(dup_coils)}")
    mixed = set(coil_targets) & sr_targets
    if mixed:
        raise ValueError(f"Mixed Coil (=) and S/R violation: {sorted(mixed)}")
    dup_edges = {b for b in edge_bits if edge_bits.count(b) > 1}
    if dup_edges:
        raise ValueError(f"Reused PContact/NContact edge bit violation: {sorted(dup_edges)}")

    return {
        "ids": id_count,
        "networks": len(flgnets),
        "unique_coils": len(coil_targets),
        "sr_vars": len(sr_targets),
        "unique_edges": len(edge_bits),
        "xsd_validated": int(iface_xsd is not None and flg_xsd is not None),
    }


# ==============================================================================
# High-Level Block Builders (OB1, FB, InstanceDB, OB1 Call-FB)
# ==============================================================================


def _make_compile_unit(spec: NetworkSpec, *, keep_comments: bool) -> ET.Element:
    cu = ET.Element("SW.Blocks.CompileUnit", {"ID": "0", "CompositionName": "CompileUnits"})
    cu_al = ET.SubElement(cu, "AttributeList")
    ET.SubElement(cu_al, "NetworkSource").append(spec.flgnet)
    ET.SubElement(cu_al, "ProgrammingLanguage").text = "LAD"
    cu_ol = ET.SubElement(cu, "ObjectList")
    cu_ol.append(make_ml_text("Comment", spec.comment if keep_comments else None))
    cu_ol.append(make_ml_text("Title", spec.title if keep_comments else None))
    return cu


def build_ob1_xml(
    networks: Sequence[NetworkSpec],
    backup_main_path: Path,
    out_path: Path,
    *,
    template_name: str = "OB1_Traffic_Int_Template.xml",
    preserve_network_comments: bool = True,
    ctu_dbs: set[str] | None = None,
    ctd_dbs: set[str] | None = None,
    schema_dir: Path | None = None,
    workspace_root: Path | None = None,
) -> dict[str, int | str]:
    """Assemble, XSD-audit, and write a Main [OB1] SimaticML XML synced to target CPU native Interface."""
    tpl_path = locate_template(template_name, workspace_root)
    root = ET.parse(tpl_path).getroot()
    ob = root.find("SW.Blocks.OB")
    if ob is None:
        raise ValueError(f"No SW.Blocks.OB found in template {tpl_path}")
    al = ob.find("AttributeList")
    assert al is not None
    iface = al.find("Interface")
    assert iface is not None
    iface.clear()
    iface.append(load_clean_native_interface(backup_main_path))

    ol = ob.find("ObjectList")
    assert ol is not None
    ol.clear()
    ol.append(make_ml_text("Comment", None))
    for net in networks:
        ol.append(_make_compile_unit(net, keep_comments=preserve_network_comments))
    # Main block default English title always cleared
    ol.append(make_ml_text("Title", None))

    reassign_hex_ids(root)
    stats = audit_lad_document(
        root,
        schema_dir=schema_dir,
        ctu_dbs=ctu_dbs,
        ctd_dbs=ctd_dbs,
        check_zero_comments=not preserve_network_comments,
    )
    serialize_xml_crlf(root, out_path, assert_no_ns0=True)
    return {"output": str(out_path), **stats}


def build_interface_sections(
    *,
    inputs: Sequence[tuple[str, str]] = (),
    outputs: Sequence[tuple[str, str]] = (),
    inouts: Sequence[tuple[str, str]] = (),
    statics: Sequence[tuple[str, str] | tuple[str, str, str]] = (),
    temps: Sequence[tuple[str, str]] = (),
    include_temp_and_constant: bool = True,
) -> ET.Element:
    """Build a TIA V16 <Sections xmlns=".../Interface/v4"> element for FB or InstanceDB."""
    sections = ET.Element("Sections", {"xmlns": INTERFACE_NS})

    def _add_sec(sec_name: str, items: Sequence[tuple[str, ...]]) -> None:
        sec = ET.SubElement(sections, "Section", {"Name": sec_name})
        for item in items:
            attrs = {"Name": item[0], "Datatype": item[1]}
            if len(item) >= 3 and item[2]:
                attrs["Version"] = item[2]
            ET.SubElement(sec, "Member", attrs)

    _add_sec("Input", inputs)
    _add_sec("Output", outputs)
    _add_sec("InOut", inouts)
    _add_sec("Static", statics)
    if include_temp_and_constant:
        _add_sec("Temp", temps)
        ET.SubElement(sections, "Section", {"Name": "Constant"})
    return sections


def build_fb_xml(
    fb_name: str,
    interface_sections: ET.Element,
    networks: Sequence[NetworkSpec],
    out_path: Path,
    *,
    block_number: int | None = None,
    target_cpu: str = "S7-1500",
    preserve_network_comments: bool = False,
    ctu_dbs: set[str] | None = None,
    ctd_dbs: set[str] | None = None,
    schema_dir: Path | None = None,
    workspace_root: Path | None = None,
) -> dict[str, int | str]:
    """Assemble, XSD-audit, and write a standalone SW.Blocks.FB XML (auto-strips MemoryReserve for S7-1200)."""
    tpl_path = locate_template("FB_LAD_Template.xml", workspace_root)
    root = ET.parse(tpl_path).getroot()
    fb = root.find("SW.Blocks.FB")
    if fb is None:
        raise ValueError(f"No SW.Blocks.FB in template {tpl_path}")
    al = fb.find("AttributeList")
    assert al is not None

    name_el = al.find("Name")
    if name_el is not None:
        name_el.text = fb_name
    num_el = al.find("Number")
    if block_number is not None:
        if num_el is None:
            num_el = ET.SubElement(al, "Number")
        num_el.text = str(block_number)
    elif num_el is not None:
        al.remove(num_el)

    if target_cpu.upper().startswith("S7-1200"):
        mem_res = al.find("MemoryReserve")
        if mem_res is not None:
            al.remove(mem_res)

    iface = al.find("Interface")
    assert iface is not None
    iface.clear()
    iface.append(copy.deepcopy(interface_sections))

    ol = fb.find("ObjectList")
    assert ol is not None
    ol.clear()
    ol.append(make_ml_text("Comment", None))
    for net in networks:
        ol.append(_make_compile_unit(net, keep_comments=preserve_network_comments))
    ol.append(make_ml_text("Title", None))

    reassign_hex_ids(root)
    stats = audit_lad_document(
        root,
        schema_dir=schema_dir,
        ctu_dbs=ctu_dbs,
        ctd_dbs=ctd_dbs,
        check_zero_comments=not preserve_network_comments,
    )
    serialize_xml_crlf(root, out_path, assert_no_ns0=True)
    return {"output": str(out_path), **stats}


def build_instance_db_xml(
    db_name: str,
    fb_name: str,
    interface_sections: ET.Element,
    out_path: Path,
    *,
    block_number: int | None = None,
    schema_dir: Path | None = None,
    workspace_root: Path | None = None,
) -> dict[str, int | str]:
    """Assemble, XSD-audit, and write a SW.Blocks.InstanceDB XML (Input/Output/InOut/Static only)."""
    tpl_path = locate_template("FB_InstanceDB_Template.xml", workspace_root)
    root = ET.parse(tpl_path).getroot()
    db = root.find("SW.Blocks.InstanceDB")
    if db is None:
        raise ValueError(f"No SW.Blocks.InstanceDB in template {tpl_path}")
    al = db.find("AttributeList")
    assert al is not None

    al.find("Name").text = db_name  # type: ignore[union-attr]
    al.find("InstanceOfName").text = fb_name  # type: ignore[union-attr]
    num_el = al.find("Number")
    if block_number is not None:
        if num_el is None:
            num_el = ET.SubElement(al, "Number")
        num_el.text = str(block_number)
    elif num_el is not None:
        al.remove(num_el)

    # Filter out Temp and Constant sections for InstanceDB
    idb_sections = copy.deepcopy(interface_sections)
    for sec in list(idb_sections):
        if local_tag(sec.tag) == "Section" and sec.attrib.get("Name") in ("Temp", "Constant"):
            idb_sections.remove(sec)

    iface = al.find("Interface")
    assert iface is not None
    iface.clear()
    iface.append(idb_sections)

    ol = db.find("ObjectList")
    if ol is not None:
        ol.clear()
        ol.append(make_ml_text("Comment", None))
        ol.append(make_ml_text("Title", None))

    reassign_hex_ids(root)
    stats = audit_lad_document(root, schema_dir=schema_dir, check_zero_comments=True)
    serialize_xml_crlf(root, out_path, assert_no_ns0=True)
    return {"output": str(out_path), **stats}


def build_ob1_call_fb_xml(
    fb_name: str,
    db_name: str,
    *,
    inputs: Sequence[tuple[str, str, Operand | str | None]] = (),
    inouts: Sequence[tuple[str, str, Operand | str | None]] = (),
    outputs: Sequence[tuple[str, str, str | None]] = (),
    backup_main_path: Path,
    out_path: Path,
    title: str | None = None,
    comment: str | None = None,
    schema_dir: Path | None = None,
    workspace_root: Path | None = None,
) -> dict[str, int | str]:
    """Build a Route B Main [OB1] XML that calls an FB + InstanceDB with full pin wiring."""
    b = FlgNetBuilder(default_scope="GlobalVariable")
    call_uid = b.add_fb_call(fb_name, db_name, inputs=inputs, inouts=inouts, outputs=outputs)
    b.wire_powerrail((call_uid, "en"))
    net = NetworkSpec(title=title, comment=comment, flgnet=b.to_element())
    return build_ob1_xml(
        [net],
        backup_main_path,
        out_path,
        template_name="OB1_CallFB_Template.xml",
        preserve_network_comments=bool(title or comment),
        schema_dir=schema_dir,
        workspace_root=workspace_root,
    )
