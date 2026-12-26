"""TIA Portal V16 PLC/HMI Shared Engineering SDK (tia_core).

Eliminates copy-paste boilerplate across build scripts by providing:
- Zero-hardcode path & V16 XSD discovery (`config`)
- SimaticML / WinCC XML namespace, ID, and CRLF helpers (`xml_utils`)
- PLC & Classic HMI tag table builders + bit-level zero-overlap auditor + IEC DB SCL builder (`tags`)
- Unified Route A / Route B FlgNet/v4 LAD builder + electrical & local V16 XSD auditor (`lad`)
- Declarative 9-widget Classic WinCC HMI builder (`hmi`)
- Offline 1:1 HMI XML -> High-DPI PNG visual preview renderer & automated layout linter (`hmi_preview`)
"""

from .config import (
    BUILD_DIR,
    DOCS_DIR,
    FLGNET_NS,
    GOLDEN_TEMPLATES,
    INTERFACE_NS,
    REPO_ROOT,
    SCRIPTS_DIR,
    TEMPLATES_DIR,
    locate_dest_root,
    locate_hmi_importer,
    locate_seed_dir,
    locate_template,
    locate_tia_v16_schemas,
    locate_tia_v16_schemas_optional,
)
from .hmi import HmiScreenBuilder
from .lad import (
    FlgNetBuilder,
    NetworkSpec,
    audit_lad_document,
    build_fb_xml,
    build_instance_db_xml,
    build_interface_sections,
    build_ob1_call_fb_xml,
    build_ob1_xml,
    int_const,
    local_op,
    real_const,
    time_const,
    uint_const,
    var_op,
)
from .plc_sim import (
    CtdState,
    CtuState,
    InvariantViolationError,
    PlcSimulator,
    ScenarioResult,
    ScenarioSuite,
    TofState,
    TonState,
    TpState,
    compile_lad_block,
    parse_s7_time_ms,
)
from .scl import (
    IEC_MULTI_INSTANCE_TYPES,
    SclDataBlock,
    SclFunction,
    SclFunctionBlock,
    SclRegion,
    SclUdt,
    SclVar,
    audit_scl_source,
    scl_analog_scale,
    scl_discrete_pid,
    scl_first_order_filter,
    scl_state_machine_case,
    write_scl_file,
)
from .tags import (
    HmiTagSpec,
    TagSpec,
    address_bits,
    build_hmi_tag_table,
    build_iec_db_scl,
    build_plc_tag_table,
    validate_no_overlap,
)
from .xml_utils import (
    assert_unique_ids,
    load_clean_native_interface,
    make_ml_text,
    reassign_hex_ids,
    serialize_xml_crlf,
    strip_ns_clone,
)

__all__ = [
    # config
    "REPO_ROOT",
    "TEMPLATES_DIR",
    "SCRIPTS_DIR",
    "BUILD_DIR",
    "DOCS_DIR",
    "FLGNET_NS",
    "INTERFACE_NS",
    "GOLDEN_TEMPLATES",
    "locate_template",
    "locate_tia_v16_schemas",
    "locate_tia_v16_schemas_optional",
    "locate_seed_dir",
    "locate_dest_root",
    "locate_hmi_importer",
    # xml_utils
    "strip_ns_clone",
    "reassign_hex_ids",
    "assert_unique_ids",
    "make_ml_text",
    "load_clean_native_interface",
    "serialize_xml_crlf",
    # tags
    "TagSpec",
    "HmiTagSpec",
    "address_bits",
    "validate_no_overlap",
    "build_plc_tag_table",
    "build_hmi_tag_table",
    "build_iec_db_scl",
    # lad
    "FlgNetBuilder",
    "NetworkSpec",
    "var_op",
    "local_op",
    "int_const",
    "uint_const",
    "real_const",
    "time_const",
    "audit_lad_document",
    "build_ob1_xml",
    "build_interface_sections",
    "build_fb_xml",
    "build_instance_db_xml",
    "build_ob1_call_fb_xml",
    # spec (SSOT)
    "HardwareSpec",
    "IecDbSpec",
    "SpecTag",
    "SpecNetwork",
    "SpecScenario",
    "ProjectSpec",
    "audit_cross_consistency",
    # plc_sim (virtual PLC)
    "parse_s7_time_ms",
    "TonState",
    "TofState",
    "TpState",
    "CtuState",
    "CtdState",
    "InvariantViolationError",
    "PlcSimulator",
    "ScenarioResult",
    "ScenarioSuite",
    "compile_lad_block",
    # scl (native V16 SCL blocks & static linter)
    "IEC_MULTI_INSTANCE_TYPES",
    "SclVar",
    "SclRegion",
    "SclFunctionBlock",
    "SclFunction",
    "SclUdt",
    "SclDataBlock",
    "scl_analog_scale",
    "scl_first_order_filter",
    "scl_discrete_pid",
    "scl_state_machine_case",
    "audit_scl_source",
    "write_scl_file",
    # hmi & preview
    "HmiScreenBuilder",
    "lint_hmi_screen",
    "render_hmi_preview",
]


def __getattr__(name: str):
    """Lazily expose CLI submodules so `python -m tia_core.spec` / `hmi_preview` stay warning-free."""
    if name in ("lint_hmi_screen", "render_hmi_preview"):
        from . import hmi_preview

        return getattr(hmi_preview, name)
    if name in (
        "HardwareSpec",
        "IecDbSpec",
        "SpecTag",
        "SpecNetwork",
        "SpecScenario",
        "ProjectSpec",
        "audit_cross_consistency",
    ):
        from . import spec

        return getattr(spec, name)
    raise AttributeError(f"module 'tia_core' has no attribute {name!r}")
