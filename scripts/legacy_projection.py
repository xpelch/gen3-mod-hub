from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import json
import re

from scripts.build_index import INDEX_FORMAT
from scripts.validate_hub import (
    COMMIT_SHA_PATTERN,
    FEATURE_PATTERN,
    MAX_DESCRIPTION_LENGTH,
    MAX_FEATURE_LENGTH,
    MAX_ID_LENGTH,
    MAX_NAME_LENGTH,
    MAX_REQUIRED_FEATURES,
    MAX_REQUIRES,
    MAX_TAG_LENGTH,
    MAX_TAGS,
    REQUIREMENT_OBJECT_ALLOWED_KEYS,
    REQUIREMENT_OBJECT_REQUIRED_KEYS,
    RESERVED_MOD_IDS,
    SCHEMA_VERSION,
    SHA256_PATTERN,
    SLUG_PATTERN,
    HubManifest,
    ReleaseVersionRange,
    ValidationError,
    _validate_authors,
    _validate_dependency_graph,
    _validate_non_empty_text,
    _validate_repository_url,
    _validate_slug_list,
    _validate_subdir,
    parse_release_version_range,
)

HISTORY_FORMAT_VERSION = 2
MAX_VERSION_BYTES = 32
UINT64_MAX = (1 << 64) - 1
MIN_REPOSITORY_LENGTH = 12
MAX_REPOSITORY_LENGTH = 256

CANONICAL_VERSION_PATTERN = re.compile(
    r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$",
    re.ASCII,
)
VERSION_CONSTRAINT_CHARS = frozenset("=><^~*@,| \t\r\n")

ALLOWED_ROOT_KEYS = frozenset(
    {"$schema", "format", "format_version", "mods", "schema_version"}
)
ALLOWED_MOD_KEYS = frozenset(
    {
        "$schema",
        "authors",
        "description",
        "id",
        "name",
        "releases",
        "schema_version",
        "tags",
    }
)
ALLOWED_ORIGIN_KEYS = frozenset(
    {"commit", "kind", "repository", "source_kind", "subdir", "type"}
)

PERMISSION_KEYS = frozenset({"permissions"})
CONFLICT_KEYS = frozenset({"conflicts", "conflicts_with", "incompatible_with"})
REQUIRED_FEATURE_KEYS = frozenset({"required_features"})
VERSION_CONSTRAINT_KEYS = frozenset(
    {
        "dependency_constraints",
        "engine_max",
        "engine_range",
        "requires_ranges",
        "requires_versions",
        "version_constraints",
    }
)
NON_GIT_SOURCE_KEYS = frozenset(
    {"archive_url", "download_url", "source", "source_url", "tarball_url"}
)
ALLOWED_ACTIVE_RELEASE_KEYS = (
    frozenset(
        {
            "$schema",
            "authors",
            "commit",
            "description",
            "engine_min",
            "name",
            "origin",
            "origin_kind",
            "repository",
            "requires",
            "requires_mods",
            "schema_version",
            "sha256",
            "source_kind",
            "status",
            "subdir",
            "tags",
            "version",
        }
    )
    | PERMISSION_KEYS
    | CONFLICT_KEYS
    | REQUIRED_FEATURE_KEYS
    | VERSION_CONSTRAINT_KEYS
    | NON_GIT_SOURCE_KEYS
)


@dataclass(frozen=True, slots=True)
class CanonicalVersion:
    major: int
    minor: int
    patch: int
    raw: str

    @property
    def sort_key(self) -> tuple[int, int, int]:
        return (self.major, self.minor, self.patch)


@dataclass(frozen=True, slots=True)
class ReleaseCandidate:
    mod_id: str
    version: CanonicalVersion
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

    def to_hub_manifest(self) -> HubManifest:
        return HubManifest(
            schema_version=SCHEMA_VERSION,
            mod_id=self.mod_id,
            version=self.version.raw,
            name=self.name,
            description=self.description,
            authors=self.authors,
            repository=self.repository,
            commit=self.commit,
            subdir=self.subdir,
            requires=self.requires,
            engine_min=self.engine_min,
            tags=self.tags,
            sha256=self.sha256,
        )


def _is_strict_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _format_exclusion(target: str, code: str, message: str) -> str:
    return f"{target} [{code}]: {message}"


def parse_canonical_version(value: object) -> CanonicalVersion | None:
    if not isinstance(value, str):
        return None
    try:
        encoded = value.encode("ascii")
    except UnicodeEncodeError:
        return None
    if len(encoded) > MAX_VERSION_BYTES:
        return None

    match = CANONICAL_VERSION_PATTERN.fullmatch(value)
    if match is None:
        return None

    major = int(match.group(1))
    minor = int(match.group(2))
    patch = int(match.group(3))
    if major > UINT64_MAX or minor > UINT64_MAX or patch > UINT64_MAX:
        return None
    return CanonicalVersion(major=major, minor=minor, patch=patch, raw=value)


