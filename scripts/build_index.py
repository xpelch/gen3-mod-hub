from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.validate_hub import (
    SCHEMA_VERSION,
    HubManifest,
    ValidationResult,
    validate_repository,
)


INDEX_FORMAT = "gen3-mod-hub-index"


def render_index_json(manifests: tuple[HubManifest, ...]) -> str:
    sorted_manifests = sorted(manifests, key=lambda manifest: manifest.mod_id)
    payload = {
        "format": INDEX_FORMAT,
        "format_version": SCHEMA_VERSION,
        "mods": [manifest.to_index_dict() for manifest in sorted_manifests],
    }
    return json.dumps(payload, indent=2, ensure_ascii=True) + "\n"


def build_index(
    repo_root: Path,
    output_path: Path,
    mods_dir: Path | None = None,
) -> ValidationResult:
    result = validate_repository(repo_root, mods_dir)
    if not result.is_valid:
        return result

    rendered = render_index_json(result.manifests)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(rendered)
    return result


def _parse_args(argv: list[str]) -> argparse.Namespace:
    default_root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description="Build deterministic dist/index.json for gen3-mod-hub.")
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=default_root,
        help="Repository root directory (defaults to parent of scripts/).",
    )
    parser.add_argument(
        "--mods-dir",
        type=Path,
        default=None,
        help="Optional override path to the mods/ directory.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Output JSON path (defaults to <repo-root>/dist/index.json).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    output_path = args.output or (args.repo_root.resolve() / "dist" / "index.json")
    result = build_index(args.repo_root, output_path, args.mods_dir)
    if not result.is_valid:
        for error in result.errors:
            print(error.format_line(), file=sys.stderr)
        print(
            f"Index build aborted: {len(result.errors)} validation error(s).",
            file=sys.stderr,
        )
        return 1

    print(f"Built {output_path} with {len(result.manifests)} mod(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
