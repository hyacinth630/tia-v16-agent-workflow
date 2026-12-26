#!/usr/bin/env python3
"""Clone the TIA Portal V16 seed project (CPU 1511C-1 PN + TP700 Comfort) for Stage 0.

Safely copies the entire seed project directory into:
    <dest_root>/auto_<slug>_<MMDD_HHMM>/<seed_folder_name>/

CRITICAL SAFETY RULES:
- NEVER renames the inner `.ap16` file or its enclosing seed folder name (prevents TIA Portal
  internal metadata/checksum corruption).
- Skips transient TIA Portal lock files (`write.lock`, `~PEData.*`).
- Refuses to overwrite an existing destination folder.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SEED_DIR = (
    Path(os.environ["TIA_SEED_DIR"]).expanduser()
    if os.environ.get("TIA_SEED_DIR", "").strip()
    else (REPO_ROOT / "seed_project" / "Seed_1511C_TP700")
)
DEFAULT_DEST_ROOT = (
    Path(os.environ["TIA_DEST_ROOT"]).expanduser()
    if os.environ.get("TIA_DEST_ROOT", "").strip()
    else (REPO_ROOT / "tia_projects")
)

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_]{0,31}$")
TS_RE = re.compile(r"^\d{4}_\d{4}$")

TRANSIENT_LOCK_NAMES = {"write.lock"}
TRANSIENT_LOCK_PREFIXES = ("~PEData.",)


def _ignore_transient(_dirpath: str, names: list[str]) -> set[str]:
    return {
        name
        for name in names
        if name in TRANSIENT_LOCK_NAMES or any(name.startswith(p) for p in TRANSIENT_LOCK_PREFIXES)
    }


def find_seed_ap16(seed_dir: Path) -> Path:
    expected = seed_dir / f"{seed_dir.name}.ap16"
    if expected.is_file():
        return expected
    ap16_files = sorted(seed_dir.glob("*.ap16"))
    if len(ap16_files) == 1:
        return ap16_files[0]
    if len(ap16_files) > 1:
        raise RuntimeError(f"Multiple .ap16 files found in seed directory {seed_dir}: {ap16_files}")
    raise FileNotFoundError(f"No .ap16 project file found inside seed directory: {seed_dir}")


def detect_open_locks(seed_dir: Path) -> list[Path]:
    return [
        candidate
        for candidate in (
            seed_dir / "System" / "~PEData.1",
            seed_dir / "IM" / "SearchIndex" / "write.lock",
        )
        if candidate.exists()
    ]


def clone_seed_project(
    slug: str,
    seed_dir: Path = DEFAULT_SEED_DIR,
    dest_root: Path = DEFAULT_DEST_ROOT,
    timestamp: str | None = None,
    dry_run: bool = False,
) -> dict[str, object]:
    slug_norm = slug.strip().lower()
    if not SLUG_RE.match(slug_norm):
        raise ValueError(
            f"Invalid --slug {slug!r}. Must match ^[a-z0-9][a-z0-9_]{{0,31}}$ (pure ASCII lowercase)."
        )

    ts = timestamp or dt.datetime.now().strftime("%m%d_%H%M")
    if not TS_RE.match(ts):
        raise ValueError(f"Invalid --timestamp {ts!r}. Expected format MMDD_HHMM (e.g., 1226_1630).")

    if not seed_dir.is_dir():
        raise FileNotFoundError(
            f"Seed project directory not found: {seed_dir}. "
            "Extract Seed_1511C_TP700_v1.0.0.zip into seed_project/Seed_1511C_TP700/ or set TIA_SEED_DIR."
        )

    src_ap16 = find_seed_ap16(seed_dir)
    locks = detect_open_locks(seed_dir)

    wrapper_dir = dest_root / f"auto_{slug_norm}_{ts}"
    dst_project_dir = wrapper_dir / seed_dir.name
    dst_ap16 = dst_project_dir / src_ap16.name  # Strict: NEVER rename inner .ap16!

    if wrapper_dir.exists() or dst_project_dir.exists():
        raise FileExistsError(f"Destination already exists, refusing to overwrite: {wrapper_dir}")

    result: dict[str, object] = {
        "ok": True,
        "dryRun": dry_run,
        "slug": slug_norm,
        "timestamp": ts,
        "sourceDir": str(seed_dir),
        "sourceAp16": str(src_ap16),
        "wrapperDir": str(wrapper_dir),
        "destinationDir": str(dst_project_dir),
        "projectFile": str(dst_ap16),
        "projectName": src_ap16.stem,
        "warnings": [],
    }

    if locks:
        result["warnings"].append(  # type: ignore[union-attr]
            "Transient TIA lock files detected in seed directory "
            f"({', '.join(str(p.relative_to(seed_dir)) for p in locks)}). "
            "Close the seed project in TIA Portal before cloning if a file-in-use error occurs."
        )

    if dry_run:
        return result

    dest_root.mkdir(parents=True, exist_ok=True)
    wrapper_dir.mkdir(parents=True, exist_ok=False)
    try:
        shutil.copytree(seed_dir, dst_project_dir, ignore=_ignore_transient)
    except Exception:
        shutil.rmtree(wrapper_dir, ignore_errors=True)
        raise

    if not dst_ap16.is_file() or dst_ap16.stat().st_size != src_ap16.stat().st_size:
        raise RuntimeError(f"Cloned .ap16 missing or corrupted: {dst_ap16}")

    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Clone TIA Portal V16 Seed_1511C_TP700 project.")
    parser.add_argument("--slug", required=True, help="Short lowercase ASCII task slug.")
    parser.add_argument("--seed", type=Path, default=DEFAULT_SEED_DIR, help="Path to seed project directory.")
    parser.add_argument("--dest-root", type=Path, default=DEFAULT_DEST_ROOT, help="Destination root directory.")
    parser.add_argument("--timestamp", type=str, default=None, help="Optional MMDD_HHMM suffix override.")
    parser.add_argument("--dry-run", action="store_true", help="Preview paths without copying.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    args = parser.parse_args()

    try:
        res = clone_seed_project(
            slug=args.slug,
            seed_dir=args.seed,
            dest_root=args.dest_root,
            timestamp=args.timestamp,
            dry_run=args.dry_run,
        )
    except Exception as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
        else:
            print(f"[ERROR] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        tag = "[DRY-RUN]" if args.dry_run else "[CLONED]"
        print(f"{tag} Seed: {res['sourceDir']}")
        print(f"{tag} New Project File (.ap16): {res['projectFile']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
