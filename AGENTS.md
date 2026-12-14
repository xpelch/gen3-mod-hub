# gen3-mod-hub — Agent Instructions

- Language: English in code, manifests, commits, and PRs.
- Commits: Conventional Commits (`feat:`, `fix:`, `chore:`, `docs:`).
- Policy: Store only lightweight JSON manifests, schemas, and index/validation scripts. Never commit mod binaries, PNG/OGG/WAV assets, ROMs, or private caches.
- Every mod entry under `mods/<mod-id>.json` must pin an explicit Git commit SHA and canonical content digest (`sha256`).
