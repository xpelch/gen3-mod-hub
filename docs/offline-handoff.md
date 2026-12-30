# Offline Submission & Catalog Handoff (`gen3-mod-hub`)

This guide documents the **offline, pointer-only** review and handoff workflow for
`xpelch/gen3-mod-hub` with explicit external origin approval for v2. Run the
validator as `python scripts/validate_hub.py` or `python -m scripts.validate_hub`
from the repository root.
It requires only Python 3.12+ and local Git on `PATH` — no network access, no
SDK download, no external repository checkout, and no package payloads inside
the catalog.

## Maintainer decisions for reviews (#2–5)

1. Compare updates to the last accepted catalog, exported independently of the
   candidate. Use the full accepted v2 history once available. A v1 projection
   can seed the first migration but cannot recover hidden or withdrawn releases.
2. Authorize withdrawals individually with `--allow-withdrawal MOD@VERSION`.
   Retain the ID, version, digest and withdrawal reason, without live locators.
   A withdrawn version cannot be reactivated. Example: withdraw Lantern 1.0.0
   and keep 1.1.0 active. This example does not grant withdrawal authority.
3. Only `git` origins are supported: canonical HTTPS repository, full 40-hex
   commit and optional relative POSIX subdirectory. Require a separate,
   reviewer-controlled origin map for v2. Never generate approval from a
   proposal or accepted history. The synthetic Lantern and Compass examples
   in `tests/test_release_origins.py` demonstrate independent origin checks;
   they are not live approvals. Offline clients may use verified retained bytes.
4. For v1, select the highest compatible active release with a compatible
   dependency closure. If 2.0.0 cannot be represented but 1.10.0 can, publish
   1.10.0 under its real version. If none qualifies, omit the mod. Preserve v2.
5. Accept the Lantern/Wick technical contract below. Verify the exact Wick
   range `>=1.0.0,<2.0.0` and `content.format.3` for the Lantern example.
   Verification does not confer ownership, permissions or publication authority.

## Prerequisites & Isolation

1. Use committed LF bytes (`git -c core.autocrlf=false archive`) when comparing
   against frozen `dist/index.json` (`11415` bytes, SHA-256
   `7e2f98a440f413b731561517c0bf87f18947b63f196f94a1a5ba43d2c8069eae`).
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

## Workflow 3 — Merge Submission into v2 History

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
- `--approved-origins` is mandatory for v2 history, including updates to
  existing mod IDs. A standalone technical check is not an approved listing.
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