def _is_empty_optional_container(value: object) -> bool:
    return value is None or value == [] or value == {}


def _check_required_features(
    value: object,
    key: str,
    target: str,
    exclusions: list[str],
) -> bool:
    if not isinstance(value, list):
        exclusions.append(
            _format_exclusion(
                target,
                "invalid_required_feature",
                f"'{key}' must be a list of feature identifiers",
            )
        )
        return True
    if len(value) > MAX_REQUIRED_FEATURES:
        exclusions.append(
            _format_exclusion(
                target,
                "too_many_items",
                f"'{key}' may contain at most {MAX_REQUIRED_FEATURES} items",
            )
        )
        return True
    if len(value) == 0:
        return False

    seen: set[str] = set()
    had_invalid = False
    for item in value:
        if (
            not isinstance(item, str)
            or len(item) == 0
            or len(item) > MAX_FEATURE_LENGTH
            or not all(0x20 <= ord(character) <= 0x7E for character in item)
            or FEATURE_PATTERN.fullmatch(item) is None
        ):
            exclusions.append(
                _format_exclusion(
                    target,
                    "invalid_required_feature",
                    f"'{key}' entry {item!r} is not a valid feature identifier",
                )
            )
            had_invalid = True
            continue
        if item in seen:
            exclusions.append(
                _format_exclusion(
                    target,
                    "duplicate_entry",
                    f"'{key}' contains duplicate entry {item!r}",
                )
            )
            had_invalid = True
            continue
        seen.add(item)

    if not had_invalid:
        exclusions.append(
            _format_exclusion(
                target,
                "unrepresentable_required_feature",
                f"field '{key}' declares required features that v1 cannot represent",
            )
        )
    return True


def _check_restriction_keys(
    raw_object: Mapping[str, object],
    allowed_keys: frozenset[str],
    target: str,
    exclusions: list[str],
) -> bool:
    had_issue = False
    for key in sorted(raw_object):
        value = raw_object[key]
        if key in PERMISSION_KEYS:
            if not _is_empty_optional_container(value):
                exclusions.append(
                    _format_exclusion(
                        target,
                        "unrepresentable_permission",
                        f"field '{key}' declares permissions that v1 cannot represent",
                    )
                )
                had_issue = True
            elif key not in allowed_keys:
                exclusions.append(
                    _format_exclusion(
                        target,
                        "unrepresentable_field",
                        f"unknown technical field '{key}' cannot be represented losslessly in v1",
                    )
                )
                had_issue = True
            continue
        if key in CONFLICT_KEYS:
            if not _is_empty_optional_container(value):
                exclusions.append(
                    _format_exclusion(
                        target,
                        "unrepresentable_conflict",
                        f"field '{key}' declares conflicts that v1 cannot represent",
                    )
                )
                had_issue = True
            elif key not in allowed_keys:
                exclusions.append(
                    _format_exclusion(
                        target,
                        "unrepresentable_field",
                        f"unknown technical field '{key}' cannot be represented losslessly in v1",
                    )
                )
                had_issue = True
            continue
        if key in REQUIRED_FEATURE_KEYS:
            if key not in allowed_keys:
                exclusions.append(
                    _format_exclusion(
                        target,
                        "unrepresentable_field",
                        f"unknown technical field '{key}' cannot be represented losslessly in v1",
                    )
                )
                had_issue = True
            elif _check_required_features(value, key, target, exclusions):
                had_issue = True
            continue
        if key in VERSION_CONSTRAINT_KEYS:
            if not _is_empty_optional_container(value):
                exclusions.append(
                    _format_exclusion(
                        target,
                        "unrepresentable_version_constraint",
                        f"field '{key}' declares version constraints that v1 cannot represent",
                    )
                )
                had_issue = True
            elif key not in allowed_keys:
                exclusions.append(
                    _format_exclusion(
                        target,
                        "unrepresentable_field",
                        f"unknown technical field '{key}' cannot be represented losslessly in v1",
                    )
                )
                had_issue = True
            continue
        if key in NON_GIT_SOURCE_KEYS:
            if value is not None:
                exclusions.append(
                    _format_exclusion(
                        target,
                        "unrepresentable_source_kind",
                        f"field '{key}' specifies a source kind that v1 cannot represent",
                    )
                )
                had_issue = True
            elif key not in allowed_keys:
                exclusions.append(
                    _format_exclusion(
                        target,
                        "unrepresentable_field",
                        f"unknown technical field '{key}' cannot be represented losslessly in v1",
                    )
                )
                had_issue = True
            continue
        if key not in allowed_keys:
            exclusions.append(
                _format_exclusion(
                    target,
                    "unrepresentable_field",
                    f"unknown technical field '{key}' cannot be represented losslessly in v1",
                )
            )
            had_issue = True
    return had_issue


