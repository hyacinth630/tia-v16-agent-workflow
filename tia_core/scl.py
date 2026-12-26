"""Native Siemens TIA Portal V16 SCL Block Generator & Static Safety Linter.

Unlocks complex industrial control algorithms without LAD XML template ceilings:
- Generates TIA V16-compliant external source `.scl` files (UTF-8 without BOM, CRLF)
  for `FUNCTION_BLOCK`, `FUNCTION`, `TYPE` (UDT), and `DATA_BLOCK` (Global or FB InstanceDB).
- Automatically emits exact TIA V16 `{InstructionName := '...'; LibVersion := '1.0'}` pragmas
  for multi-instance IEC timers, counters, and edge detectors (`TON_TIME`, `TOF_TIME`, `TP_TIME`,
  `CTU_INT`, `CTD_INT`, `CTUD_INT`, `R_TRIG`, `F_TRIG`).
- Provides reusable industrial snippets: analog `NORM_X`/`SCALE_X`, first-order low-pass filter,
  anti-windup discrete PID, and `CASE ... ELSE` safe state machine templates.
- Enforces static electrical & TIA V16 SCL safety rules BEFORE calling `ImportPlcExternalSource`:
  no BOM, no S7-200/S5 cross-talk, balanced delimiters, mandatory `CASE ... ELSE` fallback,
  no IEC timers/triggers in `VAR_TEMP`, no `.Q` on `CTU_INT` (must be `.QU`), and unconditional
  IEC timer/counter scanning check.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

_ASCII_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

IEC_MULTI_INSTANCE_TYPES: dict[str, str] = {
    "TON_TIME": "1.0",
    "TOF_TIME": "1.0",
    "TP_TIME": "1.0",
    "TONR_TIME": "1.0",
    "CTU_INT": "1.0",
    "CTD_INT": "1.0",
    "CTUD_INT": "1.0",
    "CTU_DINT": "1.0",
    "CTD_DINT": "1.0",
    "R_TRIG": "1.0",
    "F_TRIG": "1.0",
}

_CTU_TYPES = {"CTU_INT", "CTU_DINT", "CTUD_INT"}
_FORBIDDEN_PLATFORMS = (
    (re.compile(r"\bSM0\.\d+\b", re.IGNORECASE), "S7-200 system marker (SM0.x) forbidden in S7-1200/1500"),
    (re.compile(r"\bS5T#", re.IGNORECASE), "Legacy S5 timer literal (S5T#) forbidden; use IEC T#"),
)


def _assert_ascii_ident(name: str, kind: str = "identifier") -> str:
    s = name.strip()
    if not s or not s.isascii() or not _ASCII_IDENT_RE.match(s):
        raise ValueError(f"TIA V16 SCL {kind} must be pure ASCII identifier: {name!r}")
    return s


def _format_var_decl(v: SclVar, indent: str = "      ") -> str:
    _assert_ascii_ident(v.name, "variable name")
    dt = v.data_type.strip()
    dt_upper = dt.upper()
    pragma = ""
    if dt_upper in IEC_MULTI_INSTANCE_TYPES:
        ver = IEC_MULTI_INSTANCE_TYPES[dt_upper]
        pragma = f" {{InstructionName := '{dt}'; LibVersion := '{ver}'}}"
    elif v.retain:
        pragma = f" {{ ExternalAccessible := 'True' }}" if v.retain == "EXT" else ""

    init_part = f" := {v.initial.strip()}" if v.initial.strip() else ""
    cmt_part = f"   // {v.comment.strip()}" if v.comment.strip() else ""
    return f"{indent}{v.name}{pragma} : {dt}{init_part};{cmt_part}"


def _render_var_section(header: str, items: Sequence[SclVar]) -> list[str]:
    if not items:
        return []
    lines = [f"   {header}"]
    for v in items:
        lines.append(_format_var_decl(v))
    lines.append("   END_VAR")
    lines.append("")
    return lines


@dataclass(frozen=True)
class SclVar:
    name: str
    data_type: str
    initial: str = ""
    comment: str = ""
    retain: str = ""


@dataclass(frozen=True)
class SclRegion:
    name: str
    body: str


@dataclass
class SclFunctionBlock:
    name: str
    inputs: list[SclVar] = field(default_factory=list)
    outputs: list[SclVar] = field(default_factory=list)
    inouts: list[SclVar] = field(default_factory=list)
    statics: list[SclVar] = field(default_factory=list)
    temps: list[SclVar] = field(default_factory=list)
    constants: list[SclVar] = field(default_factory=list)
    regions: list[SclRegion] = field(default_factory=list)
    optimized: bool = True
    version: str = "0.1"
    header_comment: str = ""

    def render(self) -> str:
        _assert_ascii_ident(self.name, "FUNCTION_BLOCK name")
        for tv in self.temps:
            if tv.data_type.strip().upper() in IEC_MULTI_INSTANCE_TYPES:
                raise ValueError(
                    f"Stateful IEC block '{tv.data_type}' ({tv.name}) MUST be in statics (VAR), NOT temps (VAR_TEMP)!"
                )
        lines: list[str] = []
        if self.header_comment.strip():
            lines.append(f"// {self.header_comment.strip()}")
        lines.append(f'FUNCTION_BLOCK "{self.name}"')
        lines.append(f"{{ S7_Optimized_Access := '{'TRUE' if self.optimized else 'FALSE'}' }}")
        lines.append(f"VERSION : {self.version}")

        lines.extend(_render_var_section("VAR_INPUT", self.inputs))
        lines.extend(_render_var_section("VAR_OUTPUT", self.outputs))
        lines.extend(_render_var_section("VAR_IN_OUT", self.inouts))
        lines.extend(_render_var_section("VAR", self.statics))
        lines.extend(_render_var_section("VAR_TEMP", self.temps))
        lines.extend(_render_var_section("VAR CONSTANT", self.constants))

        lines.append("BEGIN")
        for reg in self.regions:
            lines.append(f"   REGION {reg.name}")
            for raw_line in reg.body.strip("\r\n").splitlines():
                lines.append(f"      {raw_line}" if raw_line.strip() else "")
            lines.append("   END_REGION;")
            lines.append("")
        lines.append("END_FUNCTION_BLOCK")
        return "\n".join(lines) + "\n"


@dataclass
class SclFunction:
    name: str
    return_type: str = "Void"
    inputs: list[SclVar] = field(default_factory=list)
    outputs: list[SclVar] = field(default_factory=list)
    inouts: list[SclVar] = field(default_factory=list)
    temps: list[SclVar] = field(default_factory=list)
    constants: list[SclVar] = field(default_factory=list)
    regions: list[SclRegion] = field(default_factory=list)
    optimized: bool = True
    version: str = "0.1"
    header_comment: str = ""

    def render(self) -> str:
        _assert_ascii_ident(self.name, "FUNCTION name")
        for tv in self.temps:
            if tv.data_type.strip().upper() in IEC_MULTI_INSTANCE_TYPES:
                raise ValueError(
                    f"Stateful IEC block '{tv.data_type}' ({tv.name}) cannot be declared inside FC VAR_TEMP!"
                )
        lines: list[str] = []
        if self.header_comment.strip():
            lines.append(f"// {self.header_comment.strip()}")
        lines.append(f'FUNCTION "{self.name}" : {self.return_type.strip()}')
        lines.append(f"{{ S7_Optimized_Access := '{'TRUE' if self.optimized else 'FALSE'}' }}")
        lines.append(f"VERSION : {self.version}")

        lines.extend(_render_var_section("VAR_INPUT", self.inputs))
        lines.extend(_render_var_section("VAR_OUTPUT", self.outputs))
        lines.extend(_render_var_section("VAR_IN_OUT", self.inouts))
        lines.extend(_render_var_section("VAR_TEMP", self.temps))
        lines.extend(_render_var_section("VAR CONSTANT", self.constants))

        lines.append("BEGIN")
        for reg in self.regions:
            lines.append(f"   REGION {reg.name}")
            for raw_line in reg.body.strip("\r\n").splitlines():
                lines.append(f"      {raw_line}" if raw_line.strip() else "")
            lines.append("   END_REGION;")
            lines.append("")
        lines.append("END_FUNCTION")
        return "\n".join(lines) + "\n"


@dataclass
class SclUdt:
    name: str
    members: list[SclVar] = field(default_factory=list)
    version: str = "0.1"

    def render(self) -> str:
        _assert_ascii_ident(self.name, "TYPE (UDT) name")
        lines = [f'TYPE "{self.name}"', f"VERSION : {self.version}", "   STRUCT"]
        for m in self.members:
            lines.append(_format_var_decl(m))
        lines.extend(["   END_STRUCT;", "", "END_TYPE"])
        return "\n".join(lines) + "\n"


@dataclass
class SclDataBlock:
    name: str
    instance_of: str = ""
    members: list[SclVar] = field(default_factory=list)
    init_assignments: list[str] = field(default_factory=list)
    optimized: bool = True
    non_retain: bool = True
    version: str = "0.1"

    def render(self) -> str:
        _assert_ascii_ident(self.name, "DATA_BLOCK name")
        lines = [
            f'DATA_BLOCK "{self.name}"',
            f"{{ S7_Optimized_Access := '{'TRUE' if self.optimized else 'FALSE'}' }}",
            f"VERSION : {self.version}",
        ]
        if self.non_retain:
            lines.append("NON_RETAIN")
        if self.instance_of.strip():
            fb_n = _assert_ascii_ident(self.instance_of, "FB name")
            lines.append(f'"{fb_n}"')
        else:
            lines.append("   STRUCT")
            for m in self.members:
                lines.append(_format_var_decl(m))
            lines.append("   END_STRUCT;")
        lines.extend(["", "BEGIN"])
        for assign in self.init_assignments:
            lines.append(f"   {assign.strip()}")
        lines.append("END_DATA_BLOCK")
        return "\n".join(lines) + "\n"


# ==============================================================================
# Reusable Industrial SCL Snippets (Analog Scaling, Filtering, PID, Safe CASE)
# ==============================================================================


def scl_analog_scale(
    raw_var: str,
    eng_out: str,
    *,
    eng_min: float = 0.0,
    eng_max: float = 100.0,
    raw_min: int = 0,
    raw_max: int = 27648,
    temp_norm: str = "#temp_Norm",
    clamp: bool = True,
) -> str:
    """Emit S7-1200/1500 native NORM_X + SCALE_X analog conversion with optional range clamping."""
    if raw_max == raw_min:
        raise ValueError("raw_max and raw_min must differ")
    lines = [
        f"{temp_norm} := NORM_X(MIN := {int(raw_min)}, VALUE := {raw_var}, MAX := {int(raw_max)});",
        f"{eng_out} := SCALE_X(MIN := {float(eng_min)}, VALUE := {temp_norm}, MAX := {float(eng_max)});",
    ]
    if clamp:
        lo, hi = min(float(eng_min), float(eng_max)), max(float(eng_min), float(eng_max))
        lines.append(f"{eng_out} := LIMIT(MN := {lo}, IN := {eng_out}, MX := {hi});")
    return "\n".join(lines)


def scl_first_order_filter(input_expr: str, output_var: str, *, alpha: float = 0.2) -> str:
    """Emit discrete first-order exponential low-pass filter (0 < alpha <= 1)."""
    if not (0.0 < alpha <= 1.0):
        raise ValueError(f"Filter alpha must be in (0, 1], got {alpha}")
    return f"{output_var} := {output_var} + {float(alpha)} * ({input_expr} - {output_var});"


def scl_discrete_pid(
    *,
    enable_expr: str,
    sp_expr: str,
    pv_expr: str,
    out_var: str,
    err_var: str = "#stat_PidErr",
    prev_err_var: str = "#stat_PidPrevErr",
    integ_var: str = "#stat_PidInteg",
    kp_expr: str = "2.0",
    ki_expr: str = "0.5",
    kd_expr: str = "0.1",
    dt_sec: float = 0.1,
    out_min: float = 0.0,
    out_max: float = 100.0,
    temp_raw: str = "#temp_PidRaw",
) -> str:
    """Emit anti-windup positional discrete PID with bumpless zeroing when disabled/E-Stopped."""
    lo, hi = float(out_min), float(out_max)
    dt = float(dt_sec)
    return "\n".join([
        f"IF {enable_expr} THEN",
        f"   {err_var} := {sp_expr} - {pv_expr};",
        f"   {integ_var} := LIMIT(MN := {lo}, IN := {integ_var} + ({ki_expr} * {err_var} * {dt}), MX := {hi});",
        f"   {temp_raw} := ({kp_expr} * {err_var}) + {integ_var} + ({kd_expr} * ({err_var} - {prev_err_var}) / {dt});",
        f"   {out_var} := LIMIT(MN := {lo}, IN := {temp_raw}, MX := {hi});",
        f"   {prev_err_var} := {err_var};",
        "ELSE",
        f"   {err_var} := 0.0;",
        f"   {prev_err_var} := 0.0;",
        f"   {integ_var} := 0.0;",
        f"   {out_var} := {lo};",
        "END_IF;",
    ])


def scl_state_machine_case(
    step_var: str,
    cases: Sequence[tuple[int | str, str]],
    *,
    else_body: str,
) -> str:
    """Emit a safe IEC SCL CASE state machine enforcing a non-empty ELSE fallback."""
    if not else_body.strip():
        raise ValueError("SCL CASE state machine MUST provide a non-empty ELSE fallback branch!")
    lines = [f"CASE {step_var} OF"]
    for label, body in cases:
        lines.append(f"   {label}:")
        for ln in body.strip("\r\n").splitlines():
            lines.append(f"      {ln}" if ln.strip() else "")
    lines.append("   ELSE")
    for ln in else_body.strip("\r\n").splitlines():
        lines.append(f"      {ln}" if ln.strip() else "")
    lines.append("END_CASE;")
    return "\n".join(lines)


# ==============================================================================
# Static TIA V16 SCL Linter & File Writer
# ==============================================================================


def _strip_scl_comments(code: str) -> str:
    """Remove (* ... *) block comments and // line comments while preserving newlines."""
    no_block = re.sub(r"\(\*.*?\*\)", lambda m: "\n" * m.group(0).count("\n"), code, flags=re.S)
    no_line = re.sub(r"//[^\r\n]*", "", no_block)
    return no_line


