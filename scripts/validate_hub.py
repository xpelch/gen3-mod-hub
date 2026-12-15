from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlparse

SCHEMA_VERSION = 1
MAX_ID_LENGTH = 40
MAX_NAME_LENGTH = 120
MAX_DESCRIPTION_LENGTH = 1000
MAX_AUTHOR_LENGTH = 80
MAX_AUTHORS = 16
MAX_REQUIRES = 32
MAX_TAGS = 16
MAX_TAG_LENGTH = 32
MAX_SUBDIR_LENGTH = 200

SLUG_PATTERN = re.compile(r"^[a-z][a-z0-9-]*$")
SEMVER_PATTERN = re.compile(
    r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)
COMMIT_SHA_PATTERN = re.compile(r"^[0-9a-f]{40}$")
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
SUBDIR_SEGMENT_PATTERN = re.compile(r"^[A-Za-z0-9._-]+$")

RESERVED_MOD_IDS = frozenset({"pokemon", "engine", "gen3", "ember"})

REQUIRED_KEYS = frozenset(
    {
        "schema_version",
        "id",
        "version",
        "name",
        "description",
        "authors",
        "repository",
        "commit",
        "requires",
        "engine_min",
        "tags",
        "sha256",
    }
)
OPTIONAL_KEYS = frozenset({"$schema", "subdir"})
ALLOWED_KEYS = REQUIRED_KEYS | OPTIONAL_KEYS

IGNORED_REPO_DIRS = frozenset({".git", "dist", ".cache", "__pycache__", "sdk"})
FORBIDDEN_ASSET_EXTENSIONS = frozenset(
    {
        ".gba",
        ".sav",
        ".rom",
        ".bin",
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
        ".bmp",
        ".gif",
        ".ogg",
        ".wav",
        ".mp3",
        ".flac",
        ".exe",
        ".dll",
        ".so",
        ".dylib",
        ".zip",
        ".7z",
        ".tar",
        ".gz",
        ".tmj",
        ".tsj",
    }
)


@dataclass(frozen=True, slots=True)
class ValidationError:
    path: str
    code: str
    message: str

    def format_line(self) -> str:
        return f"{self.path} [{self.code}]: {self.message}"


@dataclass(frozen=True, slots=True)
class HubManifest:
    schema_version: int
    mod_id: str
    version: str
    name: str
    description: str
    authors: tuple[str, ...]
    repository: str
    commit: str
    subdir: str | None
    requires: tuple[str, ...]
    engine_min: str
    tags: tuple[str, ...]
    sha256: str

    def to_index_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "schema_version": self.schema_version,
            "id": self.mod_id,
            "version": self.version,
            "name": self.name,
            "description": self.description,
            "authors": list(self.authors),
            "repository": self.repository,
            "commit": self.commit,
        }
        if self.subdir is not None:
            payload["subdir"] = self.subdir
        payload["requires"] = list(self.requires)
        payload["engine_min"] = self.engine_min
        payload["tags"] = list(self.tags)
        payload["sha256"] = self.sha256
        return payload


@dataclass(frozen=True, slots=True)
class ValidationResult:
    manifests: tuple[HubManifest, ...]
    errors: tuple[ValidationError, ...]

    @property
    def is_valid(self) -> bool:
        return len(self.errors) == 0


def _is_strict_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_non_empty_text(
    value: object,
    field_name: str,
    max_length: int,
    rel_path: str,
    errors: list[ValidationError],
) -> str | None:
    if not isinstance(value, str):
        errors.append(ValidationError(rel_path, "invalid_type", f"'{field_name}' must be a string"))
        return None
    if len(value.strip()) == 0:
        errors.append(
            ValidationError(rel_path, "empty_value", f"'{field_name}' must not be empty")
        )
        return None
    if len(value) > max_length:
        errors.append(
            ValidationError(
                rel_path,
                "value_too_long",
                f"'{field_name}' exceeds maximum length of {max_length}",
            )
        )
        return None
    return value


