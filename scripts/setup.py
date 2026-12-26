#!/usr/bin/env python3
"""Agent-First One-Click Setup & Environment Verifier for tia-v16-agent-workflow.

Automates local onboarding on any Windows TIA Portal V16 workstation (or offline Linux/macOS dev box):
- Auto-detects Siemens TIA Portal V16 installation, Siemens.Engineering.dll, and PublicAPI V16 Schemas
- Installs Python dependencies from requirements.txt (--install-deps)
- Compiles scripts/ImportHmiScreenV16.exe locally from C# source via built-in .NET csc.exe (--build-importer)
- Installs the 3 workflow skills for Antigravity / Claude Code / Codex / Cursor (--install-skills)
- Generates a machine-matched .mcp.json pointing to the user's tia-portal MCP host (--write-mcp)
- Runs the full unit test suite and prints a clear readiness report (--check-only / --all)
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tia_core.config import GOLDEN_TEMPLATES, locate_seed_dir, locate_tia_v16_schemas_optional  # noqa: E402

REQUIRED_PACKAGES: tuple[tuple[str, str], ...] = (
    ("lxml", "lxml"),
    ("Pillow", "PIL"),
    ("python-docx", "docx"),
    ("pypdf", "pypdf"),
)
SKILL_NAMES: tuple[str, ...] = ("plc-spec-grill", "plc-tia-build", "plc-deliverable-pack")
DEFAULT_CSC = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")


def locate_tia_v16_root(override: str = "") -> Path | None:
    if override.strip():
        p = Path(override).expanduser()
        if p.is_dir():
            return p
    env_loc = os.environ.get("TiaPortalLocation", "").strip()
    if env_loc:
        p = Path(env_loc).expanduser()
        if p.is_dir():
            return p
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
                        if val and Path(str(val)).is_dir():
                            return Path(str(val))
                except OSError:
                    pass
        except Exception:
            pass
    for drive in ("C", "D", "E", "F"):
        cand = Path(f"{drive}:\\Program Files\\Siemens\\Automation\\Portal V16")
        if cand.is_dir():
            return cand
    return None


def probe_environment(tia_root_override: str = "") -> dict[str, Any]:
    tia_root = locate_tia_v16_root(tia_root_override)
    eng_dll = (tia_root / "PublicAPI" / "V16" / "Siemens.Engineering.dll") if tia_root else None
    schemas = locate_tia_v16_schemas_optional((tia_root / "PublicAPI" / "V16" / "Schemas") if tia_root else None)
    csc_exe = DEFAULT_CSC if DEFAULT_CSC.is_file() else None
    importer_exe = REPO_ROOT / "scripts" / "ImportHmiScreenV16.exe"
    seed_dir = locate_seed_dir()
    seed_ap16 = seed_dir / "Seed_1511C_TP700.ap16"
    mcp_json = REPO_ROOT / ".mcp.json"

    pkgs: list[dict[str, Any]] = []
    for display_name, mod_name in REQUIRED_PACKAGES:
        try:
            mod = importlib.import_module(mod_name)
            pkgs.append({"name": display_name, "ok": True, "version": str(getattr(mod, "__version__", "installed"))})
        except Exception as exc:
            pkgs.append({"name": display_name, "ok": False, "version": "", "error": str(exc)})

    missing_tpls = [t for t in GOLDEN_TEMPLATES if not (REPO_ROOT / "templates" / t).is_file()]

    mcp_ok = False
    mcp_cmd = ""
    if mcp_json.is_file():
        try:
            data = json.loads(mcp_json.read_text(encoding="utf-8"))
            cmd = data.get("mcpServers", {}).get("tia-portal", {}).get("command", "")
            mcp_cmd = str(cmd)
            mcp_ok = bool(cmd) and Path(cmd).is_file()
        except Exception:
            mcp_ok = False

    offline_ready = (
        sys.version_info >= (3, 10)
        and all(p["ok"] for p in pkgs)
        and len(missing_tpls) == 0
    )
    online_tia_ready = (
        offline_ready
        and os.name == "nt"
        and eng_dll is not None
        and eng_dll.is_file()
        and schemas is not None
        and importer_exe.is_file()
        and mcp_ok
    )

    next_steps: list[str] = []
    if not all(p["ok"] for p in pkgs):
        next_steps.append("python scripts/setup.py --install-deps")
    if os.name == "nt" and eng_dll and eng_dll.is_file() and not importer_exe.is_file():
        next_steps.append("python scripts/setup.py --build-importer")
    if not seed_ap16.is_file():
        next_steps.append(
            "Download Seed_1511C_TP700_v1.0.0.zip from GitHub Releases and extract into seed_project/Seed_1511C_TP700/ "
            "(or create a blank CPU 1511C-1 PN + TP700 Comfort project in TIA Portal V16)."
        )
    if not mcp_ok:
        next_steps.append(
            'Install a TIA Portal V16 MCP server, then run: python scripts/setup.py --write-mcp --mcp-exe "<path-to-TiaMcp.FoundationHost.exe>"'
        )

    return {
        "os": os.name,
        "python": sys.version.split()[0],
        "python_ok": sys.version_info >= (3, 10),
        "repo_root": str(REPO_ROOT),
        "offline_ready": offline_ready,
        "online_tia_ready": online_tia_ready,
        "packages": pkgs,
        "templates": {
            "expected": len(GOLDEN_TEMPLATES),
            "present": len(GOLDEN_TEMPLATES) - len(missing_tpls),
            "missing": missing_tpls,
            "ok": len(missing_tpls) == 0,
        },
        "tia_portal_v16": {
            "root": str(tia_root) if tia_root else "",
            "installed": tia_root is not None,
            "engineering_dll": str(eng_dll) if (eng_dll and eng_dll.is_file()) else "",
            "schemas_dir": str(schemas) if schemas else "",
            "csc_exe": str(csc_exe) if csc_exe else "",
        },
        "local_assets": {
            "hmi_importer_exe": {"path": str(importer_exe), "ok": importer_exe.is_file()},
            "seed_project_ap16": {"path": str(seed_ap16), "ok": seed_ap16.is_file()},
            "mcp_json": {"path": str(mcp_json), "command": mcp_cmd, "ok": mcp_ok},
        },
        "next_steps": next_steps,
    }


def install_python_deps() -> None:
    req = REPO_ROOT / "requirements.txt"
    cmd = [sys.executable, "-m", "pip", "install", "-r", str(req)]
    subprocess.run(cmd, check=True)


def build_hmi_importer(tia_root_override: str = "") -> Path:
    if os.name != "nt":
        raise RuntimeError("ImportHmiScreenV16.exe can only be compiled on Windows with TIA Portal V16 Openness.")
    if not DEFAULT_CSC.is_file():
        raise FileNotFoundError(f".NET Framework 4.x x64 compiler not found: {DEFAULT_CSC}")
    tia_root = locate_tia_v16_root(tia_root_override)
    if tia_root is None:
        raise FileNotFoundError("TIA Portal V16 installation directory not found. Pass --tia-root explicitly.")
    eng_dll = tia_root / "PublicAPI" / "V16" / "Siemens.Engineering.dll"
    if not eng_dll.is_file():
        raise FileNotFoundError(
            f"Siemens.Engineering.dll not found at {eng_dll}. Ensure TIA Portal Openness V16 is installed."
        )

    src_cs = REPO_ROOT / "scripts" / "ImportHmiScreenV16.cs"
    out_exe = REPO_ROOT / "scripts" / "ImportHmiScreenV16.exe"
    cmd = [
        str(DEFAULT_CSC),
        "/nologo",
        "/target:exe",
        "/platform:x64",
        "/codepage:65001",
        "/optimize+",
        f"/r:{eng_dll}",
        "/r:System.Xml.dll",
        "/r:System.Xml.Linq.dll",
        f"/out:{out_exe}",
        str(src_cs),
    ]
    subprocess.run(cmd, check=True)
    return out_exe


def install_skills(target: str) -> list[str]:
    src_root = REPO_ROOT / "skills"
    installed: list[str] = []

    def _copy_skills_to(dest_dir: Path) -> None:
        dest_dir.mkdir(parents=True, exist_ok=True)
        for sname in SKILL_NAMES:
            src = src_root / sname
            dst = dest_dir / sname
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(src, dst)
            installed.append(str(dst))

    targets = ["antigravity", "claude", "codex"] if target == "all" else [target]
    for t in targets:
        if t == "antigravity":
            _copy_skills_to(Path.home() / ".gemini" / "config" / "skills")
        elif t == "claude":
            _copy_skills_to(REPO_ROOT / ".claude" / "skills")
        elif t == "codex":
            _copy_skills_to(Path.home() / ".codex" / "skills")
        elif t == "cursor":
            rules_dir = REPO_ROOT / ".cursor" / "rules"
            rules_dir.mkdir(parents=True, exist_ok=True)
            dst_rule = rules_dir / "tia_v16_workflow.mdc"
            dst_rule.write_text(
                "---\ndescription: TIA Portal V16 PLC/HMI Engineering Protocol\nalwaysApply: true\n---\n\n"
                + (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            installed.append(str(dst_rule))
        else:
            raise ValueError(f"Unknown skill target: {t!r}")
    return installed


def write_mcp_config(mcp_exe: str, tia_root_override: str = "") -> Path:
    tia_root = locate_tia_v16_root(tia_root_override)
    tia_loc = str(tia_root) if tia_root else r"C:\Program Files\Siemens\Automation\Portal V16"
    cfg = {
        "mcpServers": {
            "tia-portal": {
                "type": "stdio",
                "command": mcp_exe,
                "args": ["--release-key", "16", "--tia-portal-location", tia_loc],
                "env": {"TiaPortalLocation": tia_loc},
            }
        }
    }
    out = REPO_ROOT / ".mcp.json"
    out.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="One-click setup & verifier for tia-v16-agent-workflow")
    parser.add_argument("--check-only", action="store_true", help="Read-only environment readiness probe")
    parser.add_argument("--all", action="store_true", help="Install Python deps, build importer (Windows), run tests")
    parser.add_argument("--install-deps", action="store_true", help="Install Python packages from requirements.txt")
    parser.add_argument("--build-importer", action="store_true", help="Compile scripts/ImportHmiScreenV16.exe via csc.exe")
    parser.add_argument(
        "--install-skills",
        choices=("antigravity", "claude", "codex", "cursor", "all"),
        default=None,
        help="Install workflow skills for the selected AI Agent",
    )
    parser.add_argument("--write-mcp", action="store_true", help="Generate .mcp.json using local TIA Portal V16 path")
    parser.add_argument("--mcp-exe", default="", help="Absolute path to TiaMcp.FoundationHost.exe (for --write-mcp)")
    parser.add_argument("--tia-root", default="", help="Override TIA Portal V16 install directory")
    parser.add_argument("--run-tests", action="store_true", help="Run full unit test suite")
    parser.add_argument("--json", action="store_true", help="Output JSON summary")
    args = parser.parse_args(argv)

    actions: list[str] = []
    if args.all or args.install_deps:
        install_python_deps()
        actions.append("installed_python_deps")

    if args.build_importer or (args.all and os.name == "nt" and locate_tia_v16_root(args.tia_root) is not None):
        out_exe = build_hmi_importer(args.tia_root)
        actions.append(f"built_importer:{out_exe}")

    if args.install_skills:
        paths = install_skills(args.install_skills)
        actions.append(f"installed_skills:{len(paths)}")

    if args.write_mcp:
        if not args.mcp_exe.strip():
            raise SystemExit("[ERROR] --write-mcp requires --mcp-exe <path-to-TiaMcp.FoundationHost.exe>")
        mcp_path = write_mcp_config(args.mcp_exe.strip(), args.tia_root)
        actions.append(f"wrote_mcp:{mcp_path}")

    tests_ok: bool | None = None
    if args.all or args.run_tests:
        proc = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", str(REPO_ROOT / "tests")], cwd=REPO_ROOT)
        tests_ok = proc.returncode == 0
        actions.append(f"tests:{'PASS' if tests_ok else 'FAIL'}")

    status = probe_environment(args.tia_root)
    status["actions_performed"] = actions
    if tests_ok is not None:
        status["tests_ok"] = tests_ok

    if args.json:
        print(json.dumps(status, ensure_ascii=False, indent=2))
    else:
        print(f"=== tia-v16-agent-workflow Setup Status ({status['repo_root']}) ===")
        print(f"  Python          : {status['python']} ({'OK' if status['python_ok'] else 'NEED >=3.10'})")
        print(f"  Golden Templates: {status['templates']['present']}/{status['templates']['expected']}")
        print(f"  TIA Portal V16  : {status['tia_portal_v16']['root'] or 'Not detected (offline mode available)'}")
        print(f"  V16 XSD Schemas : {status['tia_portal_v16']['schemas_dir'] or 'Not detected'}")
        print(f"  HMI Importer    : {'OK' if status['local_assets']['hmi_importer_exe']['ok'] else 'Not compiled yet'}")
        print(f"  Seed Project    : {'OK' if status['local_assets']['seed_project_ap16']['ok'] else 'Not unpacked yet'}")
        print(f"  MCP Config      : {'OK' if status['local_assets']['mcp_json']['ok'] else 'Not configured yet'}")
        print(f"  Offline Ready   : {status['offline_ready']} | Online TIA Ready: {status['online_tia_ready']}")
        if status["next_steps"]:
            print("\nNext steps:")
            for idx, step in enumerate(status["next_steps"], 1):
                print(f"  {idx}. {step}")

    if tests_ok is False:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