def audit_scl_source(code: str, *, require_ascii: bool = False) -> dict[str, Any]:
    """Audit SCL external source code against TIA Portal V16 syntax & electrical safety rules."""
    errors: list[str] = []
    warnings: list[str] = []

    if code.startswith("\ufeff"):
        errors.append("SCL file starts with UTF-8 BOM (forbidden by TIA V16 external source importer)")
    if require_ascii and not code.isascii():
        errors.append("Non-ASCII characters found when ascii_only=True")

    cleaned = _strip_scl_comments(code)

    # 1. Forbidden platform cross-talk
    for pat, msg in _FORBIDDEN_PLATFORMS:
        if pat.search(cleaned):
            errors.append(msg)

    # 2. Balanced block & control delimiters
    pairs = (
        ("FUNCTION_BLOCK", "END_FUNCTION_BLOCK"),
        ("FUNCTION", "END_FUNCTION"),
        ("DATA_BLOCK", "END_DATA_BLOCK"),
        ("TYPE", "END_TYPE"),
        ("STRUCT", "END_STRUCT"),
        ("REGION", "END_REGION"),
        ("IF", "END_IF"),
        ("CASE", "END_CASE"),
        ("FOR", "END_FOR"),
        ("WHILE", "END_WHILE"),
    )
    for open_kw, close_kw in pairs:
        if open_kw == "FUNCTION":
            # Avoid double-counting FUNCTION_BLOCK
            n_open = len(re.findall(r"\bFUNCTION\b(?!_BLOCK)", cleaned, re.IGNORECASE))
            n_close = len(re.findall(r"\bEND_FUNCTION\b(?!_BLOCK)", cleaned, re.IGNORECASE))
        else:
            n_open = len(re.findall(rf"\b{open_kw}\b", cleaned, re.IGNORECASE))
            n_close = len(re.findall(rf"\b{close_kw}\b", cleaned, re.IGNORECASE))
        if n_open != n_close:
            errors.append(f"Unbalanced SCL block delimiters: {open_kw}={n_open} vs {close_kw}={n_close}")

    n_var_open = len(re.findall(r"\bVAR(?:_INPUT|_OUTPUT|_IN_OUT|_TEMP|\s+CONSTANT)?\b", cleaned, re.IGNORECASE))
    n_var_close = len(re.findall(r"\bEND_VAR\b", cleaned, re.IGNORECASE))
    if n_var_open != n_var_close:
        errors.append(f"Unbalanced VAR / END_VAR blocks: VAR*={n_var_open} vs END_VAR={n_var_close}")

    # 3. VAR_TEMP must never declare stateful IEC timers / counters / triggers
    for m in re.finditer(r"\bVAR_TEMP\b(.*?)\bEND_VAR\b", cleaned, re.S | re.IGNORECASE):
        body = m.group(1)
        for iec_type in IEC_MULTI_INSTANCE_TYPES:
            if re.search(rf":\s*{iec_type}\b", body, re.IGNORECASE):
                errors.append(f"Stateful IEC type '{iec_type}' declared inside VAR_TEMP (must be in VAR/Static)")

    # 4. Collect declared multi-instance IEC timers/counters for usage checks
    iec_inst_types: dict[str, str] = {}
    for m in re.finditer(
        r"\b([A-Za-z_][A-Za-z0-9_]*)\s*(?:\{[^}]*\})?\s*:\s*(" + "|".join(IEC_MULTI_INSTANCE_TYPES) + r")\b",
        cleaned,
        re.IGNORECASE,
    ):
        iec_inst_types[m.group(1)] = m.group(2).upper()

    # Check CTU .Q misuse (must use .QU)
    for inst_name, inst_type in iec_inst_types.items():
        if inst_type in _CTU_TYPES:
            if re.search(rf"#?{re.escape(inst_name)}\.Q\b", cleaned):
                errors.append(
                    f"CTU instance '{inst_name}' accessed via '.Q'; TIA V16 SCL/LAD requires '.QU'!"
                )

    # 5. Every CASE block must have an ELSE fallback + check unconditional IEC timer scanning
    case_stack: list[bool] = []  # tracks whether each active CASE saw an ELSE
    cond_depth = 0
    raw_lines = code.splitlines()
    clean_lines = cleaned.splitlines()

    for line_no, cl in enumerate(clean_lines, start=1):
        upper = cl.upper()
        raw_ln = raw_lines[line_no - 1] if line_no - 1 < len(raw_lines) else ""

        if re.search(r"\bCASE\b", upper):
            case_stack.append(False)
            cond_depth += 1
        elif re.search(r"\bEND_CASE\b", upper):
            if case_stack:
                saw_else = case_stack.pop()
                if not saw_else:
                    errors.append(f"Line {line_no}: CASE statement missing mandatory ELSE safety fallback!")
            cond_depth = max(0, cond_depth - 1)
        elif re.search(r"\bELSE\b", upper) and not re.search(r"\bELSIF\b", upper):
            if case_stack:
                case_stack[-1] = True

        if re.search(r"\bIF\b", upper) and not re.search(r"\bEND_IF\b", upper):
            cond_depth += 1
        elif re.search(r"\bEND_IF\b", upper):
            cond_depth = max(0, cond_depth - 1)
        elif re.search(r"\b(?:FOR|WHILE)\b", upper):
            cond_depth += 1
        elif re.search(r"\b(?:END_FOR|END_WHILE)\b", upper):
            cond_depth = max(0, cond_depth - 1)

        if cond_depth > 0 and "@allow-conditional-iec" not in raw_ln:
            for inst_name in iec_inst_types:
                if re.search(rf"#?{re.escape(inst_name)}\s*\(", cl):
                    errors.append(
                        f"Line {line_no}: IEC instance '{inst_name}(...)' called inside conditional IF/CASE/loop "
                        "(risks skipped reset; move call outside conditional or mark '// @allow-conditional-iec')"
                    )

    return {
        "ok": len(errors) == 0,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "iec_instances": iec_inst_types,
        "errors": errors,
        "warnings": warnings,
    }