def _extract_git_origin(
    raw_release: Mapping[str, object],
    target: str,
    exclusions: list[str],
) -> tuple[str | None, str | None, str | None, bool]:
    has_nested = "origin" in raw_release
    has_flat = any(key in raw_release for key in ("repository", "commit", "subdir"))

    for kind_key in ("source_kind", "origin_kind"):
        if kind_key in raw_release:
            if raw_release[kind_key] != "git":
                exclusions.append(
                    _format_exclusion(
                        target,
                        "unrepresentable_source_kind",
                        f"'{kind_key}' value {raw_release[kind_key]!r} is not supported in v1",
                    )
                )
                return None, None, None, False

    if has_nested:
        raw_origin = raw_release["origin"]
        if not isinstance(raw_origin, Mapping):
            exclusions.append(
                _format_exclusion(target, "invalid_origin", "'origin' must be an object")
            )
            return None, None, None, False
        if has_flat:
            exclusions.append(
                _format_exclusion(
                    target,
                    "invalid_origin",
                    "release cannot mix nested 'origin' and flat repository fields",
                )
            )
            return None, None, None, False
        for kind_key in ("kind", "type", "source_kind"):
            if kind_key in raw_origin:
                if raw_origin[kind_key] != "git":
                    exclusions.append(
                        _format_exclusion(
                            target,
                            "unrepresentable_source_kind",
                            f"origin {kind_key} {raw_origin[kind_key]!r} is not supported in v1",
                        )
                    )
                    return None, None, None, False
        unknown_origin_keys = sorted(set(raw_origin.keys()) - ALLOWED_ORIGIN_KEYS)
        if unknown_origin_keys:
            for key in unknown_origin_keys:
                exclusions.append(
                    _format_exclusion(
                        target,
                        "unrepresentable_field",
                        f"unknown origin field '{key}' cannot be represented losslessly in v1",
                    )
                )
            return None, None, None, False
        source_map: Mapping[str, object] = raw_origin
    else:
        source_map = raw_release

    validation_errors: list[ValidationError] = []
    repository = _validate_repository_url(
        source_map.get("repository"), target, validation_errors
    )
    if repository is not None and not (
        MIN_REPOSITORY_LENGTH <= len(repository) <= MAX_REPOSITORY_LENGTH
    ):
        validation_errors.append(
            ValidationError(
                target,
                "invalid_repository",
                f"'repository' length must be between {MIN_REPOSITORY_LENGTH} and {MAX_REPOSITORY_LENGTH}",
            )
        )
        repository = None

    raw_commit = source_map.get("commit")
    if not isinstance(raw_commit, str) or COMMIT_SHA_PATTERN.fullmatch(raw_commit) is None:
        validation_errors.append(
            ValidationError(
                target,
                "unpinned_commit",
                "'commit' must be an exact 40-character lowercase hexadecimal Git SHA",
            )
        )
        commit: str | None = None
    else:
        commit = raw_commit

    subdir: str | None = None
    if "subdir" in source_map:
        subdir = _validate_subdir(source_map["subdir"], target, validation_errors)

    for error in validation_errors:
        exclusions.append(_format_exclusion(target, error.code, error.message))
    is_valid = len(validation_errors) == 0 and repository is not None and commit is not None
    return repository, commit, subdir, is_valid


