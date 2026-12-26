"""Zero-hardcode environment, path, and TIA Portal V16 asset resolver."""

from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = REPO_ROOT / "templates"
SCRIPTS_DIR = REPO_ROOT / "scripts"
BUILD_DIR = REPO_ROOT / "build"
DOCS_DIR = REPO_ROOT / "docs"

FLGNET_NS = "http://www.siemens.com/automation/Openness/SW/NetworkSource/FlgNet/v4"
INTERFACE_NS = "http://www.siemens.com/automation/Openness/SW/Interface/v4"

GOLDEN_TEMPLATES: tuple[str, ...] = (
    "DB_CTD_Template.scl",
    "DB_CTU_Template.scl",
    "DB_TOF_Template.scl",
    "DB_TON_Template.scl",
    "DB_TP_Template.scl",
    "FB_InstanceDB_Template.xml",
    "FB_LAD_Template.xml",
    "HMI_Screen_Advanced_KitchenSink.xml",
    "HMI_Screen_KitchenSink.xml",
    "HMI_Tags_Real_Template.xml",
    "HMI_Tags_Template.xml",
    "OB1_CallFB_Template.xml",
    "OB1_Ext_Analog_Template.xml",
    "OB1_Math_Template.xml",
    "OB1_Mixer_Edge_Template.xml",
    "OB1_PureLAD_Template.xml",
    "OB1_TimeMove_Eq_Template.xml",
    "OB1_Traffic_Int_Template.xml",
    "PLC_Tags_Comment_Template.xml",
    "PLC_Tags_Template.xml",
)


def locate_template(name: str, workspace_root: Path | None = None) -> Path:
    """Resolve a template from workspace templates/ first, falling back to repo templates/."""
    candidates: list[Path] = []
    if workspace_root is not None:
        candidates.append(Path(workspace_root) / "templates" / name)
    candidates.append(TEMPLATES_DIR / name)
    for path in candidates:
        if path.is_file():
            return path
    raise FileNotFoundError(
        f"Golden template '{name}' not found in: {', '.join(str(p) for p in candidates)}"
    )


def locate_tia_v16_schemas(override: Path | None = None) -> Path:
    """Locate Siemens TIA Portal V16 PublicAPI XSD Schemas directory."""
    if override is not None:
        p = Path(override)
        if p.is_dir():
            return p
        raise FileNotFoundError(f"Explicit TIA V16 schema directory not found: {p}")

    env_loc = os.environ.get("TiaPortalLocation", "").strip()
    if env_loc:
        candidate = Path(env_loc) / "PublicAPI" / "V16" / "Schemas"
        if candidate.is_dir():
            return candidate

    if os.name == "nt":
        try:
            import winreg

            for flag in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                try:
                    with winreg.OpenKey(
                        winreg.HKEY_LOCAL_MACHINE,
                        r"SOFTWARE\Siemens\Automation\_InstalledSW\TIAP16\Global",
                        0,
                        winreg.KEY_READ | flag,
                    ) as key:
                        val, _ = winreg.QueryValueEx(key, "Path")
                        if val:
                            candidate = Path(str(val)) / "PublicAPI" / "V16" / "Schemas"
                            if candidate.is_dir():
                                return candidate
                except OSError:
                    pass
        except Exception:
            pass

    for drive in ("C", "D", "E", "F"):
        candidate = Path(
            f"{drive}:\\Program Files\\Siemens\\Automation\\Portal V16\\PublicAPI\\V16\\Schemas"
        )
        if candidate.is_dir():
            return candidate

    raise FileNotFoundError(
        "Could not locate TIA Portal V16 PublicAPI Schemas directory. "
        "Set TiaPortalLocation environment variable or pass schema_dir explicitly."
    )


def locate_tia_v16_schemas_optional(override: Path | None = None) -> Path | None:
    """Return TIA Portal V16 PublicAPI Schemas path if installed locally, else None."""
    try:
        return locate_tia_v16_schemas(override)
    except FileNotFoundError:
        return None


def locate_seed_dir() -> Path:
    """Locate the default CPU 1511C-1 PN + TP700 Comfort seed project directory."""
    env_seed = os.environ.get("TIA_SEED_DIR", "").strip()
    if env_seed:
        return Path(env_seed).expanduser()
    return REPO_ROOT / "seed_project" / "Seed_1511C_TP700"


def locate_dest_root() -> Path:
    """Locate destination root directory for cloned TIA projects."""
    env_dest = os.environ.get("TIA_DEST_ROOT", "").strip()
    if env_dest:
        return Path(env_dest).expanduser()
    return REPO_ROOT / "tia_projects"


def locate_hmi_importer() -> Path:
    """Locate local compiled Openness V16 Classic HMI screen importer."""
    return SCRIPTS_DIR / "ImportHmiScreenV16.exe"