def _validate_repository_url(
    value: object,
    rel_path: str,
    errors: list[ValidationError],
) -> str | None:
    if not isinstance(value, str) or len(value) == 0:
        errors.append(
            ValidationError(rel_path, "invalid_repository", "'repository' must be an HTTPS URL")
        )
        return None
    if any(character.isspace() for character in value):
        errors.append(
            ValidationError(
                rel_path, "invalid_repository", "'repository' must not contain whitespace"
            )
        )
        return None
    parsed = urlparse(value)
    has_valid_host = bool(parsed.hostname) and parsed.username is None and parsed.password is None
    has_valid_path = len(parsed.path.strip("/")) > 0
    if parsed.scheme != "https" or not has_valid_host or not has_valid_path:
        errors.append(
            ValidationError(
                rel_path,
                "invalid_repository",
                "'repository' must be a valid HTTPS Git URL without credentials",
            )
        )
        return None
    return value


def _validate_subdir(
    value: object,
    rel_path: str,
    errors: list[ValidationError],
) -> str | None:
    if not isinstance(value, str) or len(value) == 0:
        errors.append(
            ValidationError(
                rel_path, "invalid_subdir", "'subdir' must be a non-empty relative POSIX path"
            )
        )
        return None
    if len(value) > MAX_SUBDIR_LENGTH:
        errors.append(
            ValidationError(
                rel_path,
                "invalid_subdir",
                f"'subdir' exceeds maximum length of {MAX_SUBDIR_LENGTH}",
            )
        )
        return None
    if value == ".":
        return value
    if "\\" in value or ":" in value or value.startswith("/") or value.endswith("/"):
        errors.append(
            ValidationError(
                rel_path,
                "invalid_subdir",
                "'subdir' must be a relative POSIX path without drive letters or edge slashes",
            )
        )
        return None
    segments = value.split("/")
    for segment in segments:
        if segment in ("", ".", "..") or SUBDIR_SEGMENT_PATTERN.fullmatch(segment) is None:
            errors.append(
                ValidationError(
                    rel_path,
                    "invalid_subdir",
                    f"'subdir' contains disallowed path segment {segment!r}",
                )
            )
            return None
    return value


def _validate_slug_list(
    value: object,
    field_name: str,
    max_items: int,
    max_length: int,
    rel_path: str,
    errors: list[ValidationError],
) -> tuple[str, ...] | None:
    if not isinstance(value, list):
        errors.append(
            ValidationError(rel_path, "invalid_type", f"'{field_name}' must be an array")
        )
        return None
    if len(value) > max_items:
        errors.append(
            ValidationError(
                rel_path,
                "too_many_items",
                f"'{field_name}' may contain at most {max_items} items",
            )
        )
        return None

    seen: set[str] = set()
    validated: list[str] = []
    for item in value:
        if (
            not isinstance(item, str)
            or len(item) > max_length
            or SLUG_PATTERN.fullmatch(item) is None
        ):
            errors.append(
                ValidationError(
                    rel_path,
                    "invalid_slug",
                    f"'{field_name}' entry {item!r} is not a valid lowercase slug",
                )
            )
            continue
        if item in seen:
            errors.append(
                ValidationError(
                    rel_path,
                    "duplicate_entry",
                    f"'{field_name}' contains duplicate entry {item!r}",
                )
            )
            continue
        seen.add(item)
        validated.append(item)
    return tuple(validated)


def _validate_authors(
    value: object,
    rel_path: str,
    errors: list[ValidationError],
) -> tuple[str, ...] | None:
    if not isinstance(value, list) or len(value) == 0:
        errors.append(
            ValidationError(rel_path, "invalid_authors", "'authors' must be a non-empty array")
        )
        return None
    if len(value) > MAX_AUTHORS:
        errors.append(
            ValidationError(
                rel_path,
                "too_many_items",
                f"'authors' may contain at most {MAX_AUTHORS} entries",
            )
        )
        return None

    seen: set[str] = set()
    authors: list[str] = []
    for item in value:
        if not isinstance(item, str) or len(item.strip()) == 0 or len(item) > MAX_AUTHOR_LENGTH:
            errors.append(
                ValidationError(
                    rel_path,
                    "invalid_authors",
                    f"'authors' entry {item!r} must be a non-empty string (<= {MAX_AUTHOR_LENGTH} chars)",
                )
            )
            continue
        if item in seen:
            errors.append(
                ValidationError(
                    rel_path,
                    "duplicate_entry",
                    f"'authors' contains duplicate entry {item!r}",
                )
            )
            continue
        seen.add(item)
        authors.append(item)
    return tuple(authors)