def _validate_structured_requires_item(
    item: Mapping[object, object],
    field_name: str,
    mod_id: str,
    target: str,
    seen: set[str],
    exclusions: list[str],
) -> None:
    if not all(isinstance(key, str) for key in item):
        exclusions.append(
            _format_exclusion(
                target,
                "invalid_requires",
                f"'{field_name}' structured entry keys must be strings",
            )
        )
        return

    item_keys = {key for key in item if isinstance(key, str)}
    had_structural_error = False
    for missing_key in sorted(REQUIREMENT_OBJECT_REQUIRED_KEYS - item_keys):
        exclusions.append(
            _format_exclusion(
                target,
                "invalid_requires",
                f"'{field_name}' structured entry missing required field '{missing_key}'",
            )
        )
        had_structural_error = True
    for unknown_key in sorted(item_keys - REQUIREMENT_OBJECT_ALLOWED_KEYS):
        exclusions.append(
            _format_exclusion(
                target,
                "unrepresentable_field",
                f"'{field_name}' structured entry contains unknown field '{unknown_key}'",
            )
        )
        had_structural_error = True

    if "id" in item:
        raw_id = item["id"]
        if (
            not isinstance(raw_id, str)
            or len(raw_id) > MAX_ID_LENGTH
            or SLUG_PATTERN.fullmatch(raw_id) is None
        ):
            exclusions.append(
                _format_exclusion(
                    target,
                    "invalid_requires",
                    f"'{field_name}' structured entry id {raw_id!r} is not a valid lowercase slug",
                )
            )
            had_structural_error = True
        elif raw_id in RESERVED_MOD_IDS:
            exclusions.append(
                _format_exclusion(
                    target,
                    "reserved_id",
                    f"'{field_name}' cannot reference reserved namespace '{raw_id}'",
                )
            )
            had_structural_error = True
        elif raw_id == mod_id:
            exclusions.append(
                _format_exclusion(
                    target,
                    "self_dependency",
                    f"mod '{mod_id}' cannot require itself",
                )
            )
            had_structural_error = True
        elif raw_id in seen:
            exclusions.append(
                _format_exclusion(
                    target,
                    "duplicate_entry",
                    f"'{field_name}' contains duplicate entry {raw_id!r}",
                )
            )
            had_structural_error = True
        else:
            seen.add(raw_id)

    if "range" in item:
        parsed_range = parse_release_version_range(item["range"])
        if not isinstance(parsed_range, ReleaseVersionRange):
            exclusions.append(
                _format_exclusion(
                    target,
                    "invalid_range",
                    f"'{field_name}' structured entry range is invalid: {parsed_range}",
                )
            )
            had_structural_error = True

    if not had_structural_error:
        exclusions.append(
            _format_exclusion(
                target,
                "unrepresentable_version_constraint",
                f"'{field_name}' contains a structured requirement that v1 cannot represent",
            )
        )


def _validate_bare_requires_list(
    raw_value: object,
    field_name: str,
    mod_id: str,
    target: str,
    exclusions: list[str],
) -> tuple[str, ...] | None:
    if isinstance(raw_value, Mapping):
        exclusions.append(
            _format_exclusion(
                target,
                "unrepresentable_version_constraint",
                f"'{field_name}' uses a versioned requirement mapping that v1 cannot represent",
            )
        )
        return None
    if not isinstance(raw_value, list):
        exclusions.append(
            _format_exclusion(target, "invalid_requires", f"'{field_name}' must be a list")
        )
        return None
    if len(raw_value) > MAX_REQUIRES:
        exclusions.append(
            _format_exclusion(
                target,
                "too_many_items",
                f"'{field_name}' may contain at most {MAX_REQUIRES} items",
            )
        )
        return None

    seen: set[str] = set()
    validated: list[str] = []
    had_error = False
    for item in raw_value:
        if isinstance(item, Mapping):
            _validate_structured_requires_item(
                item, field_name, mod_id, target, seen, exclusions
            )
            had_error = True
            continue
        if isinstance(item, str) and any(
            character in VERSION_CONSTRAINT_CHARS for character in item
        ):
            exclusions.append(
                _format_exclusion(
                    target,
                    "unrepresentable_version_constraint",
                    f"'{field_name}' entry {item!r} contains a version constraint that v1 cannot represent",
                )
            )
            had_error = True
            continue
        if (
            not isinstance(item, str)
            or len(item) > MAX_ID_LENGTH
            or SLUG_PATTERN.fullmatch(item) is None
        ):
            exclusions.append(
                _format_exclusion(
                    target,
                    "invalid_requires",
                    f"'{field_name}' entry {item!r} is not a valid lowercase slug",
                )
            )
            had_error = True
            continue
        if item in RESERVED_MOD_IDS:
            exclusions.append(
                _format_exclusion(
                    target,
                    "reserved_id",
                    f"'{field_name}' cannot reference reserved namespace '{item}'",
                )
            )
            had_error = True
            continue
        if item == mod_id:
            exclusions.append(
                _format_exclusion(
                    target,
                    "self_dependency",
                    f"mod '{mod_id}' cannot require itself",
                )
            )
            had_error = True
            continue
        if item in seen:
            exclusions.append(
                _format_exclusion(
                    target,
                    "duplicate_entry",
                    f"'{field_name}' contains duplicate entry {item!r}",
                )
            )
            had_error = True
            continue
        seen.add(item)
        validated.append(item)

    if had_error:
        return None
    return tuple(validated)


