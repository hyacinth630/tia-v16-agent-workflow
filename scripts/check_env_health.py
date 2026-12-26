#!/usr/bin/env python3
"""Portable TIA Portal V16 Toolchain & Golden Template Health Check."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.setup import probe_environment  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="TIA Portal V16 toolchain health check")
    parser.add_argument("--require-online", action="store_true", help="Exit non-zero unless full online TIA V16 stack is ready")
    parser.add_argument("--tia-root", default="", help="Optional override for TIA Portal V16 install path")
    parser.add_argument("--json", action="store_true", help="Print machine-readable JSON")
    args = parser.parse_args(argv)

    status = probe_environment(args.tia_root)
    status["timestamp"] = datetime.now().isoformat(timespec="seconds")
    healthy = status["online_tia_ready"] if args.require_online else status["offline_ready"]
    status["healthy"] = healthy

    if args.json:
        print(json.dumps(status, ensure_ascii=False, indent=2))
    else:
        badge = "HEALTHY" if healthy else "NEEDS_ATTENTION"
        print(f"[{badge}] offline_ready={status['offline_ready']} online_tia_ready={status['online_tia_ready']}")
        print(f"  Templates: {status['templates']['present']}/{status['templates']['expected']}")
        for p in status["packages"]:
            print(f"  Python {p['name']}: {'OK ' + p['version'] if p['ok'] else 'MISSING'}")
        if status["next_steps"]:
            print("  Remaining steps:")
            for s in status["next_steps"]:
                print(f"    - {s}")
    return 0 if healthy else 1


if __name__ == "__main__":
    raise SystemExit(main())