def _validate_manifest_keys(
    raw_object: dict[str, object],
    rel_path: str,
    errors: list[ValidationError],
) -> None:
    missing_keys = sorted(REQUIRED_KEYS - raw_object.keys())
    for key in missing_keys:
        errors.append(ValidationError(rel_path, "missing_field", f"missing required field '{key}'"))

    unknown_keys = sorted(raw_object.keys() - ALLOWED_KEYS)
    for key in unknown_keys:
        errors.append(ValidationError(rel_path, "unknown_field", f"unexpected field '{key}'"))


def validate_manifest_file(
    manifest_path: Path,
    repo_root: Path,
) -> tuple[HubManifest | None, list[ValidationError]]:
    rel_path = (
        manifest_path.relative_to(repo_root).as_posix()
        if manifest_path.is_relative_to(repo_root)
        else manifest_path.name
    )
    errors: list[ValidationError] = []

    try:
        with manifest_path.open("r", encoding="utf-8") as handle:
            parsed: object = json.load(handle)
    except (OSError, json.JSONDecodeError) as error:
        return None, [ValidationError(rel_path, "invalid_json", f"failed to parse JSON: {error}")]

    if not isinstance(parsed, dict):
        return None, [ValidationError(rel_path, "invalid_root", "manifest root must be an object")]

    _validate_manifest_keys(parsed, rel_path, errors)

    if "$schema" in parsed and (
        not isinstance(parsed["$schema"], str) or len(parsed["$schema"].strip()) == 0
    ):
        errors.append(ValidationError(rel_path, "invalid_schema_ref", "'$schema' must be non-empty"))

    schema_version = parsed.get("schema_version")
    if not _is_strict_int(schema_version) or schema_version != SCHEMA_VERSION:
        errors.append(
            ValidationError(
                rel_path,
                "invalid_schema_version",
                f"'schema_version' must be integer {SCHEMA_VERSION}",
            )
        )

    mod_id = parsed.get("id")
    if (
        not isinstance(mod_id, str)
        or len(mod_id) > MAX_ID_LENGTH
        or SLUG_PATTERN.fullmatch(mod_id) is None
    ):
        errors.append(
            ValidationError(
                rel_path,
                "invalid_id",
                "'id' must be a lowercase slug matching ^[a-z][a-z0-9-]*$ (<= 40 chars)",
            )
        )
        valid_mod_id: str | None = None
    else:
        valid_mod_id = mod_id
        if mod_id in RESERVED_MOD_IDS:
            errors.append(
                ValidationError(rel_path, "reserved_id", f"'{mod_id}' is a reserved namespace")
            )
        if manifest_path.stem != mod_id:
            errors.append(
                ValidationError(
                    rel_path,
                    "filename_mismatch",
                    f"manifest filename '{manifest_path.name}' must match id '{mod_id}.json'",
                )
            )

    version = parsed.get("version")
    if not isinstance(version, str) or SEMVER_PATTERN.fullmatch(version) is None:
        errors.append(
            ValidationError(rel_path, "invalid_version", "'version' must be a valid semantic version")
        )
        valid_version: str | None = None
    else:
        valid_version = version

    valid_name = _validate_non_empty_text(
        parsed.get("name"), "name", MAX_NAME_LENGTH, rel_path, errors
    )
    valid_description = _validate_non_empty_text(
        parsed.get("description"), "description", MAX_DESCRIPTION_LENGTH, rel_path, errors
    )
    valid_authors = _validate_authors(parsed.get("authors"), rel_path, errors)
    valid_repository = _validate_repository_url(parsed.get("repository"), rel_path, errors)

    commit = parsed.get("commit")
    if not isinstance(commit, str) or COMMIT_SHA_PATTERN.fullmatch(commit) is None:
        errors.append(
            ValidationError(
                rel_path,
                "unpinned_commit",
                "'commit' must be an exact 40-character lowercase hexadecimal Git SHA",
            )
        )
        valid_commit: str | None = None
    else:
        valid_commit = commit

    valid_subdir: str | None = None
    if "subdir" in parsed:
        valid_subdir = _validate_subdir(parsed["subdir"], rel_path, errors)

    valid_requires = _validate_slug_list(
        parsed.get("requires"), "requires", MAX_REQUIRES, MAX_ID_LENGTH, rel_path, errors
    )
    if valid_mod_id is not None and valid_requires is not None and valid_mod_id in valid_requires:
        errors.append(
            ValidationError(rel_path, "self_dependency", f"mod '{valid_mod_id}' cannot require itself")
        )

    engine_min = parsed.get("engine_min")
    if not isinstance(engine_min, str) or SEMVER_PATTERN.fullmatch(engine_min) is None:
        errors.append(
            ValidationError(
                rel_path, "invalid_engine_min", "'engine_min' must be a valid semantic version"
            )
        )
        valid_engine_min: str | None = None
    else:
        valid_engine_min = engine_min

    valid_tags = _validate_slug_list(
        parsed.get("tags"), "tags", MAX_TAGS, MAX_TAG_LENGTH, rel_path, errors
    )

    sha256 = parsed.get("sha256")
    if not isinstance(sha256, str) or SHA256_PATTERN.fullmatch(sha256) is None:
        errors.append(
            ValidationError(
                rel_path,
                "invalid_sha256",
                "'sha256' must be an exact 64-character lowercase hexadecimal digest",
            )
        )
        valid_sha256: str | None = None
    else:
        valid_sha256 = sha256

    if errors:
        return None, errors

    assert valid_mod_id is not None
    assert valid_version is not None
    assert valid_name is not None
    assert valid_description is not None
    assert valid_authors is not None
    assert valid_repository is not None
    assert valid_commit is not None
    assert valid_requires is not None
    assert valid_engine_min is not None
    assert valid_tags is not None
    assert valid_sha256 is not None

    return (
        HubManifest(
            schema_version=SCHEMA_VERSION,
            mod_id=valid_mod_id,
            version=valid_version,
            name=valid_name,
            description=valid_description,
            authors=valid_authors,
            repository=valid_repository,
            commit=valid_commit,
            subdir=valid_subdir,
            requires=valid_requires,
            engine_min=valid_engine_min,
            tags=valid_tags,
            sha256=valid_sha256,
        ),
        [],
    )