def _extract_requires(
    raw_release: Mapping[str, object],
    mod_id: str,
    target: str,
    exclusions: list[str],
) -> tuple[str, ...] | None:
    has_legacy = "requires_mods" in raw_release
    has_requires = "requires" in raw_release
    if not has_legacy and not has_requires:
        exclusions.append(
            _format_exclusion(
                target,
                "missing_field",
                "release must declare 'requires_mods' or 'requires'",
            )
        )
        return None

    legacy_reqs: tuple[str, ...] | None = None
    direct_reqs: tuple[str, ...] | None = None
    if has_legacy:
        legacy_reqs = _validate_bare_requires_list(
            raw_release["requires_mods"], "requires_mods", mod_id, target, exclusions
        )
    if has_requires:
        direct_reqs = _validate_bare_requires_list(
            raw_release["requires"], "requires", mod_id, target, exclusions
        )

    if has_legacy and has_requires:
        if legacy_reqs is None or direct_reqs is None:
            return None
        if legacy_reqs != direct_reqs:
            exclusions.append(
                _format_exclusion(
                    target,
                    "conflicting_requires",
                    "'requires_mods' and 'requires' disagree",
                )
            )
            return None
        return legacy_reqs

    return legacy_reqs if has_legacy else direct_reqs


def _validate_human_fields(
    raw_mod: Mapping[str, object],
    raw_release: Mapping[str, object],
    target: str,
    exclusions: list[str],
) -> tuple[str | None, str | None, tuple[str, ...] | None, tuple[str, ...] | None]:
    validation_errors: list[ValidationError] = []

    raw_name = raw_release["name"] if "name" in raw_release else raw_mod.get("name")
    valid_name = _validate_non_empty_text(
        raw_name, "name", MAX_NAME_LENGTH, target, validation_errors
    )

    raw_description = (
        raw_release["description"]
        if "description" in raw_release
        else raw_mod.get("description")
    )
    valid_description = _validate_non_empty_text(
        raw_description, "description", MAX_DESCRIPTION_LENGTH, target, validation_errors
    )

    if "tags" in raw_release:
        raw_tags: object = raw_release["tags"]
    elif "tags" in raw_mod:
        raw_tags = raw_mod["tags"]
    else:
        raw_tags = []
    valid_tags = _validate_slug_list(
        raw_tags, "tags", MAX_TAGS, MAX_TAG_LENGTH, target, validation_errors
    )

    valid_authors: tuple[str, ...] | None = ("hub-maintainer",)
    if "authors" in raw_release or "authors" in raw_mod:
        raw_authors = (
            raw_release["authors"]
            if "authors" in raw_release
            else raw_mod.get("authors")
        )
        valid_authors = _validate_authors(raw_authors, target, validation_errors)

    for error in validation_errors:
        exclusions.append(_format_exclusion(target, error.code, error.message))
    if validation_errors:
        return None, None, None, None
    return valid_name, valid_description, valid_authors, valid_tags


def _evaluate_release(
    mod_id: str,
    raw_mod: Mapping[str, object],
    raw_release: object,
    exclusions: list[str],
) -> ReleaseCandidate | None:
    if not isinstance(raw_release, Mapping):
        exclusions.append(
            _format_exclusion(
                f"{mod_id}@<invalid>",
                "invalid_release",
                "release entry must be an object",
            )
        )
        return None

    raw_version = raw_release.get("version")
    version_label = (
        raw_version if isinstance(raw_version, str) and len(raw_version) > 0 else "<invalid>"
    )
    target = f"{mod_id}@{version_label}"

    status = raw_release.get("status")
    if status == "withdrawn":
        exclusions.append(
            _format_exclusion(target, "withdrawn", "release status is withdrawn")
        )
        return None
    if status != "active":
        exclusions.append(
            _format_exclusion(
                target,
                "invalid_status",
                f"release status {status!r} must be 'active' or 'withdrawn'",
            )
        )
        return None

    release_exclusions: list[str] = []
    parsed_version = parse_canonical_version(raw_version)
    if parsed_version is None:
        release_exclusions.append(
            _format_exclusion(
                target,
                "invalid_version",
                "'version' must be canonical MAJOR.MINOR.PATCH (uint64, <= 32 ASCII bytes)",
            )
        )

    parsed_engine_min = parse_canonical_version(raw_release.get("engine_min"))
    if parsed_engine_min is None:
        release_exclusions.append(
            _format_exclusion(
                target,
                "invalid_engine_min",
                "'engine_min' must be canonical MAJOR.MINOR.PATCH (uint64, <= 32 ASCII bytes)",
            )
        )

    raw_sha256 = raw_release.get("sha256")
    if not isinstance(raw_sha256, str) or SHA256_PATTERN.fullmatch(raw_sha256) is None:
        release_exclusions.append(
            _format_exclusion(
                target,
                "invalid_sha256",
                "'sha256' must be an exact 64-character lowercase hexadecimal digest",
            )
        )
        valid_sha256: str | None = None
    else:
        valid_sha256 = raw_sha256

    has_non_git_source = any(
        key in raw_release and raw_release[key] is not None
        for key in NON_GIT_SOURCE_KEYS
    )
    _check_restriction_keys(
        raw_release, ALLOWED_ACTIVE_RELEASE_KEYS, target, release_exclusions
    )
    if has_non_git_source:
        repository, commit, subdir, origin_ok = None, None, None, False
    else:
        repository, commit, subdir, origin_ok = _extract_git_origin(
            raw_release, target, release_exclusions
        )
    requires = _extract_requires(raw_release, mod_id, target, release_exclusions)
    name, description, authors, tags = _validate_human_fields(
        raw_mod, raw_release, target, release_exclusions
    )

    if release_exclusions:
        exclusions.extend(release_exclusions)
        return None

    assert parsed_version is not None
    assert parsed_engine_min is not None
    assert valid_sha256 is not None
    assert origin_ok and repository is not None and commit is not None
    assert requires is not None
    assert name is not None and description is not None
    assert authors is not None and tags is not None

    return ReleaseCandidate(
        mod_id=mod_id,
        version=parsed_version,
        name=name,
        description=description,
        authors=authors,
        repository=repository,
        commit=commit,
        subdir=subdir,
        requires=requires,
        engine_min=parsed_engine_min.raw,
        tags=tags,
        sha256=valid_sha256,
    )


