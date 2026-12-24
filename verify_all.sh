#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$REPO_ROOT"

SELECTED_SUITE=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --suite)
      if [[ $# -lt 2 || -z "${2:-}" ]]; then
        echo "Error: --suite requires a suite name." >&2
        exit 1
      fi
      SELECTED_SUITE="$2"
      shift 2
      ;;
    -h|--help)
      echo "Usage: $0 [--suite <name>]"
      exit 0
      ;;
    *)
      echo "Usage: $0 [--suite <name>]" >&2
      exit 1
      ;;
  esac
done

python3 - "$REPO_ROOT" "$SELECTED_SUITE" <<'PYEOF'
import json
from pathlib import Path
import subprocess
import sys

repo_root = Path(sys.argv[1])
selected = sys.argv[2]
cfg_path = repo_root / ".agents" / "delivery.json"

if not cfg_path.is_file():
    print(f"Error: missing {cfg_path}", file=sys.stderr)
    sys.exit(1)

try:
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
except Exception as exc:
    print(f"Error: invalid JSON in {cfg_path}: {exc}", file=sys.stderr)
    sys.exit(1)

suites = cfg.get("suites")
if not isinstance(suites, list):
    print(f"Error: 'suites' must be a list in {cfg_path}", file=sys.stderr)
    sys.exit(1)

if not suites:
    print(
        f"Error: no suites configured in {cfg_path}. "
        "Add test or check commands before running verify_all.sh.",
        file=sys.stderr,
    )
    sys.exit(1)

if selected:
    to_run = [s for s in suites if isinstance(s, dict) and s.get("name") == selected]
    if not to_run:
        available = ", ".join(str(s.get("name", "?")) for s in suites if isinstance(s, dict))
        print(f"Error: unknown suite '{selected}'. Available: {available}", file=sys.stderr)
        sys.exit(1)
else:
    to_run = suites

print("==================================================")
print(f"[verify_all] Running {len(to_run)} suite(s) from .agents/delivery.json")
print("==================================================")

for idx, suite in enumerate(to_run, start=1):
    if not isinstance(suite, dict):
        print(f"Error: invalid suite entry at index {idx - 1}", file=sys.stderr)
        sys.exit(1)
    name = str(suite.get("name") or f"suite-{idx}")
    cmd = suite.get("command")
    if not isinstance(cmd, str) or not cmd.strip():
        print(f"Error: suite '{name}' is missing a non-empty 'command'", file=sys.stderr)
        sys.exit(1)
    print(f"\n[{idx}/{len(to_run)}] Suite '{name}': {cmd}")
    proc = subprocess.run(cmd, cwd=str(repo_root), shell=True)
    if proc.returncode != 0:
        print(f"\n[verify_all] Suite '{name}' failed with exit code {proc.returncode}.", file=sys.stderr)
        sys.exit(proc.returncode)

print("\n==================================================")
print("[verify_all] All selected verification suites passed!")
print("==================================================")
PYEOF