def _scan_forbidden_assets(repo_root: Path) -> list[ValidationError]:
    errors: list[ValidationError] = []
    for entry in sorted(repo_root.rglob("*")):
        rel_parts = entry.relative_to(repo_root).parts
        if any(part in IGNORED_REPO_DIRS for part in rel_parts):
            continue
        if not entry.is_file():
            continue
        suffix = entry.suffix.lower()
        if suffix in FORBIDDEN_ASSET_EXTENSIONS:
            rel_path = entry.relative_to(repo_root).as_posix()
            errors.append(
                ValidationError(
                    rel_path,
                    "forbidden_asset",
                    f"binary/ROM/mod asset '{suffix}' must not be committed to gen3-mod-hub",
                )
            )
    return errors


def _validate_dependency_graph(
    manifests_by_id: dict[str, HubManifest],
    manifest_paths: dict[str, str],
) -> list[ValidationError]:
    errors: list[ValidationError] = []

    for mod_id in sorted(manifests_by_id):
        manifest = manifests_by_id[mod_id]
        for dependency_id in manifest.requires:
            if dependency_id not in manifests_by_id:
                errors.append(
                    ValidationError(
                        manifest_paths[mod_id],
                        "dangling_dependency",
                        f"required mod '{dependency_id}' does not exist in the hub",
                    )
                )

    visit_state: dict[str, int] = {}
    active_stack: list[str] = []
    reported_cycles: set[tuple[str, ...]] = set()

    def visit(current_id: str) -> None:
        visit_state[current_id] = 1
        active_stack.append(current_id)

        for dependency_id in manifests_by_id[current_id].requires:
            if dependency_id not in manifests_by_id:
                continue
            state = visit_state.get(dependency_id, 0)
            if state == 1:
                cycle_start = active_stack.index(dependency_id)
                cycle_nodes = active_stack[cycle_start:]
                canonical_cycle = tuple(sorted(cycle_nodes))
                if canonical_cycle not in reported_cycles:
                    reported_cycles.add(canonical_cycle)
                    cycle_display = " -> ".join([*cycle_nodes, dependency_id])
                    errors.append(
                        ValidationError(
                            manifest_paths[current_id],
                            "dependency_cycle",
                            f"dependency cycle detected: {cycle_display}",
                        )
                    )
            elif state == 0:
                visit(dependency_id)

        active_stack.pop()
        visit_state[current_id] = 2

    for mod_id in sorted(manifests_by_id):
        if visit_state.get(mod_id, 0) == 0:
            visit(mod_id)

    return errors