def _collect_candidates(
    raw_mods: list[object],
    exclusions: list[str],
) -> tuple[dict[str, list[ReleaseCandidate]], dict[str, str]]:
    id_counts: dict[str, int] = {}
    valid_mod_entries: list[tuple[str, Mapping[str, object]]] = []

    for raw_mod in raw_mods:
        if not isinstance(raw_mod, Mapping):
            exclusions.append(
                _format_exclusion(
                    "<invalid-mod>", "invalid_mod_entry", "mod entry must be an object"
                )
            )
            continue
        mod_id = raw_mod.get("id")
        if (
            not isinstance(mod_id, str)
            or len(mod_id) > MAX_ID_LENGTH
            or SLUG_PATTERN.fullmatch(mod_id) is None
        ):
            exclusions.append(
                _format_exclusion(
                    "<invalid-mod>",
                    "invalid_id",
                    "'id' must be a lowercase slug matching ^[a-z][a-z0-9-]*$ (<= 40 chars)",
                )
            )
            continue
        id_counts[mod_id] = id_counts.get(mod_id, 0) + 1
        valid_mod_entries.append((mod_id, raw_mod))

    candidates: dict[str, list[ReleaseCandidate]] = {}
    mod_origin_state: dict[str, str] = {}
    reported_duplicate_ids: set[str] = set()

    for mod_id, raw_mod in sorted(valid_mod_entries, key=lambda pair: pair[0]):
        if id_counts[mod_id] > 1:
            mod_origin_state[mod_id] = "excluded"
            if mod_id not in reported_duplicate_ids:
                reported_duplicate_ids.add(mod_id)
                exclusions.append(
                    _format_exclusion(
                        mod_id,
                        "duplicate_mod_id",
                        f"duplicate mod id '{mod_id}' in history",
                    )
                )
            continue

        if mod_id in RESERVED_MOD_IDS:
            mod_origin_state[mod_id] = "excluded"
            exclusions.append(
                _format_exclusion(
                    mod_id, "reserved_id", f"'{mod_id}' is a reserved namespace"
                )
            )
            continue

        if _check_restriction_keys(raw_mod, ALLOWED_MOD_KEYS, mod_id, exclusions):
            mod_origin_state[mod_id] = "excluded"
            continue

        raw_releases = raw_mod.get("releases")
        if not isinstance(raw_releases, list):
            mod_origin_state[mod_id] = "excluded"
            exclusions.append(
                _format_exclusion(
                    mod_id, "invalid_releases", "'releases' must be a list"
                )
            )
            continue
        if len(raw_releases) == 0:
            mod_origin_state[mod_id] = "excluded"
            exclusions.append(
                _format_exclusion(mod_id, "no_releases", "mod has no releases")
            )
            continue

        version_counts: dict[str, int] = {}
        for raw_release in raw_releases:
            if isinstance(raw_release, Mapping):
                raw_version = raw_release.get("version")
                if isinstance(raw_version, str) and len(raw_version) > 0:
                    version_counts[raw_version] = version_counts.get(raw_version, 0) + 1

        duplicate_versions = sorted(
            version for version, count in version_counts.items() if count > 1
        )
        if duplicate_versions:
            mod_origin_state[mod_id] = "excluded"
            for dup_version in duplicate_versions:
                exclusions.append(
                    _format_exclusion(
                        f"{mod_id}@{dup_version}",
                        "duplicate_release_version",
                        f"duplicate release version '{dup_version}' for mod '{mod_id}'",
                    )
                )
            continue

        all_withdrawn = all(
            isinstance(item, Mapping) and item.get("status") == "withdrawn"
            for item in raw_releases
        )
        mod_origin_state[mod_id] = "withdrawn_only" if all_withdrawn else "active"

        mod_candidates: list[ReleaseCandidate] = []
        for raw_release in raw_releases:
            candidate = _evaluate_release(mod_id, raw_mod, raw_release, exclusions)
            if candidate is not None:
                mod_candidates.append(candidate)

        if mod_candidates:
            mod_candidates.sort(key=lambda item: item.version.sort_key, reverse=True)
            candidates[mod_id] = mod_candidates

    return candidates, mod_origin_state


