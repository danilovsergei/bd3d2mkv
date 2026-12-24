# Project Context

- **Repository:** `bd3d2mkv`
- **Default branch:** `main`
- **Subprojects:**
  - `csrc/`: C11 M2TS MVC pair interleaver (`bin/m2ts_mvc_pipe`).
  - `src/bd3d2mkv/`: Pure-Python MPLS 3D parser, ISO mounter, and `ffmpeg` pipeline CLI.
  - `tests/c/`: C unit/integration tests compiled with ASan + UBSan.
  - `tests/`: Python `unittest` suite checked with `mypy --strict`.

## Delivery & Verification

- Single source of truth: `.agents/delivery.json` (`suites`, `artifact_checks`, `high_risk_path_regexes`).
- Run full verification locally with `./verify_all.sh` (or `./verify_all.sh --suite <name>`).
- One-time setup after cloning: `git config core.hooksPath .githooks`.

## Artifact Rebuilds

- `m2ts_mvc_pipe`: `make` (builds `bin/m2ts_mvc_pipe`).
- `edge264mvc_test`: `make decoder` (clones and builds pinned `edge264-mvc` into `third_party/edge264-mvc`).
