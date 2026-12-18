# gen3-mod-hub

RuneLite-style plugin hub index for `gen3-engine` content mods.

## Purpose

This repository stores **lightweight mod pointer manifests only** — never mod source code, binary assets, or ROM data.

- One manifest per mod under `mods/<mod-id>.json` pinning a Git repository URL, reviewed 40-character commit SHA, optional relative POSIX subdirectory (`subdir`), semantic version, `requires`, minimum engine version, tags, and canonical SHA-256 digest.
- CI validates every manifest against `schemas/hub-mod.v1.schema.json` and builds a deterministic `dist/index.json` consumed by `gen3-launcher` and `gen3-mod-tool`.

## Layout

```text
mods/           One JSON manifest per published mod (<mod-id>.json)
schemas/        JSON Schema for hub mod manifests (hub-mod.v1/v2.schema.json) and provisional nested pack choices (hub-pack-choices.v1.schema.json)
scripts/        Manifest validator (validate_hub.py) and index builder (build_index.py)
tests/          Unit tests for validation, cycle detection, and deterministic builds
```

## Local Checks

```bash
python scripts/validate_hub.py
python -m unittest discover -s tests -v
python scripts/build_index.py
```

Enable the local pre-commit hook:

```bash
git config core.hooksPath .githooks
```

## Verify a release against reviewed Git objects

`validate_hub.py` and `build_index.py` check the catalog offline. A successful
build or CI artifact **does not approve a release** or prove that the pointers
match their sources. Before publishing, run the trusted verifier with Git on
`PATH` and a separate output path:

```bash
python scripts/verify_source.py \
  --source https://example.invalid/reviewed.git ../reviewed.git \
  --output ../candidate/index.json
```

Repeat `--source URL GIT_DIR` once per distinct `repository` URL (exact match).
The reviewer supplies and authenticates each local object store independently
of the submission. Use a bare Git directory or the `.git` directory containing
`objects`, **not** a working tree. The pinned objects must already be available.
The command never fetches, checks out files, applies filters or runs package code.

After the normal structure checks it reads regular blobs at each full commit
and `subdir` (omitted or `.` means the root). Exactly one of `mod.json` and
`mod.jsonc` must declare matching `mod.id`, `mod.version` and direct
`mod.requires` in the listed order (omitted means `[]`). This release check
follows the SDK's `TRAINER_MODS_V1.md` authoring contract for `gen3-content-mod`
versions 1, 2 and 3. These are **source** versions, distinct from catalog v1.
Unknown versions fail closed. The root document is limited to 4 MiB and 32
levels of nesting. A tree is limited to 4,096 files and 64 MiB of raw content;
the verifier also bounds the raw Git listing to 4 MiB. Even 4,096 entries
with the maximum SDK-relative path of 256 bytes and 54 bytes of framing
per file fit in that budget.

The SDK `hub hash` covers the entire
subtree, including non-JSON files, using raw Git bytes rather than checkout
line endings. This verifies the claims, not gameplay or package safety.

Only a successful run replaces the output with the same pointer-only v1 bytes
as the local builder. On failure, do not publish a previous file left there.
On POSIX, use a readable output directory on a filesystem that supports directory
`flock`. The verifier locks that directory while preserving access permissions and
replacing the index. Concurrent verifier writes there fail without replacing the
output; retry once the first publisher finishes. This advisory lock does not
coordinate other writers. Serialize publication externally on Windows.
The tests use temporary synthetic Git objects and fixed SDK hash vectors;
they need Git but no network, SDK installation or live content repository.

## Offline v2 & Submission Handoff

For offline v2 history validation (`--baseline`, `--allow-withdrawal`), external approved origins (`--approved-origins`), legacy v1 projection exclusions, and generated submission review (`scripts/check_submission.py`), see [docs/offline-handoff.md](docs/offline-handoff.md).

For v2 reviews, supply the last accepted catalog independently of the candidate and an external, explicitly reviewed Git origin map. History is not a substitute for approval. Legacy v1-only validation is unchanged.

## Provisional Nested Pack Choices Schema

`schemas/hub-pack-choices.v1.schema.json` provides the structural JSON Schema (Draft 2020-12) for the provisional `gen3-mod-hub-advisory-pack-choices` v1 contract enforced by `scripts/check_pack_choices.py`:

- Root validates accepted history and advisory catalog documents (`parse_accepted_choices_history`).
- `#/$defs/advisoryCatalogOutput` and `#/$defs/acceptedHistoryOutput` describe the advisory and history output envelopes (`"provisional": true`).
- `#/$defs/candidatePackArray` validates the candidate `--pack-choices` input array.
- `x-semantic-constraints` maps graph, authority, byte-length, profile-lock projection, and history-immutability invariants to the enforcing functions, error codes, and synthetic test fixtures. `error_codes` enumerates the checker diagnostics for a constraint. `tested_codes` is the subset named directly in the cited test methods; the remaining codes are not claimed as individually tested. Forwarded `flat_default_*` errors belong to the separate flat pack validator.

This schema is structural documentation and drift-checked by `tests/test_pack_choices_schema.py`. It does not approve releases, add runtime dependencies, change trust boundaries, or modify `dist/index.json`.
