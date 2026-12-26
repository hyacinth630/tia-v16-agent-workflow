#!/usr/bin/env python3
"""Deliverable Safety Gate & PLC Cross-Artifact Auditor (PPTX/DOCX/PDF/HTML + spec.json).

Can run either:
1. As an AI Agent Stop Hook (reads protojson payload on stdin; fast, fail-open).
2. As a CLI pre-ship auditor:
     python scripts/check_deliverable.py --dir docs/output --all
     python scripts/check_deliverable.py --plc-spec docs/demo_spec.json --plc-build-dir build --json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
import zipfile
import zlib
from collections import defaultdict
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DELIVERABLE_EXTS = {".pptx", ".docx", ".pdf", ".html", ".zip"}
REPORT_FILENAME = ".deliverable_export_report.json"

DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": True,
    "recent_window_seconds": 600,
    "max_scan_depth": 3,
    "placeholders": [
        "你的姓名",
        "你的名字",
        "X班",
        "XX班",
        "待填姓名",
        "待填学号",
        "请填写姓名",
        "请填写学号",
        "YOUR_NAME",
        "TODO_NAME",
    ],
    "forbidden_names": [],
    "ignore_dirs": [
        ".git",
        ".github",
        ".agents",
        ".claude",
        ".cursor",
        "_old_drafts",
        "_rendered_frames",
        "node_modules",
        "build",
        "templates",
        "seed_project",
        "tia_projects",
    ],
    "opt_out_keywords": ["留空", "待填模板", "空白模板", "保留占位符"],
}


def load_gate_config(extra_roots: list[Path] | None = None) -> dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    candidates: list[Path] = [REPO_ROOT / "deliverable_gate.json"]
    if extra_roots:
        for root in extra_roots:
            candidates.append(root / "deliverable_gate.json")
    for path in candidates:
        if path.is_file():
            try:
                user_cfg = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(user_cfg, dict):
                    cfg.update(user_cfg)
            except Exception:
                pass
    return cfg


def normalize_stem(stem: str) -> str:
    cleaned = re.sub(r"[\s+_\-()（）\[\]【】]+", "", stem).lower()
    return re.sub(r"(v\d+|rev\d+|final|draft|副本|修改版)$", "", cleaned)


def extract_zip_xml_text(file_path: Path, member_prefix: str, tag_suffix: str) -> str:
    texts: list[str] = []
    try:
        with zipfile.ZipFile(file_path, "r") as zf:
            for name in zf.namelist():
                if not (name.startswith(member_prefix) and name.endswith(".xml")):
                    continue
                try:
                    root = ET.fromstring(zf.read(name))
                    for elem in root.iter():
                        if elem.tag.endswith(tag_suffix) and elem.text:
                            texts.append(elem.text)
                except Exception:
                    continue
    except Exception:
        return ""
    return "\n".join(texts)


def extract_html_visible_text(file_path: Path) -> str:
    try:
        if file_path.stat().st_size > 12 * 1024 * 1024:
            return ""
        raw = file_path.read_text(encoding="utf-8", errors="ignore")
        raw = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", raw)
        return re.sub(r"(?s)<[^>]+>", " ", raw)
    except Exception:
        return ""


def _extract_pdf_text_stdlib(raw: bytes) -> str:
    chunks: list[str] = []

    def _scan_blob(blob: bytes) -> None:
        for hm in re.findall(rb"<(FEFF[0-9A-Fa-f]{4,})>", blob):
            try:
                chunks.append(bytes.fromhex(hm.decode("ascii")).decode("utf-16"))
            except Exception:
                pass
        for sm in re.findall(rb"\(([^()\\]{2,200})\)", blob):
            try:
                if sm.startswith(b"\xfe\xff"):
                    chunks.append(sm.decode("utf-16"))
                else:
                    txt = sm.decode("utf-8", errors="ignore")
                    if txt.strip():
                        chunks.append(txt)
            except Exception:
                pass

    _scan_blob(raw)
    for stream in re.findall(rb"stream\r?\n(.*?)\r?\nendstream", raw, flags=re.S):
        try:
            _scan_blob(zlib.decompress(stream))
        except Exception:
            continue
    return "\n".join(chunks)


def extract_pdf_text(file_path: Path, max_pages: int = 60) -> str:
    try:
        if file_path.stat().st_size > 25 * 1024 * 1024:
            return ""
    except OSError:
        return ""
    try:
        from pypdf import PdfReader  # type: ignore

        reader = PdfReader(str(file_path))
        parts: list[str] = []
        meta = reader.metadata
        if meta:
            for key in ("/Title", "/Author", "/Subject"):
                val = meta.get(key)
                if val:
                    parts.append(str(val))
        for page in reader.pages[:max_pages]:
            try:
                txt = page.extract_text() or ""
                if txt:
                    parts.append(txt)
            except Exception:
                continue
        return "\n".join(parts)
    except Exception:
        pass
    try:
        return _extract_pdf_text_stdlib(file_path.read_bytes())
    except Exception:
        return ""


def find_keyword_hits(text: str, keywords: list[str]) -> list[str]:
    if not text or not keywords:
        return []
    lower = text.lower()
    return [kw for kw in keywords if kw and kw.lower() in lower]


def iter_candidate_files(
    roots: list[Path],
    ignore_dirs: set[str],
    max_depth: int,
    recent_seconds: float | None,
) -> tuple[list[Path], list[Path]]:
    now = time.time()
    seen: set[Path] = set()
    deliverables: list[Path] = []
    reports: list[Path] = []
    for root in roots:
        if not root.is_dir():
            continue
        root_resolved = root.resolve()
        root_parts = len(root_resolved.parts)
        for dirpath, dirnames, filenames in os.walk(root_resolved):
            cur = Path(dirpath)
            depth = len(cur.parts) - root_parts
            dirnames[:] = [
                d for d in dirnames if d not in ignore_dirs and not d.startswith(".venv") and depth < max_depth
            ]
            for fn in filenames:
                fp = cur / fn
                if fp in seen:
                    continue
                seen.add(fp)
                try:
                    mtime = fp.stat().st_mtime
                except OSError:
                    continue
                if recent_seconds is not None and (now - mtime) > recent_seconds:
                    continue
                if fn == REPORT_FILENAME:
                    reports.append(fp)
                elif fp.suffix.lower() in DELIVERABLE_EXTS:
                    deliverables.append(fp)
    return deliverables, reports


def audit_directories(
    roots: list[Path],
    cfg: dict[str, Any],
    recent_seconds: float | None,
    skip_placeholders: bool = False,
) -> list[str]:
    issues: list[str] = []
    ignore_dirs = set(cfg.get("ignore_dirs") or [])
    max_depth = int(cfg.get("max_scan_depth", 3))
    placeholders = [] if skip_placeholders else list(cfg.get("placeholders") or [])
    forbidden = list(cfg.get("forbidden_names") or [])

    deliverables, reports = iter_candidate_files(roots, ignore_dirs, max_depth, recent_seconds)

    for rpt in reports:
        try:
            data = json.loads(rpt.read_text(encoding="utf-8"))
        except Exception:
            continue
        if data.get("broken_slides"):
            issues.append(f"Export report {rpt.name} detected broken images: {data['broken_slides']}")
        if data.get("overflow_slides"):
            issues.append(f"Export report {rpt.name} detected overflow slides: {data['overflow_slides']}")

    grouped_stems: dict[tuple[Path, str, str], list[Path]] = defaultdict(list)
    for fp in deliverables:
        name_ph = find_keyword_hits(fp.name, placeholders)
        name_fb = find_keyword_hits(fp.name, forbidden)
        if name_ph:
            issues.append(f"Filename contains unreplaced placeholder {name_ph}: {fp}")
        if name_fb:
            issues.append(f"Filename contains forbidden name {name_fb}: {fp}")

        ext = fp.suffix.lower()
        body_text = ""
        if ext == ".pptx":
            body_text = extract_zip_xml_text(fp, "ppt/slides/slide", "}t")
            body_text += "\n" + extract_zip_xml_text(fp, "ppt/notesSlides/notesSlide", "}t")
        elif ext == ".docx":
            body_text = extract_zip_xml_text(fp, "word/document", "}t")
            body_text += "\n" + extract_zip_xml_text(fp, "word/header", "}t")
            body_text += "\n" + extract_zip_xml_text(fp, "word/footer", "}t")
        elif ext == ".html":
            body_text = extract_html_visible_text(fp)
        elif ext == ".pdf":
            body_text = extract_pdf_text(fp)

        if body_text:
            body_ph = find_keyword_hits(body_text, placeholders)
            body_fb = find_keyword_hits(body_text, forbidden)
            if body_ph:
                issues.append(f"File body contains unreplaced placeholder {body_ph}: {fp}")
            if body_fb:
                issues.append(f"File body contains forbidden name {body_fb}: {fp}")

        if ext in {".pptx", ".docx"}:
            grouped_stems[(fp.parent, ext, normalize_stem(fp.stem))].append(fp)

    for (parent, ext, _norm), paths in grouped_stems.items():
        if len(paths) >= 2:
            names = ", ".join(p.name for p in sorted(paths))
            issues.append(f"Near-duplicate {ext} drafts in {parent}: {names}")

    return issues


def audit_plc_spec_consistency(spec_path: Path, build_dir: Path | None = None) -> list[str]:
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from tia_core.spec import ProjectSpec, audit_cross_consistency

    spec = ProjectSpec.load(spec_path)
    bdir = build_dir or (REPO_ROOT / "build")
    slug = spec.slug

    def _pick(*candidates: Path) -> Path | None:
        for c in candidates:
            if c.is_file():
                return c
        return None

    report = audit_cross_consistency(
        spec,
        plc_tags_xml=_pick(bdir / f"PLC_Tags_{slug}.xml"),
        hmi_tags_xml=_pick(bdir / f"HMI_Tags_{slug}.xml"),
        iec_scl=_pick(bdir / f"route_a_iec_dbs_{slug}.scl"),
        lad_xml=_pick(bdir / f"Main_{slug}.xml", bdir / "Main.xml") if spec.build_mode == "route_a" else _pick(bdir / f"{spec.fb_name}.xml"),
        hmi_screen_xml=_pick(bdir / f"HMI_Screen_{slug}.xml"),
        spec_md=_pick(spec_path.with_suffix(".md")),
    )
    return [f"[PLC SSOT] {err['artifact']}::{err['code']} -> {err['detail']}" for err in report.get("errors", [])]


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="Deliverable Safety Gate & PLC Cross-Artifact Auditor")
    parser.add_argument("--dir", default="", help="Scan directory for deliverable hygiene issues")
    parser.add_argument("--all", action="store_true", help="Ignore 10-minute recent window")
    parser.add_argument("--plc-spec", default="", help="Cross-audit artifacts against docs/<slug>_spec.json")
    parser.add_argument("--plc-build-dir", default="", help="Optional build/ directory paired with --plc-spec")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args(argv)

    issues: list[str] = []
    label = ""
    if args.dir:
        target = Path(args.dir).resolve()
        label = str(target)
        cfg = load_gate_config([target])
        recent = None if args.all else float(cfg.get("recent_window_seconds", 600))
        issues.extend(audit_directories([target], cfg, recent_seconds=recent))
    if args.plc_spec:
        sp = Path(args.plc_spec).resolve()
        label = label or str(sp)
        bdir = Path(args.plc_build_dir).resolve() if args.plc_build_dir else None
        issues.extend(audit_plc_spec_consistency(sp, bdir))

    if args.json:
        print(json.dumps({"target": label, "ok": len(issues) == 0, "issues": issues}, ensure_ascii=False, indent=2))
    else:
        print(f"[{'PASS' if not issues else 'FAIL'}] {label} (issues={len(issues)})")
        for idx, item in enumerate(issues, 1):
            print(f"  {idx}. {item}")
    return 0 if not issues else 2


if __name__ == "__main__":
    raise SystemExit(main())
