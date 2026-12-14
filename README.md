# gen3-mod-hub

RuneLite-style plugin hub index for `gen3-engine` content mods.

## Purpose

This repository stores **lightweight mod pointer manifests only** — never mod source code, binary assets, or ROM data.

- One manifest per mod under `mods/<mod-id>.json` pinning a Git repository URL, reviewed commit SHA, optional subdirectory (`subdir`), version, `requires`, minimum engine version, tags, and canonical SHA-256 digest.
- CI validates every manifest against the pinned commit using `gen3-mod-tool check` and builds a static `index.json` consumed by `gen3-launcher` and `gen3-mod-tool hub`.

## Layout

```text
mods/           One JSON manifest per published mod (<mod-id>.json)
scripts/        Index builder and validation scripts
```