def _bottom_up_reachable(
    candidates: Mapping[str, list[ReleaseCandidate]],
    excluded_mod: str | None = None,
) -> set[str]:
    reachable: set[str] = set()
    changed = True
    while changed:
        changed = False
        for mod_id, mod_candidates in candidates.items():
            if mod_id == excluded_mod or mod_id in reachable:
                continue
            if any(
                all(dep in reachable for dep in candidate.requires)
                for candidate in mod_candidates
            ):
                reachable.add(mod_id)
                changed = True
    return reachable


def _prune_dangling_dependencies(
    candidates: dict[str, list[ReleaseCandidate]],
    mod_origin_state: Mapping[str, str],
    exclusions: list[str],
) -> None:
    changed = True
    while changed:
        changed = False
        for mod_id in sorted(candidates):
            kept: list[ReleaseCandidate] = []
            for candidate in candidates[mod_id]:
                unavailable = [
                    dep for dep in candidate.requires if dep not in candidates
                ]
                if not unavailable:
                    kept.append(candidate)
                    continue
                changed = True
                target = f"{mod_id}@{candidate.version.raw}"
                for dep in sorted(unavailable):
                    if dep not in mod_origin_state:
                        exclusions.append(
                            _format_exclusion(
                                target,
                                "missing_dependency",
                                f"required mod '{dep}' does not exist in history",
                            )
                        )
                    elif mod_origin_state[dep] == "withdrawn_only":
                        exclusions.append(
                            _format_exclusion(
                                target,
                                "withdrawn_dependency",
                                f"required mod '{dep}' has only withdrawn releases",
                            )
                        )
                    else:
                        exclusions.append(
                            _format_exclusion(
                                target,
                                "excluded_dependency",
                                f"required mod '{dep}' has no v1-compatible active release",
                            )
                        )
            if kept:
                candidates[mod_id] = kept
            else:
                del candidates[mod_id]


def _can_reach_self(
    start_mod: str,
    candidates: Mapping[str, list[ReleaseCandidate]],
    allowed_nodes: set[str],
) -> bool:
    visited: set[str] = set()
    stack = [
        dep
        for candidate in candidates[start_mod]
        for dep in candidate.requires
        if dep in allowed_nodes
    ]
    while stack:
        current = stack.pop()
        if current == start_mod:
            return True
        if current in visited:
            continue
        visited.add(current)
        for candidate in candidates[current]:
            for dep in candidate.requires:
                if dep in allowed_nodes and dep not in visited:
                    stack.append(dep)
    return False


def _prune_unavoidable_cycles(
    candidates: dict[str, list[ReleaseCandidate]],
    exclusions: list[str],
) -> bool:
    reachable = _bottom_up_reachable(candidates)
    non_reachable = set(candidates) - reachable
    if non_reachable:
        for mod_id in sorted(non_reachable):
            in_cycle = _can_reach_self(mod_id, candidates, non_reachable)
            for candidate in candidates[mod_id]:
                target = f"{mod_id}@{candidate.version.raw}"
                if in_cycle:
                    exclusions.append(
                        _format_exclusion(
                            target,
                            "dependency_cycle",
                            "release participates in an unavoidable dependency cycle",
                        )
                    )
                else:
                    blocked_deps = sorted(
                        dep for dep in candidate.requires if dep in non_reachable
                    )
                    for dep in blocked_deps:
                        exclusions.append(
                            _format_exclusion(
                                target,
                                "excluded_dependency",
                                f"required mod '{dep}' has no v1-compatible active release",
                            )
                        )
        for mod_id in non_reachable:
            del candidates[mod_id]
        return True

    updated: dict[str, list[ReleaseCandidate]] = {}
    changed = False
    for mod_id in sorted(candidates):
        reachable_without_self = _bottom_up_reachable(candidates, excluded_mod=mod_id)
        kept: list[ReleaseCandidate] = []
        for candidate in candidates[mod_id]:
            blocking = sorted(
                dep for dep in candidate.requires if dep not in reachable_without_self
            )
            if not blocking:
                kept.append(candidate)
                continue
            changed = True
            target = f"{mod_id}@{candidate.version.raw}"
            for dep in blocking:
                exclusions.append(
                    _format_exclusion(
                        target,
                        "dependency_cycle",
                        f"dependency on '{dep}' creates an unavoidable dependency cycle",
                    )
                )
        updated[mod_id] = kept

    for mod_id, kept in updated.items():
        if kept:
            candidates[mod_id] = kept
        else:
            del candidates[mod_id]
    return changed