def validate_repository(repo_root: Path, mods_dir: Path | None = None) -> ValidationResult:
    resolved_root = repo_root.resolve()
    resolved_mods_dir = (mods_dir or (resolved_root / "mods")).resolve()
    errors: list[ValidationError] = _scan_forbidden_assets(resolved_root)

    if not resolved_mods_dir.exists():
        errors.append(
            ValidationError(
                resolved_mods_dir.relative_to(resolved_root).as_posix()
                if resolved_mods_dir.is_relative_to(resolved_root)
                else str(resolved_mods_dir),
                "missing_mods_dir",
                "mods directory does not exist",
            )
        )
        return ValidationResult(manifests=(), errors=tuple(errors))

    manifests_by_id: dict[str, HubManifest] = {}
    manifest_paths: dict[str, str] = {}

    for entry in sorted(resolved_mods_dir.iterdir(), key=lambda item: item.name):
        rel_path = (
            entry.relative_to(resolved_root).as_posix()
            if entry.is_relative_to(resolved_root)
            else entry.name
        )
        if entry.name == ".gitkeep" and entry.is_file():
            continue
        if not entry.is_file() or entry.suffix != ".json":
            errors.append(
                ValidationError(
                    rel_path,
                    "unexpected_mods_entry",
                    "mods/ may contain only '<mod-id>.json' manifest files",
                )
            )
            continue

        manifest, file_errors = validate_manifest_file(entry, resolved_root)
        errors.extend(file_errors)
        if manifest is None:
            continue
        if manifest.mod_id in manifests_by_id:
            errors.append(
                ValidationError(
                    rel_path,
                    "duplicate_id",
                    f"duplicate mod id '{manifest.mod_id}'",
                )
            )
            continue
        manifests_by_id[manifest.mod_id] = manifest
        manifest_paths[manifest.mod_id] = rel_path

    errors.extend(_validate_dependency_graph(manifests_by_id, manifest_paths))
    sorted_manifests = tuple(manifests_by_id[mod_id] for mod_id in sorted(manifests_by_id))
    return ValidationResult(manifests=sorted_manifests, errors=tuple(errors))


def _parse_args(argv: list[str]) -> argparse.Namespace:
    default_root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description="Validate gen3-mod-hub manifests and policy.")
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
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    result = validate_repository(args.repo_root, args.mods_dir)
    if not result.is_valid:
        for error in result.errors:
            print(error.format_line(), file=sys.stderr)
        print(
            f"Validation failed: {len(result.errors)} error(s) across {len(result.manifests)} valid manifest(s).",
            file=sys.stderr,
        )
        return 1

    print(f"Hub validation passed: {len(result.manifests)} manifest(s), 0 errors.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
