# Offline Submission & Catalog Handoff (`gen3-mod-hub`)

This guide documents the **offline, pointer-only** review and handoff workflow for
`xpelch/gen3-mod-hub` using the catalog at `98ff81669825245c0f2a2ccc8cb07cf7fbc56a23` and the direct-script validator fix.
It requires only Python 3.12+ and local Git on `PATH` — no network access, no
SDK download, no external repository checkout, and no package payloads inside
the catalog.

> **Governance status (important):** Technical validation does **not** constitute
> maintainer approval or release authority. At `98ff81669825245c0f2a2ccc8cb07cf7fbc56a23`,
> the baseline/withdrawal policy (#2), supported source kinds and ownership-evidence
> format (#3), and mixed-release v1 selection policy (#4) remain **provisional
> defaults awaiting explicit maintainer sign-off**. Do not treat outputs from
> synthetic fixtures as approved live catalog entries.

## Prerequisites & Isolation

1. Use committed LF bytes (`git -c core.autocrlf=false archive`) when comparing
   against frozen `dist/index.json` (`2709` bytes, SHA-256
   `b375ae71feb1724fe4f8bd1d6eebbd4fd358e8c2fa02fd65215ce15b73471bd8`).
2. Keep every **external trust input** outside the candidate repository root and
   outside `mods/`:
   - External accepted baseline catalog (`--baseline`) — v1 or v2 `gen3-mod-hub-index` JSON.
   - External approved-origins mapping (`--approved-origins`) — JSON object mapping
     each approved mod ID to `{"source_kind": "git", "repository": "https://...", "subdir": "..."}`
     (`subdir` optional; `"."` normalizes to root).
   - Independently authenticated bare Git object stores (`.git` or bare repo,
     **never** a working tree) mapped via `--source URL GIT_DIR` or
     `--submission-source URL GIT_DIR`.
3. Never commit package binaries, assets, ROMs, private caches, or working-tree
   paths into the hub repository.

## Frozen Public Submission Contract (`gen3-mod-submission` v1)

A generated technical submission (`submission.json`) is a strict JSON object
(<= 64 KiB, no duplicate keys, no nonstandard JSON numbers) containing exactly
these 8 keys:

| Field | Type / Constraint | Notes |
|---|---|---|
| `format` | `"gen3-mod-submission"` | Exact literal |
| `format_version` | `1` | Strict integer (not bool) |
| `id` | slug (`^[a-z][a-z0-9-]*$`, <= 40 chars) | Must match reviewed `mod.json`/`mod.jsonc` |
| `version` | canonical `MAJOR.MINOR.PATCH` (<= 32 ASCII bytes) | Unsigned uint64 components, no prerelease/build |
| `engine_min` | canonical `MAJOR.MINOR.PATCH` | Must match `hub-submission.json` |
| `requires` | array of `{"id": slug, "range": versionRange}` | Sorted, unique targets; exact range preserved (e.g. `>=1.0.0,<2.0.0`) |
| `required_features` | array of supported features | Sorted, unique; currently `content.format.1`, `content.format.2`, `content.format.3` |
| `sha256` | 64-char lowercase hex | Raw package tree digest; changing LF to CRLF changes the digest |

Author-supplied metadata (`hub-submission.json`) accepts **only** `engine_min`,
`requires`, and `required_features`. Any self-declared trust or locator field
(`approved`, `authors`, `commit`, `description`, `display`, `install`, `name`,
`official`, `path`, `payload`, `repository`, `runtime`, `status`, `subdir`,
`tags`, `trusted`, `verified`) is rejected with `forbidden_claim_field`.

Human catalog fields for introducing a **new** mod live in a separate reviewer
file (`--mod-metadata`): required `name`, `description`, `authors`; optional
`tags`.

## Workflow 1 — Legacy v1 Offline Check (No Author Tools Required)

Run from the repository root. Use a fresh output directory, never the published `dist/` tree.
The examples use a POSIX shell. The legacy check needs no external baseline or origin map:

```bash
mkdir -p ../out
python scripts/validate_hub.py
python -m unittest discover -s tests -v
python scripts/build_index.py --output ../out/index.json
```

Compare `../out/index.json` byte-for-byte with committed `dist/index.json`.

## Workflow 2 — Validate a Generated Submission (Standalone)

Check a generated technical claim against author metadata, an independently
reviewed Git commit/object store, and an external approved-origins file:

```bash
python scripts/check_submission.py \
  --repo-root . \
  --submission ../staging/submission.json \
  --author-input ../staging/hub-submission.json \
  --repository https://example.invalid/reviewed.git \
  --commit "${REVIEWED_COMMIT:?Set the reviewed 40-hex Git commit}" \
  --source https://example.invalid/reviewed.git ../reviewed.git \
  --approved-origins ../trusted/approved-origins.json \
  --output ../out/validated-submission.json
```

Add `--subdir <relative/posix/path>` when the mod lives under a subdirectory.
Without a reviewed origin (`--repository`/`--commit` + `--source`) the command
fails closed (`missing_reviewed_origin` / `unreviewed_origin`) and writes no
output file.

## Workflow 3 — Merge Submission into v2 History & Project Legacy v1

To incorporate a validated submission into a candidate v2 history file while
checking against an external trusted baseline (and optional explicit withdrawal
authorizations):

```bash
python scripts/check_submission.py \
  --repo-root . \
  --submission ../staging/submission.json \
  --author-input ../staging/hub-submission.json \
  --repository https://example.invalid/reviewed.git \
  --commit "${REVIEWED_COMMIT:?Set the reviewed 40-hex Git commit}" \
  --source https://example.invalid/reviewed.git ../reviewed.git \
  --v2-history ../candidate/index.v2.json \
  --baseline ../trusted/baseline.v2.json \
  --approved-origins ../trusted/approved-origins.json \
  --mod-metadata ../reviewer/new-mod-metadata.json \
  --output ../out/history-submission.json \
  --history-output ../out/candidate-index.v2.json
```

Notes:
- `--mod-metadata` is only for introducing a new mod ID not already in
  `--v2-history`.
- Omit `--approved-origins` only when every mod in the update already has an
  active origin in `--baseline` (new mods fail with `unapproved_origin` unless
  explicitly listed in `--approved-origins`).
- `--allow-withdrawal MOD@VERSION` requires `--baseline` and only authorizes
  transitioning to a `withdrawn` tombstone (never deleting an accepted release).

## Workflow 4 — Validate & Build v1 + v2 Catalogs from a Candidate `mods/` Dir

The preceding `--history-output` is a catalog, not a directory of mod manifests.
Supply the independently staged candidate manifests in `../candidate/mods` here.
Validate against an external trusted baseline and build both the legacy v1
projection and full v2 release history (diagnostics go to `stderr`, never into
catalog JSON bytes):

```bash
python scripts/validate_hub.py \
  --repo-root . \
  --mods-dir ../candidate/mods \
  --baseline ../trusted/baseline.v2.json \
  --approved-origins ../trusted/approved-origins.json

python scripts/build_index.py \
  --repo-root . \
  --mods-dir ../candidate/mods \
  --baseline ../trusted/baseline.v2.json \
  --approved-origins ../trusted/approved-origins.json \
  --output ../out/index.json \
  --v2-output ../out/index.v2.json
```

To also verify every active v2 release against local bare Git object stores
(skipping withdrawn tombstones):

```bash
python scripts/verify_source.py \
  --v2 \
  --repo-root . \
  --mods-dir ../candidate/mods \
  --baseline ../trusted/baseline.v2.json \
  --approved-origins ../trusted/approved-origins.json \
  --source https://example.invalid/reviewed.git ../reviewed.git
```

## Exit Behavior & Separate Diagnostics

- Every validation failure exits non-zero and leaves target output files
  unwritten (or refuses replacement).
- In `scripts/build_index.py`, excluded v2 releases are printed to `stderr`
  as `Legacy v1 exclusion: <mod>@<version> [<code>]: <reason>` and never
  written into `index.json` or `index.v2.json`.
- For client-compatibility checks against the frozen Lantern + Wick fixture
  without external dependencies, see `tests/test_check_submission.py` and
  `tests/test_submission_history_integration.py`.