def _find_cycle_nodes(selected: Mapping[str, ReleaseCandidate]) -> set[str]:
    visit_state: dict[str, int] = {}
    active_stack: list[str] = []
    cycle_nodes: set[str] = set()

    def visit(current_id: str) -> None:
        visit_state[current_id] = 1
        active_stack.append(current_id)
        for dep_id in selected[current_id].requires:
            if dep_id not in selected:
                continue
            state = visit_state.get(dep_id, 0)
            if state == 1:
                cycle_start = active_stack.index(dep_id)
                cycle_nodes.update(active_stack[cycle_start:])
            elif state == 0:
                visit(dep_id)
        active_stack.pop()
        visit_state[current_id] = 2

    for mod_id in sorted(selected):
        if visit_state.get(mod_id, 0) == 0:
            visit(mod_id)
    return cycle_nodes


def _select_compatible_closure(
    candidates: dict[str, list[ReleaseCandidate]],
    mod_origin_state: Mapping[str, str],
    exclusions: list[str],
) -> dict[str, ReleaseCandidate]:
    while True:
        _prune_dangling_dependencies(candidates, mod_origin_state, exclusions)
        if _prune_unavoidable_cycles(candidates, exclusions):
            continue

        selected = {
            mod_id: mod_candidates[0]
            for mod_id, mod_candidates in sorted(candidates.items())
        }
        cycle_nodes = _find_cycle_nodes(selected)
        if not cycle_nodes:
            return selected

        fallback_nodes = [
            mod_id for mod_id in cycle_nodes if len(candidates[mod_id]) > 1
        ]
        drop_mod = max(fallback_nodes) if fallback_nodes else max(cycle_nodes)
        dropped = candidates[drop_mod].pop(0)
        exclusions.append(
            _format_exclusion(
                f"{drop_mod}@{dropped.version.raw}",
                "dependency_cycle",
                "dependency cycle broken deterministically in favor of lower mod IDs",
            )
        )
        if not candidates[drop_mod]:
            del candidates[drop_mod]


def render_legacy_index_json(v1_index: Mapping[str, object]) -> str:
    return json.dumps(v1_index, indent=2, ensure_ascii=True) + "\n"


def project_legacy(
    history: Mapping[str, object],
) -> tuple[dict[str, object], list[str]]:
    if not isinstance(history, Mapping):
        raise ValueError("history must be a mapping")

    format_version = history.get("format_version")
    if not _is_strict_int(format_version) or format_version != HISTORY_FORMAT_VERSION:
        raise ValueError(f"history 'format_version' must be integer {HISTORY_FORMAT_VERSION}")

    if "format" in history and (
        not isinstance(history["format"], str) or len(history["format"].strip()) == 0
    ):
        raise ValueError("history 'format' must be a non-empty string")

    unknown_root_keys = sorted(set(history.keys()) - ALLOWED_ROOT_KEYS)
    if unknown_root_keys:
        raise ValueError(
            f"history contains unknown top-level field(s): {', '.join(unknown_root_keys)}"
        )

    raw_mods = history.get("mods")
    if not isinstance(raw_mods, list):
        raise ValueError("history 'mods' must be a list")

    exclusions: list[str] = []
    candidates, mod_origin_state = _collect_candidates(raw_mods, exclusions)
    selected = _select_compatible_closure(candidates, mod_origin_state, exclusions)

    manifests_by_id = {
        mod_id: candidate.to_hub_manifest()
        for mod_id, candidate in sorted(selected.items())
    }
    manifest_paths = {mod_id: f"mods/{mod_id}.json" for mod_id in manifests_by_id}
    graph_errors = _validate_dependency_graph(manifests_by_id, manifest_paths)
    if graph_errors:
        details = "; ".join(error.format_line() for error in graph_errors)
        raise RuntimeError(f"projected v1 graph failed independent validation: {details}")

    v1_index: dict[str, object] = {
        "format": INDEX_FORMAT,
        "format_version": SCHEMA_VERSION,
        "mods": [
            manifests_by_id[mod_id].to_index_dict()
            for mod_id in sorted(manifests_by_id)
        ],
    }
    return v1_index, sorted(set(exclusions))