def write_scl_file(
    source: str | SclFunctionBlock | SclFunction | SclUdt | SclDataBlock | Sequence[Any],
    out_path: Path,
    *,
    ascii_only: bool = False,
    audit: bool = True,
) -> dict[str, Any]:
    """Render, statically audit, and write a BOM-free CRLF `.scl` external source file."""
    if isinstance(source, str):
        code = source
    elif hasattr(source, "render"):
        code = source.render()
    else:
        parts = [item if isinstance(item, str) else item.render() for item in source]
        code = "\n".join(p.rstrip() for p in parts) + "\n"

    report = audit_scl_source(code, require_ascii=ascii_only) if audit else {"ok": True, "errors": [], "warnings": [], "iec_instances": {}}
    if audit and not report["ok"]:
        raise ValueError("TIA V16 SCL static audit failed:\n- " + "\n- ".join(report["errors"]))

    normalized = code.replace("\r\n", "\n").replace("\n", "\r\n")
    raw = normalized.encode("ascii" if ascii_only else "utf-8")
    if raw.startswith(b"\xef\xbb\xbf"):
        raise ValueError("Refusing to write UTF-8 BOM to SCL external source")

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(raw)
    return {
        "output": str(out),
        "bytes": len(raw),
        "encoding": "ascii" if ascii_only else "utf-8",
        "iec_instances": len(report.get("iec_instances", {})),
        "ok": True,
    }
