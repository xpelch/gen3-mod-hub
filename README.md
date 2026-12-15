# gen3-mod-hub

RuneLite-style plugin hub index for `gen3-engine` content mods.

## Purpose

This repository stores **lightweight mod pointer manifests only** — never mod source code, binary assets, or ROM data.

- One manifest per mod under `mods/<mod-id>.json` pinning a Git repository URL, reviewed 40-character commit SHA, optional relative POSIX subdirectory (`subdir`), semantic version, `requires`, minimum engine version, tags, and canonical SHA-256 digest.
- CI validates every manifest against `schemas/hub-mod.v1.schema.json` and builds a deterministic `dist/index.json` consumed by `gen3-launcher` and `gen3-mod-tool`.

## Layout

```text
mods/           One JSON manifest per published mod (<mod-id>.json)
schemas/        JSON Schema for hub mod manifests (hub-mod.v1.schema.json)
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
