from __future__ import annotations

import argparse
from collections.abc import Collection, Mapping
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import sys
from typing import TYPE_CHECKING, Literal
from urllib.parse import urlparse

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

if TYPE_CHECKING:
    from scripts.check_pack_choices import (
        AcceptedPackChoicesHistory,
        AdvisoryPackChoicesCatalog,
    )
    from scripts.check_pack_default import (
        AcceptedPackBaseline,
        AdvisoryCatalogSnapshot,
        FlatPackDefault,
    )
    from scripts.check_submission import ValidatedSubmissionRecord
    from scripts.verify_source import V2SourceVerificationResult

INDEX_FORMAT = "gen3-mod-hub-index"
SCHEMA_VERSION = 1
V1_FORMAT_VERSION = 1
V2_SCHEMA_VERSION = 2
V2_FORMAT_VERSION = 2
SUPPORTED_SCHEMA_VERSIONS = (SCHEMA_VERSION, V2_SCHEMA_VERSION)
SUPPORTED_SOURCE_KIND = "git"

MAX_ID_LENGTH = 40
MAX_NAME_LENGTH = 120
MAX_DESCRIPTION_LENGTH = 1000
MAX_AUTHOR_LENGTH = 80
MAX_AUTHORS = 16
MAX_REQUIRES = 32
MAX_TAGS = 16
MAX_TAG_LENGTH = 32
MAX_SUBDIR_LENGTH = 200
MAX_VERSION_BYTES = 32
MAX_LEGACY_V1_VERSION_LENGTH = 64
MAX_VERSION_RANGE_BYTES = 128
MAX_RANGE_COMPARATORS = 8
MAX_REQUIRED_FEATURES = 16
MAX_FEATURE_LENGTH = 64
MAX_UINT64 = (1 << 64) - 1
MAX_WITHDRAWAL_REASON_LENGTH = 80
MAX_WITHDRAWAL_NOTE_LENGTH = 500
MAX_CYCLE_DIAGNOSTIC_NODES = 8
MAX_BLOCKING_DIAGNOSTIC_ITEMS = 3

CONTENT_FORMAT_FEATURE_PREFIX = "content.format."
SUPPORTED_CONTENT_FORMAT_VERSIONS = (1, 2, 3)
SUPPORTED_REQUIRED_FEATURES = frozenset(
    f"{CONTENT_FORMAT_FEATURE_PREFIX}{version}"
    for version in SUPPORTED_CONTENT_FORMAT_VERSIONS
)

SLUG_PATTERN = re.compile(r"\A[a-z][a-z0-9-]*\Z")
CANONICAL_VERSION_PATTERN = re.compile(r"\A(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\Z")
SEMVER_PATTERN = re.compile(
    r"\A(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?\Z"
)
COMMIT_SHA_PATTERN = re.compile(r"\A[0-9a-f]{40}\Z")
SHA256_PATTERN = re.compile(r"\A[0-9a-f]{64}\Z")
SUBDIR_SEGMENT_PATTERN = re.compile(r"\A[A-Za-z0-9._-]+\Z")
FEATURE_PATTERN = re.compile(r"\A[a-z][a-z0-9]*(?:\.[a-z0-9]+)*\Z")

RESERVED_MOD_IDS = frozenset({"pokemon", "engine", "gen3", "ember"})

ReleaseStatus = Literal["active", "withdrawn"]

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

V2_REQUIRED_KEYS = frozenset(
    {
        "schema_version",
        "id",
        "name",
        "description",
        "authors",
        "tags",
        "releases",
    }
)
V2_OPTIONAL_KEYS = frozenset({"$schema"})
V2_ALLOWED_KEYS = V2_REQUIRED_KEYS | V2_OPTIONAL_KEYS

ACTIVE_RELEASE_REQUIRED_KEYS = frozenset(
    {
        "version",
        "status",
        "repository",
        "commit",
        "requires",
        "engine_min",
        "sha256",
    }
)
LEGACY_ACTIVE_RELEASE_OPTIONAL_KEYS = frozenset({"subdir"})
LEGACY_ACTIVE_RELEASE_ALLOWED_KEYS = (
    ACTIVE_RELEASE_REQUIRED_KEYS | LEGACY_ACTIVE_RELEASE_OPTIONAL_KEYS
)
ACTIVE_RELEASE_OPTIONAL_KEYS = frozenset({"source_kind", "subdir", "required_features"})
ACTIVE_RELEASE_ALLOWED_KEYS = ACTIVE_RELEASE_REQUIRED_KEYS | ACTIVE_RELEASE_OPTIONAL_KEYS

REQUIREMENT_OBJECT_REQUIRED_KEYS = frozenset({"id", "range"})
REQUIREMENT_OBJECT_ALLOWED_KEYS = REQUIREMENT_OBJECT_REQUIRED_KEYS

WITHDRAWN_RELEASE_REQUIRED_KEYS = frozenset({"version", "status", "sha256", "withdrawal"})
WITHDRAWN_FORBIDDEN_LOCATOR_KEYS = frozenset(
    {
        "repository",
        "commit",
        "subdir",
        "requires",
        "required_features",
        "engine_min",
        "source_kind",
    }
)

V2_ONLY_LEGACY_EXCLUSION_CODES = frozenset(
    {
        "unrepresentable_version_constraint",
        "unrepresentable_required_feature",
        "excluded_dependency",
    }
)

WITHDRAWAL_REQUIRED_KEYS = frozenset({"reason"})
WITHDRAWAL_OPTIONAL_KEYS = frozenset({"note", "superseded_by"})
WITHDRAWAL_ALLOWED_KEYS = WITHDRAWAL_REQUIRED_KEYS | WITHDRAWAL_OPTIONAL_KEYS

INDEX_ROOT_REQUIRED_KEYS = frozenset({"format", "format_version", "mods"})
INDEX_ROOT_OPTIONAL_KEYS = frozenset({"$schema", "generated_at"})
INDEX_ROOT_ALLOWED_KEYS = INDEX_ROOT_REQUIRED_KEYS | INDEX_ROOT_OPTIONAL_KEYS

V1_INDEX_MOD_REQUIRED_KEYS = frozenset(
    {
        "id",
        "version",
        "name",
        "description",
        "repository",
        "commit",
        "requires",
        "engine_min",
        "tags",
        "sha256",
    }
)
V1_INDEX_MOD_OPTIONAL_KEYS = frozenset({"subdir"})
V1_INDEX_MOD_ALLOWED_KEYS = V1_INDEX_MOD_REQUIRED_KEYS | V1_INDEX_MOD_OPTIONAL_KEYS

V2_INDEX_MOD_REQUIRED_KEYS = frozenset({"id", "name", "description", "tags", "releases"})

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

    @property
    def source_directory(self) -> str | None:
        return None if self.subdir == "." else self.subdir

    def to_index_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "id": self.mod_id,
            "version": self.version,
            "name": self.name,
            "description": self.description,
            "repository": self.repository,
            "commit": self.commit,
        }
        if self.source_directory is not None:
            payload["subdir"] = self.source_directory
        payload["requires"] = list(self.requires)
        payload["engine_min"] = self.engine_min
        payload["tags"] = list(self.tags)
        payload["sha256"] = self.sha256
        return payload


@dataclass(frozen=True, slots=True)
class WithdrawalInfo:
    reason: str
    note: str | None = None
    superseded_by: str | None = None

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {"reason": self.reason}
        if self.note is not None:
            payload["note"] = self.note
        if self.superseded_by is not None:
            payload["superseded_by"] = self.superseded_by
        return payload


@dataclass(frozen=True, slots=True)
class VersionBound:
    version: tuple[int, int, int]
    inclusive: bool


@dataclass(frozen=True, slots=True)
class ReleaseVersionRange:
    raw: str
    lower: VersionBound | None = None
    upper: VersionBound | None = None

    @property
    def is_unconstrained(self) -> bool:
        return self.lower is None and self.upper is None

    def contains(self, version: tuple[int, int, int]) -> bool:
        if self.lower is not None:
            if self.lower.inclusive:
                if version < self.lower.version:
                    return False
            elif version <= self.lower.version:
                return False
        if self.upper is not None:
            if self.upper.inclusive:
                if version > self.upper.version:
                    return False
            elif version >= self.upper.version:
                return False
        return True


@dataclass(frozen=True, slots=True)
class ReleaseRequirement:
    mod_id: str
    version_range: str

    def to_v2_dict(self) -> dict[str, str]:
        return {"id": self.mod_id, "range": self.version_range}


ReleaseDependency = str | ReleaseRequirement


@dataclass(frozen=True, slots=True)
class ReleaseRecord:
    version: str
    status: ReleaseStatus
    sha256: str
    source_kind: str = SUPPORTED_SOURCE_KIND
    repository: str | None = None
    commit: str | None = None
    subdir: str | None = None
    requires: tuple[ReleaseDependency, ...] = ()
    engine_min: str | None = None
    withdrawal: WithdrawalInfo | None = None
    extra_technical_fields: tuple[tuple[str, object], ...] = ()
    required_features: tuple[str, ...] = ()

    @property
    def version_key(self) -> tuple[int, int, int]:
        parsed = parse_canonical_version(self.version)
        if parsed is None:
            raise ValueError(f"invalid canonical version {self.version!r}")
        return parsed

    @property
    def source_directory(self) -> str | None:
        return None if self.subdir in (None, ".") else self.subdir

    @property
    def is_active(self) -> bool:
        return self.status == "active"

    @property
    def is_withdrawn(self) -> bool:
        return self.status == "withdrawn"

    @property
    def required_mod_ids(self) -> tuple[str, ...]:
        return tuple(
            entry if isinstance(entry, str) else entry.mod_id
            for entry in self.requires
        )

    @property
    def has_ranged_requires(self) -> bool:
        return any(isinstance(entry, ReleaseRequirement) for entry in self.requires)

    @property
    def bare_requires(self) -> tuple[str, ...]:
        if self.has_ranged_requires:
            raise ValueError("cannot flatten ranged requirements into bare v1 strings")
        return tuple(entry for entry in self.requires if isinstance(entry, str))

    @property
    def is_v1_representable(self) -> bool:
        return (
            self.status == "active"
            and self.source_kind == SUPPORTED_SOURCE_KIND
            and self.repository is not None
            and self.commit is not None
            and self.engine_min is not None
            and not self.has_ranged_requires
            and len(self.required_features) == 0
            and len(self.extra_technical_fields) == 0
        )

    def to_v2_dict(self) -> dict[str, object]:
        if self.status == "withdrawn":
            assert self.withdrawal is not None
            payload: dict[str, object] = {
                "version": self.version,
                "status": self.status,
                "sha256": self.sha256,
                "withdrawal": self.withdrawal.to_dict(),
            }
            for field_name, field_value in sorted(self.extra_technical_fields):
                payload[field_name] = field_value
            return payload

        assert self.repository is not None
        assert self.commit is not None
        assert self.engine_min is not None
        payload = {
            "version": self.version,
            "status": self.status,
            "repository": self.repository,
            "commit": self.commit,
        }
        if self.source_directory is not None:
            payload["subdir"] = self.source_directory
        payload["requires"] = [
            entry if isinstance(entry, str) else entry.to_v2_dict()
            for entry in self.requires
        ]
        if self.required_features:
            payload["required_features"] = list(self.required_features)
        payload["engine_min"] = self.engine_min
        payload["sha256"] = self.sha256
        if self.source_kind != SUPPORTED_SOURCE_KIND:
            payload["source_kind"] = self.source_kind
        for field_name, field_value in sorted(self.extra_technical_fields):
            payload[field_name] = field_value
        return payload


@dataclass(frozen=True, slots=True)
class ModHistory:
    schema_version: int
    mod_id: str
    name: str
    description: str
    authors: tuple[str, ...]
    tags: tuple[str, ...]
    releases: tuple[ReleaseRecord, ...]

    def sorted_releases(self) -> tuple[ReleaseRecord, ...]:
        return tuple(sorted(self.releases, key=lambda release: release.version_key))

    def to_v2_dict(self) -> dict[str, object]:
        return {
            "id": self.mod_id,
            "name": self.name,
            "description": self.description,
            "tags": list(self.tags),
            "releases": [release.to_v2_dict() for release in self.sorted_releases()],
        }


@dataclass(frozen=True, slots=True)
class NormalizedCatalog:
    format_version: int = V2_FORMAT_VERSION
    mods: tuple[ModHistory, ...] = ()

    def sorted_mods(self) -> tuple[ModHistory, ...]:
        return tuple(sorted(self.mods, key=lambda mod: mod.mod_id))

    def to_v2_dict(self) -> dict[str, object]:
        return {
            "format": INDEX_FORMAT,
            "format_version": V2_FORMAT_VERSION,
            "mods": [mod.to_v2_dict() for mod in self.sorted_mods()],
        }

    def render_v2_json(self) -> str:
        return json.dumps(self.to_v2_dict(), indent=2, ensure_ascii=True) + "\n"


@dataclass(frozen=True, slots=True)
class ValidationResult:
    manifests: tuple[HubManifest, ...]
    errors: tuple[ValidationError, ...]
    history: NormalizedCatalog = NormalizedCatalog()
    legacy_exclusions: tuple[str, ...] = ()
    pack_advisory: AdvisoryCatalogSnapshot | None = None
    pack_choices_advisory: AdvisoryPackChoicesCatalog | None = None
    validated_submission: ValidatedSubmissionRecord | None = None
    source_verification: V2SourceVerificationResult | None = None

    @property
    def is_valid(self) -> bool:
        return len(self.errors) == 0


def is_strict_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


_is_strict_int = is_strict_int


def parse_canonical_version(value: object) -> tuple[int, int, int] | None:
    if not isinstance(value, str) or not value.isascii():
        return None
    if len(value) > MAX_VERSION_BYTES:
        return None
    matched = CANONICAL_VERSION_PATTERN.fullmatch(value)
    if matched is None:
        return None

    major = int(matched.group(1))
    minor = int(matched.group(2))
    patch = int(matched.group(3))
    if major > MAX_UINT64 or minor > MAX_UINT64 or patch > MAX_UINT64:
        return None
    return (major, minor, patch)


def is_valid_legacy_v1_semver(value: object) -> bool:
    return (
        isinstance(value, str)
        and value.isascii()
        and len(value) <= MAX_LEGACY_V1_VERSION_LENGTH
        and SEMVER_PATTERN.fullmatch(value) is not None
    )


def _unique_json_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    mapping = dict(pairs)
    if len(mapping) != len(pairs):
        raise ValueError("duplicate JSON key")
    return mapping


def _reject_nonstandard_number(value: str) -> None:
    raise ValueError(f"invalid JSON number {value}")


def load_strict_json_file(file_path: Path) -> object:
    with file_path.open("r", encoding="utf-8") as handle:
        return json.load(
            handle,
            object_pairs_hook=_unique_json_pairs,
            parse_constant=_reject_nonstandard_number,
        )


def validate_non_empty_text(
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


def validate_repository_url(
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


def validate_subdir(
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
    for segment in value.split("/"):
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


def validate_slug_list(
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


_validate_non_empty_text = validate_non_empty_text
_validate_repository_url = validate_repository_url
_validate_subdir = validate_subdir
_validate_slug_list = validate_slug_list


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


def _intersect_lower(
    first: VersionBound | None,
    second: VersionBound | None,
) -> VersionBound | None:
    if first is None:
        return second
    if second is None:
        return first
    if second.version > first.version:
        return second
    if first.version > second.version:
        return first
    return VersionBound(first.version, first.inclusive and second.inclusive)


def _intersect_upper(
    first: VersionBound | None,
    second: VersionBound | None,
) -> VersionBound | None:
    if first is None:
        return second
    if second is None:
        return first
    if second.version < first.version:
        return second
    if first.version < second.version:
        return first
    return VersionBound(first.version, first.inclusive and second.inclusive)


def _formatted_version_bytes(version: tuple[int, int, int]) -> int:
    major, minor, patch = version
    return len(f"{major}.{minor}.{patch}")


def _next_representable_version(
    version: tuple[int, int, int],
) -> tuple[int, int, int] | None:
    major, minor, patch = version
    if patch < MAX_UINT64:
        candidate = (major, minor, patch + 1)
        if _formatted_version_bytes(candidate) <= MAX_VERSION_BYTES:
            return candidate
    if minor < MAX_UINT64:
        candidate = (major, minor + 1, 0)
        if _formatted_version_bytes(candidate) <= MAX_VERSION_BYTES:
            return candidate
    if major < MAX_UINT64:
        candidate = (major + 1, 0, 0)
        if _formatted_version_bytes(candidate) <= MAX_VERSION_BYTES:
            return candidate
    return None


def _has_representable_version(version_range: ReleaseVersionRange) -> bool:
    if version_range.lower is not None and version_range.upper is not None:
        if version_range.lower.version > version_range.upper.version:
            return False
        if version_range.lower.version == version_range.upper.version and not (
            version_range.lower.inclusive and version_range.upper.inclusive
        ):
            return False

    if version_range.lower is None:
        minimum_candidate: tuple[int, int, int] = (0, 0, 0)
    elif version_range.lower.inclusive:
        if _formatted_version_bytes(version_range.lower.version) > MAX_VERSION_BYTES:
            return False
        minimum_candidate = version_range.lower.version
    else:
        successor = _next_representable_version(version_range.lower.version)
        if successor is None:
            return False
        minimum_candidate = successor

    return version_range.contains(minimum_candidate)


def parse_release_version_range(raw: object) -> ReleaseVersionRange | str:
    if not isinstance(raw, str):
        return "'range' must be a string"
    if len(raw) == 0:
        return "'range' must not be empty"
    if len(raw) > MAX_VERSION_RANGE_BYTES:
        return f"'range' exceeds maximum length of {MAX_VERSION_RANGE_BYTES} ASCII bytes"
    if not all(0x20 <= ord(character) <= 0x7E for character in raw):
        return "'range' must contain only printable ASCII characters"

    trimmed = raw.strip(" ")
    if len(trimmed) == 0:
        return "'range' must not be empty"
    if trimmed == "*":
        return ReleaseVersionRange(raw=raw)

    lower: VersionBound | None = None
    upper: VersionBound | None = None
    cursor = 0
    length = len(trimmed)
    comparator_count = 0
    expect_comparator = True

    while cursor < length:
        while cursor < length and trimmed[cursor] == " ":
            cursor += 1
        if cursor >= length:
            break

        remaining = trimmed[cursor:]
        if remaining.startswith(">="):
            operator = ">="
            cursor += 2
        elif remaining.startswith("<="):
            operator = "<="
            cursor += 2
        elif remaining.startswith(">"):
            operator = ">"
            cursor += 1
        elif remaining.startswith("<"):
            operator = "<"
            cursor += 1
        elif remaining.startswith("="):
            operator = "="
            cursor += 1
        else:
            return f"invalid range comparator at {remaining!r}"

        while cursor < length and trimmed[cursor] == " ":
            cursor += 1

        token_start = cursor
        while cursor < length and trimmed[cursor] not in (" ", ","):
            cursor += 1
        version_token = trimmed[token_start:cursor]
        parsed_version = parse_canonical_version(version_token)
        if parsed_version is None:
            return f"invalid canonical version bound {version_token!r} in range"

        comparator_count += 1
        if comparator_count > MAX_RANGE_COMPARATORS:
            return f"'range' exceeds maximum of {MAX_RANGE_COMPARATORS} comparators"

        if operator == "=":
            lower = _intersect_lower(lower, VersionBound(parsed_version, True))
            upper = _intersect_upper(upper, VersionBound(parsed_version, True))
        elif operator == ">=":
            lower = _intersect_lower(lower, VersionBound(parsed_version, True))
        elif operator == ">":
            lower = _intersect_lower(lower, VersionBound(parsed_version, False))
        elif operator == "<=":
            upper = _intersect_upper(upper, VersionBound(parsed_version, True))
        else:
            upper = _intersect_upper(upper, VersionBound(parsed_version, False))

        expect_comparator = False

        while cursor < length and trimmed[cursor] == " ":
            cursor += 1
        if cursor < length and trimmed[cursor] == ",":
            cursor += 1
            expect_comparator = True

    if expect_comparator or comparator_count == 0:
        return f"malformed version range {raw!r}"

    result = ReleaseVersionRange(raw=raw, lower=lower, upper=upper)
    if not _has_representable_version(result):
        return f"version range {raw!r} has no representable canonical MAJOR.MINOR.PATCH version"
    return result


def _validate_requirement_target_id(
    value: object,
    field_label: str,
    rel_path: str,
    errors: list[ValidationError],
) -> str | None:
    if (
        not isinstance(value, str)
        or len(value) > MAX_ID_LENGTH
        or SLUG_PATTERN.fullmatch(value) is None
    ):
        errors.append(
            ValidationError(
                rel_path,
                "invalid_slug",
                f"{field_label} entry {value!r} is not a valid lowercase slug",
            )
        )
        return None
    if value in RESERVED_MOD_IDS:
        errors.append(
            ValidationError(
                rel_path,
                "reserved_id",
                f"{field_label} cannot reference reserved namespace '{value}'",
            )
        )
        return None
    return value


def validate_release_requires(
    value: object,
    mod_id: str | None,
    rel_path: str,
    errors: list[ValidationError],
    *,
    allow_ranged: bool = True,
) -> tuple[ReleaseDependency, ...] | None:
    if not isinstance(value, list):
        errors.append(ValidationError(rel_path, "invalid_type", "'requires' must be an array"))
        return None
    if len(value) > MAX_REQUIRES:
        errors.append(
            ValidationError(
                rel_path,
                "too_many_items",
                f"'requires' may contain at most {MAX_REQUIRES} items",
            )
        )
        return None

    seen_ids: set[str] = set()
    validated: list[ReleaseDependency] = []
    for index, item in enumerate(value):
        if isinstance(item, str):
            target_id = _validate_requirement_target_id(item, "'requires'", rel_path, errors)
            if target_id is None:
                continue
            if mod_id is not None and target_id == mod_id:
                errors.append(
                    ValidationError(
                        rel_path, "self_dependency", f"mod '{mod_id}' cannot require itself"
                    )
                )
                continue
            if target_id in seen_ids:
                errors.append(
                    ValidationError(
                        rel_path,
                        "duplicate_entry",
                        f"'requires' contains duplicate entry {target_id!r}",
                    )
                )
                continue
            seen_ids.add(target_id)
            validated.append(target_id)
            continue

        if allow_ranged and isinstance(item, dict):
            item_label = f"'requires[{index}]'"
            has_item_error = False
            for missing_key in sorted(REQUIREMENT_OBJECT_REQUIRED_KEYS - item.keys()):
                errors.append(
                    ValidationError(
                        rel_path,
                        "missing_field",
                        f"missing required field 'requires[{index}].{missing_key}'",
                    )
                )
                has_item_error = True
            for unknown_key in sorted(item.keys() - REQUIREMENT_OBJECT_ALLOWED_KEYS):
                errors.append(
                    ValidationError(
                        rel_path,
                        "unknown_field",
                        f"unexpected field 'requires[{index}].{unknown_key}'",
                    )
                )
                has_item_error = True

            object_target_id: str | None = None
            if "id" in item:
                object_target_id = _validate_requirement_target_id(
                    item["id"], f"{item_label}.id", rel_path, errors
                )
                if object_target_id is None:
                    has_item_error = True

            raw_range = item.get("range")
            if "range" in item:
                parsed_range = parse_release_version_range(raw_range)
                if isinstance(parsed_range, str):
                    errors.append(
                        ValidationError(
                            rel_path,
                            "invalid_range",
                            f"'requires[{index}].range': {parsed_range}",
                        )
                    )
                    has_item_error = True

            if object_target_id is not None and mod_id is not None and object_target_id == mod_id:
                errors.append(
                    ValidationError(
                        rel_path, "self_dependency", f"mod '{mod_id}' cannot require itself"
                    )
                )
                has_item_error = True

            if object_target_id is not None:
                if object_target_id in seen_ids:
                    errors.append(
                        ValidationError(
                            rel_path,
                            "duplicate_entry",
                            f"'requires' contains duplicate entry {object_target_id!r}",
                        )
                    )
                    has_item_error = True
                else:
                    seen_ids.add(object_target_id)

            if has_item_error or object_target_id is None or not isinstance(raw_range, str):
                continue
            validated.append(
                ReleaseRequirement(mod_id=object_target_id, version_range=raw_range)
            )
            continue

        errors.append(
            ValidationError(
                rel_path,
                "invalid_requires" if allow_ranged else "invalid_slug",
                (
                    f"'requires[{index}]' must be a lowercase mod slug or an {{id, range}} object"
                    if allow_ranged
                    else f"'requires' entry {item!r} is not a valid lowercase slug"
                ),
            )
        )

    return tuple(validated)


def validate_required_features(
    value: object,
    rel_path: str,
    errors: list[ValidationError],
) -> tuple[str, ...] | None:
    if not isinstance(value, list):
        errors.append(
            ValidationError(rel_path, "invalid_type", "'required_features' must be an array")
        )
        return None
    if len(value) > MAX_REQUIRED_FEATURES:
        errors.append(
            ValidationError(
                rel_path,
                "too_many_items",
                f"'required_features' may contain at most {MAX_REQUIRED_FEATURES} items",
            )
        )
        return None

    seen: set[str] = set()
    validated: list[str] = []
    for index, item in enumerate(value):
        if (
            not isinstance(item, str)
            or len(item) == 0
            or len(item) > MAX_FEATURE_LENGTH
            or not all(0x20 <= ord(character) <= 0x7E for character in item)
            or FEATURE_PATTERN.fullmatch(item) is None
        ):
            errors.append(
                ValidationError(
                    rel_path,
                    "invalid_required_feature",
                    f"'required_features[{index}]' entry {item!r} is not a valid feature identifier",
                )
            )
            continue
        if item in seen:
            errors.append(
                ValidationError(
                    rel_path,
                    "duplicate_entry",
                    f"'required_features' contains duplicate entry {item!r}",
                )
            )
            continue
        if item not in SUPPORTED_REQUIRED_FEATURES:
            errors.append(
                ValidationError(
                    rel_path,
                    "unsupported_required_feature",
                    f"unsupported required feature '{item}'",
                )
            )
            continue
        seen.add(item)
        validated.append(item)
    return tuple(validated)


def validate_withdrawal_object(
    raw_withdrawal: object,
    release_version: str | None,
    rel_path: str,
    errors: list[ValidationError],
) -> WithdrawalInfo | None:
    if not isinstance(raw_withdrawal, dict):
        errors.append(
            ValidationError(
                rel_path,
                "invalid_withdrawal",
                "'withdrawal' must be an object with an explicit 'reason'",
            )
        )
        return None

    for missing_key in sorted(WITHDRAWAL_REQUIRED_KEYS - raw_withdrawal.keys()):
        errors.append(
            ValidationError(
                rel_path,
                "invalid_withdrawal",
                f"'withdrawal' missing required field '{missing_key}'",
            )
        )
    for unknown_key in sorted(raw_withdrawal.keys() - WITHDRAWAL_ALLOWED_KEYS):
        errors.append(
            ValidationError(
                rel_path,
                "unknown_field",
                f"unexpected field 'withdrawal.{unknown_key}'",
            )
        )

    reason_raw = raw_withdrawal.get("reason")
    if (
        not isinstance(reason_raw, str)
        or len(reason_raw.strip()) == 0
        or len(reason_raw) > MAX_WITHDRAWAL_REASON_LENGTH
    ):
        errors.append(
            ValidationError(
                rel_path,
                "invalid_withdrawal",
                f"'withdrawal.reason' must be a non-empty string (<= {MAX_WITHDRAWAL_REASON_LENGTH} chars)",
            )
        )
        valid_reason: str | None = None
    else:
        valid_reason = reason_raw

    valid_note: str | None = None
    if "note" in raw_withdrawal:
        note_raw = raw_withdrawal["note"]
        if (
            not isinstance(note_raw, str)
            or len(note_raw.strip()) == 0
            or len(note_raw) > MAX_WITHDRAWAL_NOTE_LENGTH
        ):
            errors.append(
                ValidationError(
                    rel_path,
                    "invalid_withdrawal",
                    f"'withdrawal.note' must be a non-empty string (<= {MAX_WITHDRAWAL_NOTE_LENGTH} chars)",
                )
            )
        else:
            valid_note = note_raw

    valid_superseded_by: str | None = None
    if "superseded_by" in raw_withdrawal:
        superseded_raw = raw_withdrawal["superseded_by"]
        if parse_canonical_version(superseded_raw) is None:
            errors.append(
                ValidationError(
                    rel_path,
                    "invalid_withdrawal",
                    "'withdrawal.superseded_by' must be a canonical MAJOR.MINOR.PATCH version",
                )
            )
        elif release_version is not None and superseded_raw == release_version:
            errors.append(
                ValidationError(
                    rel_path,
                    "invalid_withdrawal",
                    "'withdrawal.superseded_by' must not equal the withdrawn release version",
                )
            )
        else:
            assert isinstance(superseded_raw, str)
            valid_superseded_by = superseded_raw

    if valid_reason is None:
        return None
    return WithdrawalInfo(reason=valid_reason, note=valid_note, superseded_by=valid_superseded_by)


def validate_release_entry(
    raw_release: object,
    mod_id: str | None,
    rel_path: str,
    errors: list[ValidationError],
    *,
    allow_v2_requirements: bool = True,
) -> ReleaseRecord | None:
    if not isinstance(raw_release, dict):
        errors.append(
            ValidationError(rel_path, "invalid_release", "each release entry must be an object")
        )
        return None

    initial_error_count = len(errors)

    version_raw = raw_release.get("version")
    if parse_canonical_version(version_raw) is None:
        errors.append(
            ValidationError(
                rel_path,
                "invalid_version",
                "'version' must be canonical MAJOR.MINOR.PATCH (<= 32 ASCII bytes, uint64 components)",
            )
        )
        valid_version: str | None = None
    else:
        assert isinstance(version_raw, str)
        valid_version = version_raw

    sha256_raw = raw_release.get("sha256")
    if not isinstance(sha256_raw, str) or SHA256_PATTERN.fullmatch(sha256_raw) is None:
        errors.append(
            ValidationError(
                rel_path,
                "invalid_sha256",
                "'sha256' must be an exact 64-character lowercase hexadecimal digest",
            )
        )
        valid_sha256: str | None = None
    else:
        valid_sha256 = sha256_raw

    status_raw = raw_release.get("status")
    if status_raw == "active":
        return _validate_active_release(
            raw_release,
            valid_version,
            valid_sha256,
            mod_id,
            rel_path,
            initial_error_count,
            errors,
            allow_v2_requirements=allow_v2_requirements,
        )
    if status_raw == "withdrawn":
        return _validate_withdrawn_release(
            raw_release,
            valid_version,
            valid_sha256,
            rel_path,
            initial_error_count,
            errors,
        )

    errors.append(
        ValidationError(
            rel_path,
            "invalid_status",
            "'status' must be either 'active' or 'withdrawn'",
        )
    )
    return None


def _validate_active_release(
    raw_release: dict[str, object],
    valid_version: str | None,
    valid_sha256: str | None,
    mod_id: str | None,
    rel_path: str,
    initial_error_count: int,
    errors: list[ValidationError],
    *,
    allow_v2_requirements: bool = True,
) -> ReleaseRecord | None:
    allowed_keys = (
        ACTIVE_RELEASE_ALLOWED_KEYS
        if allow_v2_requirements
        else LEGACY_ACTIVE_RELEASE_ALLOWED_KEYS
    )
    for missing_key in sorted(ACTIVE_RELEASE_REQUIRED_KEYS - raw_release.keys()):
        errors.append(
            ValidationError(rel_path, "missing_field", f"missing required field '{missing_key}'")
        )
    for unknown_key in sorted(raw_release.keys() - allowed_keys):
        errors.append(
            ValidationError(rel_path, "unknown_field", f"unexpected field '{unknown_key}'")
        )

    valid_source_kind = SUPPORTED_SOURCE_KIND
    if allow_v2_requirements and "source_kind" in raw_release:
        raw_source_kind = raw_release["source_kind"]
        if not isinstance(raw_source_kind, str) or raw_source_kind != SUPPORTED_SOURCE_KIND:
            errors.append(
                ValidationError(
                    rel_path,
                    "unsupported_source_kind",
                    f"unsupported 'source_kind' {raw_source_kind!r}; only '{SUPPORTED_SOURCE_KIND}' is supported",
                )
            )
        else:
            valid_source_kind = raw_source_kind

    valid_repository = validate_repository_url(raw_release.get("repository"), rel_path, errors)

    commit_raw = raw_release.get("commit")
    if not isinstance(commit_raw, str) or COMMIT_SHA_PATTERN.fullmatch(commit_raw) is None:
        errors.append(
            ValidationError(
                rel_path,
                "unpinned_commit",
                "'commit' must be an exact 40-character lowercase hexadecimal Git SHA",
            )
        )
        valid_commit: str | None = None
    else:
        valid_commit = commit_raw

    valid_subdir: str | None = None
    if "subdir" in raw_release:
        valid_subdir = validate_subdir(raw_release["subdir"], rel_path, errors)

    valid_requires = validate_release_requires(
        raw_release.get("requires"),
        mod_id,
        rel_path,
        errors,
        allow_ranged=allow_v2_requirements,
    )

    valid_required_features: tuple[str, ...] = ()
    if allow_v2_requirements and "required_features" in raw_release:
        parsed_features = validate_required_features(
            raw_release["required_features"],
            rel_path,
            errors,
        )
        if parsed_features is not None:
            valid_required_features = parsed_features

    engine_min_raw = raw_release.get("engine_min")
    if parse_canonical_version(engine_min_raw) is None:
        errors.append(
            ValidationError(
                rel_path,
                "invalid_engine_min",
                "'engine_min' must be canonical MAJOR.MINOR.PATCH (<= 32 ASCII bytes, uint64 components)",
            )
        )
        valid_engine_min: str | None = None
    else:
        assert isinstance(engine_min_raw, str)
        valid_engine_min = engine_min_raw

    if len(errors) > initial_error_count:
        return None

    assert valid_version is not None
    assert valid_sha256 is not None
    assert valid_repository is not None
    assert valid_commit is not None
    assert valid_requires is not None
    assert valid_engine_min is not None
    return ReleaseRecord(
        version=valid_version,
        status="active",
        sha256=valid_sha256,
        source_kind=valid_source_kind,
        repository=valid_repository,
        commit=valid_commit,
        subdir=valid_subdir,
        requires=valid_requires,
        engine_min=valid_engine_min,
        required_features=valid_required_features,
    )


def _validate_withdrawn_release(
    raw_release: dict[str, object],
    valid_version: str | None,
    valid_sha256: str | None,
    rel_path: str,
    initial_error_count: int,
    errors: list[ValidationError],
) -> ReleaseRecord | None:
    for missing_key in sorted(WITHDRAWN_RELEASE_REQUIRED_KEYS - raw_release.keys()):
        errors.append(
            ValidationError(rel_path, "missing_field", f"missing required field '{missing_key}'")
        )

    for forbidden_key in sorted(raw_release.keys() & WITHDRAWN_FORBIDDEN_LOCATOR_KEYS):
        errors.append(
            ValidationError(
                rel_path,
                "withdrawn_live_locator",
                f"withdrawn release must not advertise live locator or install field '{forbidden_key}'",
            )
        )

    other_unknown = sorted(
        raw_release.keys() - WITHDRAWN_RELEASE_REQUIRED_KEYS - WITHDRAWN_FORBIDDEN_LOCATOR_KEYS
    )
    for unknown_key in other_unknown:
        errors.append(
            ValidationError(rel_path, "unknown_field", f"unexpected field '{unknown_key}'")
        )

    valid_withdrawal = validate_withdrawal_object(
        raw_release.get("withdrawal"),
        valid_version,
        rel_path,
        errors,
    )

    if len(errors) > initial_error_count:
        return None

    assert valid_version is not None
    assert valid_sha256 is not None
    assert valid_withdrawal is not None
    return ReleaseRecord(
        version=valid_version,
        status="withdrawn",
        sha256=valid_sha256,
        withdrawal=valid_withdrawal,
    )


def _is_path_inside(candidate_path: Path, container_path: Path) -> bool:
    raw_candidate = Path(os.path.abspath(candidate_path))
    raw_container = Path(os.path.abspath(container_path))
    if raw_candidate == raw_container or raw_candidate.is_relative_to(raw_container):
        return True
    resolved_candidate = candidate_path.resolve()
    resolved_container = container_path.resolve()
    return resolved_candidate == resolved_container or resolved_candidate.is_relative_to(
        resolved_container
    )


def _paths_alias(first: Path, second: Path) -> bool:
    raw_first = Path(os.path.abspath(first))
    raw_second = Path(os.path.abspath(second))
    if raw_first == raw_second:
        return True
    resolved_first = first.resolve()
    resolved_second = second.resolve()
    if resolved_first == resolved_second:
        return True
    if first.exists() and second.exists():
        try:
            return os.path.samefile(first, second)
        except OSError:
            return False
    return False


def check_external_pack_baseline_path(
    pack_baseline_path: Path,
    repo_root: Path,
    mods_dir: Path | None = None,
    packs_path: Path | None = None,
) -> ValidationError | None:
    if _is_path_inside(pack_baseline_path, repo_root):
        return ValidationError(
            str(pack_baseline_path),
            "pack_baseline_inside_candidate",
            "external pack baseline must reside outside the candidate repository",
        )
    if mods_dir is not None and _is_path_inside(pack_baseline_path, mods_dir):
        return ValidationError(
            str(pack_baseline_path),
            "pack_baseline_inside_candidate",
            "external pack baseline must reside outside the candidate mods directory",
        )
    if packs_path is not None and (
        _paths_alias(pack_baseline_path, packs_path)
        or _is_path_inside(pack_baseline_path, packs_path)
    ):
        return ValidationError(
            str(pack_baseline_path),
            "pack_baseline_aliases_candidate",
            "external pack baseline must not alias the candidate packs input",
        )
    return None


def check_external_pack_origins_path(
    pack_origins_path: Path,
    repo_root: Path,
    mods_dir: Path | None = None,
    packs_path: Path | None = None,
) -> ValidationError | None:
    if _is_path_inside(pack_origins_path, repo_root):
        return ValidationError(
            str(pack_origins_path),
            "pack_origins_inside_candidate",
            "external pack origins must reside outside the candidate repository",
        )
    if mods_dir is not None and _is_path_inside(pack_origins_path, mods_dir):
        return ValidationError(
            str(pack_origins_path),
            "pack_origins_inside_candidate",
            "external pack origins must reside outside the candidate mods directory",
        )
    if packs_path is not None and (
        _paths_alias(pack_origins_path, packs_path)
        or _is_path_inside(pack_origins_path, packs_path)
    ):
        return ValidationError(
            str(pack_origins_path),
            "pack_origins_aliases_candidate",
            "external pack origins must not alias the candidate packs input",
        )
    return None


def _load_pack_candidates_file(
    packs_path: Path,
) -> tuple[list[object] | None, list[ValidationError]]:
    packs_label = str(packs_path)
    try:
        parsed = load_strict_json_file(packs_path)
    except OSError as error:
        return None, [
            ValidationError(
                packs_label,
                "invalid_pack_candidates",
                f"unable to read candidate packs: {error}",
            )
        ]
    except UnicodeDecodeError as error:
        return None, [
            ValidationError(
                packs_label,
                "invalid_pack_candidates",
                f"candidate packs must be valid UTF-8: {error}",
            )
        ]
    except ValueError as error:
        return None, [
            ValidationError(
                packs_label,
                "invalid_pack_candidates",
                f"invalid candidate packs JSON: {error}",
            )
        ]

    if isinstance(parsed, dict):
        if any(key in parsed for key in ("mods", "reviewed_mods", "catalog")):
            return None, [
                ValidationError(
                    packs_label,
                    "shadow_mods_forbidden",
                    "candidate pack input must be a JSON array of flat packs and cannot supply a shadow mod list",
                )
            ]
        return None, [
            ValidationError(
                packs_label,
                "invalid_pack_candidates",
                "candidate pack input JSON root must be an array of flat pack objects",
            )
        ]

    if not isinstance(parsed, list):
        return None, [
            ValidationError(
                packs_label,
                "invalid_pack_candidates",
                "candidate pack input JSON root must be an array of flat pack objects",
            )
        ]

    shadow_errors: list[ValidationError] = []
    for index, item in enumerate(parsed):
        if isinstance(item, dict) and any(key in item for key in ("mods", "reviewed_mods")):
            shadow_errors.append(
                ValidationError(
                    f"{packs_label}:packs[{index}]",
                    "shadow_mods_forbidden",
                    "pack candidate cannot carry a shadow mod list",
                )
            )
    if shadow_errors:
        return None, shadow_errors

    return parsed, []


def _load_pack_baseline_file(
    pack_baseline_path: Path,
) -> tuple[AcceptedPackBaseline | None, list[ValidationError]]:
    from scripts.check_pack_default import parse_accepted_baseline

    baseline_label = str(pack_baseline_path)
    try:
        parsed = load_strict_json_file(pack_baseline_path)
    except OSError as error:
        return None, [
            ValidationError(
                baseline_label,
                "invalid_pack_baseline",
                f"unable to read pack baseline: {error}",
            )
        ]
    except UnicodeDecodeError as error:
        return None, [
            ValidationError(
                baseline_label,
                "invalid_pack_baseline",
                f"pack baseline must be valid UTF-8: {error}",
            )
        ]
    except ValueError as error:
        return None, [
            ValidationError(
                baseline_label,
                "invalid_pack_baseline",
                f"invalid pack baseline JSON: {error}",
            )
        ]

    baseline, pack_errors = parse_accepted_baseline(parsed)
    if pack_errors:
        return None, [
            ValidationError(
                f"{baseline_label}:{error.path}",
                error.code,
                error.message,
            )
            for error in pack_errors
        ]
    return baseline, []


def _load_pack_origins_file(
    pack_origins_path: Path,
) -> tuple[dict[str, str] | None, list[ValidationError]]:
    origins_label = str(pack_origins_path)
    try:
        parsed = load_strict_json_file(pack_origins_path)
    except OSError as error:
        return None, [
            ValidationError(
                origins_label,
                "invalid_pack_origins",
                f"unable to read approved pack origins: {error}",
            )
        ]
    except UnicodeDecodeError as error:
        return None, [
            ValidationError(
                origins_label,
                "invalid_pack_origins",
                f"approved pack origins must be valid UTF-8: {error}",
            )
        ]
    except ValueError as error:
        return None, [
            ValidationError(
                origins_label,
                "invalid_pack_origins",
                f"invalid approved pack origins JSON: {error}",
            )
        ]

    if not isinstance(parsed, dict) or not all(
        isinstance(key, str) and isinstance(value, str) for key, value in parsed.items()
    ):
        return None, [
            ValidationError(
                origins_label,
                "invalid_pack_origins",
                "approved pack origins JSON root must be an object mapping pack id to HTTPS repository URL",
            )
        ]
    return parsed, []


def _detect_pack_member_cycle(
    pinned_releases: Mapping[str, ReleaseRecord],
) -> list[str] | None:
    visit_state: dict[str, int] = {}
    stack: list[str] = []

    def visit(mod_id: str) -> list[str] | None:
        visit_state[mod_id] = 1
        stack.append(mod_id)
        for dependency_id in pinned_releases[mod_id].required_mod_ids:
            if dependency_id not in pinned_releases:
                continue
            state = visit_state.get(dependency_id, 0)
            if state == 1:
                cycle_start = stack.index(dependency_id)
                return stack[cycle_start:] + [dependency_id]
            if state == 0:
                found = visit(dependency_id)
                if found is not None:
                    return found
        stack.pop()
        visit_state[mod_id] = 2
        return None

    for mod_id in sorted(pinned_releases):
        if visit_state.get(mod_id, 0) == 0:
            cycle = visit(mod_id)
            if cycle is not None:
                return cycle
    return None


def _check_pack_member_compatibility(
    packs: Collection[FlatPackDefault],
    active_releases: Mapping[tuple[str, str], ReleaseRecord],
    withdrawn_releases: Collection[tuple[str, str]],
    unrepresentable_releases: Collection[tuple[str, str]],
) -> list[ValidationError]:
    errors: list[ValidationError] = []
    for pack in packs:
        pack_id = pack.pack_id
        pack_version = pack.version
        members = pack.members
        pack_label = f"pack:{pack_id}@{pack_version}"

        pinned_releases: dict[str, ReleaseRecord] = {}
        for index, member in enumerate(members):
            member_id = member.member_id
            member_version = member.version
            member_origin = member.reviewed_origin
            member_sha256 = member.sha256
            member_key = (member_id, member_version)
            member_label = f"{pack_label}.members[{index}]"

            if member_key in withdrawn_releases:
                errors.append(
                    ValidationError(
                        member_label,
                        "withdrawn_pack_member",
                        f"pack '{pack_id}@{pack_version}' pins withdrawn mod release '{member_id}@{member_version}'",
                    )
                )
                continue
            if member_key in unrepresentable_releases:
                errors.append(
                    ValidationError(
                        member_label,
                        "unrepresentable_pack_member",
                        f"pack '{pack_id}@{pack_version}' pins '{member_id}@{member_version}' whose wire facts cannot be represented without guessing",
                    )
                )
                continue

            active_release = active_releases.get(member_key)
            if active_release is None:
                errors.append(
                    ValidationError(
                        member_label,
                        "unknown_member_version",
                        f"pack '{pack_id}@{pack_version}' pins '{member_id}@{member_version}' which is not an active reviewed release in the validated history",
                    )
                )
                continue

            if (
                member_origin.repository != active_release.repository
                or member_origin.commit != active_release.commit
                or member_origin.subdir != active_release.source_directory
            ):
                errors.append(
                    ValidationError(
                        member_label,
                        "member_origin_mismatch",
                        f"pack '{pack_id}@{pack_version}' member '{member_id}@{member_version}' origin does not match validated active release history",
                    )
                )
            if member_sha256 != active_release.sha256:
                errors.append(
                    ValidationError(
                        member_label,
                        "member_digest_mismatch",
                        f"pack '{pack_id}@{pack_version}' member '{member_id}@{member_version}' sha256 does not match validated active release history",
                    )
                )
            pinned_releases[member_id] = active_release

        for member in members:
            member_id = member.member_id
            member_version = member.version
            release = pinned_releases.get(member_id)
            if release is None:
                continue
            for requirement in release.requires:
                dependency_id = (
                    requirement if isinstance(requirement, str) else requirement.mod_id
                )
                pinned_dependency = pinned_releases.get(dependency_id)
                if pinned_dependency is None:
                    errors.append(
                        ValidationError(
                            pack_label,
                            "incompatible_pack_members",
                            f"pack '{pack_id}@{pack_version}' pins '{member_id}@{member_version}' which requires '{dependency_id}', but '{dependency_id}' is not pinned in the pack",
                        )
                    )
                    continue
                if isinstance(requirement, ReleaseRequirement):
                    parsed_range = parse_release_version_range(requirement.version_range)
                    parsed_dep_version = parse_canonical_version(pinned_dependency.version)
                    if (
                        not isinstance(parsed_range, ReleaseVersionRange)
                        or parsed_dep_version is None
                        or not parsed_range.contains(parsed_dep_version)
                    ):
                        errors.append(
                            ValidationError(
                                pack_label,
                                "incompatible_member_range",
                                f"pack '{pack_id}@{pack_version}' pins '{member_id}@{member_version}' which requires "
                                f"'{dependency_id}' matching {requirement.version_range!r}, "
                                f"but the pack pins '{dependency_id}@{pinned_dependency.version}'",
                            )
                        )

        cycle = _detect_pack_member_cycle(pinned_releases)
        if cycle is not None:
            errors.append(
                ValidationError(
                    pack_label,
                    "pack_member_dependency_cycle",
                    f"pack '{pack_id}@{pack_version}' pins a cyclic dependency closure: {' -> '.join(cycle)}",
                )
            )
    return errors


def _validate_pack_binding(
    catalog: NormalizedCatalog,
    candidate_packs: list[object],
    accepted_pack_baseline: AcceptedPackBaseline | None,
    resolved_pack_origins: Mapping[str, str],
    packs_label: str,
) -> tuple[AdvisoryCatalogSnapshot | None, list[ValidationError]]:
    from scripts.check_pack_default import (
        ReviewedModRelease,
        ReviewedOrigin,
        check_pack_defaults,
    )

    reviewed_mods: list[ReviewedModRelease] = []
    active_releases: dict[tuple[str, str], ReleaseRecord] = {}
    withdrawn_releases: set[tuple[str, str]] = set()
    unrepresentable_releases: set[tuple[str, str]] = set()

    for mod in catalog.sorted_mods():
        for release in mod.sorted_releases():
            release_key = (mod.mod_id, release.version)
            if release.is_withdrawn:
                withdrawn_releases.add(release_key)
                continue
            has_unsupported_feature = any(
                feature not in SUPPORTED_REQUIRED_FEATURES
                for feature in release.required_features
            )
            if (
                not release.is_active
                or release.source_kind != SUPPORTED_SOURCE_KIND
                or release.repository is None
                or release.commit is None
                or has_unsupported_feature
                or len(release.extra_technical_fields) > 0
            ):
                unrepresentable_releases.add(release_key)
                continue
            bare_requires = tuple(
                entry for entry in release.requires if isinstance(entry, str)
            )
            ranged_requires = tuple(
                (entry.mod_id, entry.version_range)
                for entry in release.requires
                if isinstance(entry, ReleaseRequirement)
            )
            active_releases[release_key] = release
            reviewed_mods.append(
                ReviewedModRelease(
                    mod_id=mod.mod_id,
                    version=release.version,
                    name=mod.name,
                    reviewed_origin=ReviewedOrigin(
                        repository=release.repository,
                        commit=release.commit,
                        subdir=release.source_directory,
                    ),
                    sha256=release.sha256,
                    requires=bare_requires,
                    ranged_requires=ranged_requires,
                    required_features=release.required_features,
                )
            )

    errors: list[ValidationError] = []

    for pack_index, raw_pack in enumerate(candidate_packs):
        if not isinstance(raw_pack, Mapping):
            continue
        raw_members = raw_pack.get("members")
        if not isinstance(raw_members, list):
            continue
        for member_index, raw_member in enumerate(raw_members):
            if not isinstance(raw_member, Mapping):
                continue
            member_id = raw_member.get("id")
            member_version = raw_member.get("version")
            if not isinstance(member_id, str) or not isinstance(member_version, str):
                continue
            member_key = (member_id, member_version)
            member_path = f"{packs_label}:packs[{pack_index}].members[{member_index}]"
            if member_key in withdrawn_releases:
                errors.append(
                    ValidationError(
                        member_path,
                        "withdrawn_pack_member",
                        f"candidate pack member '{member_id}@{member_version}' refers to a withdrawn mod release",
                    )
                )
            elif member_key in unrepresentable_releases:
                errors.append(
                    ValidationError(
                        member_path,
                        "unrepresentable_pack_member",
                        f"candidate pack member '{member_id}@{member_version}' has wire facts that cannot be represented without guessing",
                    )
                )

    pack_result = check_pack_defaults(
        reviewed_mods=reviewed_mods,
        candidate_packs=candidate_packs,
        accepted_baseline=accepted_pack_baseline,
        reviewed_pack_origins=resolved_pack_origins,
    )
    for pack_error in pack_result.errors:
        errors.append(
            ValidationError(
                f"{packs_label}:{pack_error.path}",
                pack_error.code,
                pack_error.message,
            )
        )

    compatibility_errors: list[ValidationError] = []
    if pack_result.advisory_catalog is not None:
        compatibility_errors = _check_pack_member_compatibility(
            pack_result.advisory_catalog.packs,
            active_releases,
            withdrawn_releases,
            unrepresentable_releases,
        )
    elif accepted_pack_baseline is not None:
        compatibility_errors = _check_pack_member_compatibility(
            accepted_pack_baseline.packs,
            active_releases,
            withdrawn_releases,
            unrepresentable_releases,
        )
    seen_pack_errors = {(error.code, error.message) for error in errors}
    for compatibility_error in compatibility_errors:
        error_key = (compatibility_error.code, compatibility_error.message)
        if error_key not in seen_pack_errors:
            seen_pack_errors.add(error_key)
            errors.append(compatibility_error)

    if errors or pack_result.advisory_catalog is None:
        return None, errors
    return pack_result.advisory_catalog, []


@dataclass(frozen=True, slots=True)
class _PackChoicesInputs:
    candidate_pack_choices: list[object] | None = None
    accepted_history: AcceptedPackChoicesHistory | None = None
    explicit_origins: Mapping[str, str] | None = None
    explicit_origins_failed: bool = False


@dataclass(frozen=True, slots=True)
class _SubmissionOverlayRequest:
    submission_path: Path | None = None
    author_input_path: Path | None = None
    repository: str | None = None
    commit: str | None = None
    subdir: str | None = None
    sources: Mapping[str, Path] | None = None
    mod_metadata_path: Path | None = None

    @property
    def is_requested(self) -> bool:
        return (
            self.submission_path is not None
            or self.author_input_path is not None
            or self.repository is not None
            or self.commit is not None
            or self.subdir is not None
            or self.sources is not None
            or self.mod_metadata_path is not None
        )


def _load_pack_choices_inputs(
    *,
    resolved_root: Path,
    resolved_mods_dir: Path,
    pack_choices_path: Path | None,
    pack_choices_history_path: Path | None,
    pack_choices_origins: Mapping[str, str] | None,
    pack_choices_origins_path: Path | None,
    baseline_path: Path | None,
    approved_origins_path: Path | None,
    packs_path: Path | None,
    pack_baseline_path: Path | None,
    pack_origins_path: Path | None,
) -> tuple[_PackChoicesInputs, list[ValidationError]]:
    from scripts.check_pack_choices import (
        check_external_pack_choices_history_path,
        load_pack_choices_candidates_file,
        load_pack_choices_history_file,
    )

    errors: list[ValidationError] = []
    candidate_pack_choices: list[object] | None = None
    accepted_history: AcceptedPackChoicesHistory | None = None
    explicit_origins: Mapping[str, str] | None = None
    explicit_origins_failed = False

    if pack_choices_path is None:
        errors.append(
            ValidationError(
                "--pack-choices",
                "missing_pack_choices_candidates",
                "nested pack choices opt-in validation requires '--pack-choices' candidate input",
            )
        )
    elif _is_path_inside(pack_choices_path, resolved_mods_dir):
        errors.append(
            ValidationError(
                str(pack_choices_path),
                "pack_choices_inside_mods_dir",
                "candidate pack choices file must reside outside the mods/ directory",
            )
        )
    else:
        conflicting_inputs: tuple[tuple[str, str, Path | None], ...] = (
            ("baseline_aliases_pack_choices_candidate", "external mod baseline", baseline_path),
            (
                "approved_origins_aliases_pack_choices_candidate",
                "external approved mod origins",
                approved_origins_path,
            ),
            ("packs_aliases_pack_choices_candidate", "flat candidate packs", packs_path),
            ("pack_baseline_aliases_pack_choices_candidate", "external flat pack baseline", pack_baseline_path),
            ("pack_origins_aliases_pack_choices_candidate", "external flat pack origins", pack_origins_path),
        )
        for error_code, label, other_path in conflicting_inputs:
            if other_path is not None and _paths_alias(other_path, pack_choices_path):
                errors.append(
                    ValidationError(
                        str(other_path),
                        error_code,
                        f"{label} must not alias the candidate pack choices input",
                    )
                )
        loaded_choices, choice_load_errors = load_pack_choices_candidates_file(pack_choices_path)
        errors.extend(choice_load_errors)
        candidate_pack_choices = loaded_choices

    if pack_choices_history_path is not None:
        history_boundary = check_external_pack_choices_history_path(
            pack_choices_history_path,
            resolved_root,
            resolved_mods_dir,
            pack_choices_path,
        )
        if history_boundary is not None:
            errors.append(history_boundary)
        else:
            for other_label, other_path in (
                ("external mod baseline", baseline_path),
                ("external approved mod origins", approved_origins_path),
                ("flat candidate packs", packs_path),
                ("external flat pack baseline", pack_baseline_path),
                ("external flat pack origins", pack_origins_path),
            ):
                if other_path is not None and _paths_alias(pack_choices_history_path, other_path):
                    errors.append(
                        ValidationError(
                            str(pack_choices_history_path),
                            "pack_choices_history_aliases_input",
                            f"external pack choices history must not alias {other_label}",
                        )
                    )
            loaded_history, history_errors = load_pack_choices_history_file(
                pack_choices_history_path
            )
            errors.extend(history_errors)
            accepted_history = loaded_history

    if pack_choices_origins is not None and pack_choices_origins_path is not None:
        explicit_origins_failed = True
        errors.append(
            ValidationError(
                "--pack-choices-origins",
                "conflicting_pack_choices_origins",
                "supply either 'pack_choices_origins' or 'pack_choices_origins_path', not both",
            )
        )
    elif pack_choices_origins_path is not None:
        origins_boundary = check_external_pack_origins_path(
            pack_choices_origins_path,
            resolved_root,
            resolved_mods_dir,
            pack_choices_path,
        )
        if origins_boundary is not None:
            explicit_origins_failed = True
            errors.append(origins_boundary)
        elif pack_choices_history_path is not None and _paths_alias(
            pack_choices_origins_path, pack_choices_history_path
        ):
            explicit_origins_failed = True
            errors.append(
                ValidationError(
                    str(pack_choices_origins_path),
                    "pack_choices_origins_aliases_history",
                    "external pack choices origins must not alias external pack choices history",
                )
            )
        else:
            loaded_origins, origins_errors = _load_pack_origins_file(pack_choices_origins_path)
            errors.extend(origins_errors)
            if loaded_origins is None:
                explicit_origins_failed = True
            else:
                explicit_origins = loaded_origins
    elif pack_choices_origins is not None:
        if not isinstance(pack_choices_origins, Mapping) or not all(
            isinstance(key, str) and isinstance(value, str)
            for key, value in pack_choices_origins.items()
        ):
            explicit_origins_failed = True
            errors.append(
                ValidationError(
                    "pack_choices_origins",
                    "invalid_pack_origins",
                    "'pack_choices_origins' must map pack ids to HTTPS repository URLs",
                )
            )
        else:
            explicit_origins = dict(pack_choices_origins)

    if (
        explicit_origins is None
        and pack_choices_history_path is None
        and not explicit_origins_failed
    ):
        errors.append(
            ValidationError(
                "--pack-choices-origins",
                "missing_pack_choices_origins",
                "nested pack choices opt-in validation requires external approved pack origins or an external accepted pack choices history",
            )
        )

    return (
        _PackChoicesInputs(
            candidate_pack_choices=candidate_pack_choices,
            accepted_history=accepted_history,
            explicit_origins=explicit_origins,
            explicit_origins_failed=explicit_origins_failed,
        ),
        errors,
    )


def _resolve_pack_choices_binding(
    *,
    catalog: NormalizedCatalog,
    pack_choices_inputs: _PackChoicesInputs,
    packs_label: str,
    resolved_approved_origins: object | None,
    pack_advisory: AdvisoryCatalogSnapshot | None,
    accepted_pack_baseline: AcceptedPackBaseline | None,
    explicit_pack_origins: Mapping[str, str] | None,
) -> tuple[AdvisoryPackChoicesCatalog | None, list[ValidationError]]:
    from scripts.check_pack_choices import validate_pack_choices_binding

    assert pack_choices_inputs.candidate_pack_choices is not None
    if pack_choices_inputs.explicit_origins is not None:
        resolved_pack_origins: Mapping[str, str] | None = pack_choices_inputs.explicit_origins
    elif pack_choices_inputs.accepted_history is not None:
        resolved_pack_origins = pack_choices_inputs.accepted_history.origin_map()
    else:
        resolved_pack_origins = None

    prior_pack_origins: dict[str, str] = {}
    if accepted_pack_baseline is not None:
        prior_pack_origins.update(accepted_pack_baseline.origin_map())
    if explicit_pack_origins is not None:
        prior_pack_origins.update(explicit_pack_origins)
    if pack_advisory is not None:
        for flat_pack in pack_advisory.packs:
            prior_pack_origins.setdefault(
                flat_pack.pack_id, flat_pack.reviewed_origin.repository
            )

    approved_mod_origins = (
        resolved_approved_origins if isinstance(resolved_approved_origins, Mapping) else None
    )
    return validate_pack_choices_binding(
        catalog,
        pack_choices_inputs.candidate_pack_choices,
        accepted_choices_history=pack_choices_inputs.accepted_history,
        resolved_pack_origins=resolved_pack_origins,
        approved_mod_origins=approved_mod_origins,
        packs_label=packs_label,
        prior_pack_origins=prior_pack_origins if prior_pack_origins else None,
    )


def _validate_submission_overlay_paths(
    request: _SubmissionOverlayRequest,
    *,
    resolved_mods_dir: Path,
    baseline_path: Path | None,
    approved_origins_path: Path | None,
    packs_path: Path | None,
    pack_baseline_path: Path | None = None,
    pack_origins_path: Path | None = None,
    pack_choices_path: Path | None = None,
    pack_choices_history_path: Path | None = None,
    pack_choices_origins_path: Path | None = None,
    verify_sources: Mapping[str, Path] | None = None,
) -> list[ValidationError]:
    errors: list[ValidationError] = []
    if request.submission_path is None:
        errors.append(
            ValidationError(
                "--submission",
                "missing_submission",
                "opt-in submission validation requires '--submission' input",
            )
        )
        return errors

    candidate_files: tuple[tuple[str, Path | None], ...] = (
        ("submission", request.submission_path),
        ("submission author input", request.author_input_path),
        ("submission mod metadata", request.mod_metadata_path),
    )
    for first_index, (first_label, first_path) in enumerate(candidate_files):
        if first_path is None:
            continue
        for second_label, second_path in candidate_files[first_index + 1 :]:
            if second_path is not None and _paths_alias(first_path, second_path):
                errors.append(
                    ValidationError(
                        str(first_path),
                        "submission_aliases_input",
                        f"{first_label} must not alias {second_label}",
                    )
                )

    source_stores: list[tuple[str, Path]] = []
    if request.sources is not None:
        source_stores.extend(sorted(request.sources.items()))
    if verify_sources is not None:
        source_stores.extend(sorted(verify_sources.items()))

    for label, candidate_path in candidate_files:
        if candidate_path is None:
            continue
        if _is_path_inside(candidate_path, resolved_mods_dir):
            errors.append(
                ValidationError(
                    str(candidate_path),
                    "submission_inside_mods_dir",
                    f"{label} file must reside outside the mods/ directory",
                )
            )
        for other_label, other_path in (
            ("external mod baseline", baseline_path),
            ("external approved mod origins", approved_origins_path),
            ("flat candidate packs", packs_path),
            ("external flat pack baseline", pack_baseline_path),
            ("external flat pack origins", pack_origins_path),
            ("candidate pack choices", pack_choices_path),
            ("external pack choices history", pack_choices_history_path),
            ("external pack choices origins", pack_choices_origins_path),
        ):
            if other_path is not None and _paths_alias(candidate_path, other_path):
                errors.append(
                    ValidationError(
                        str(candidate_path),
                        "submission_aliases_input",
                        f"{label} must not alias {other_label}",
                    )
                )
        for source_url, source_dir in source_stores:
            if _is_path_inside(candidate_path, source_dir):
                errors.append(
                    ValidationError(
                        str(candidate_path),
                        "submission_aliases_input",
                        f"{label} must not reside inside bound source store for '{source_url}'",
                    )
                )
    return errors


def _validate_source_store_bindings(
    submission_sources: Mapping[str, Path] | None,
    verify_sources: Mapping[str, Path] | None,
) -> list[ValidationError]:
    if submission_sources is None and verify_sources is None:
        return []
    from scripts.release_origins import validate_canonical_repository

    errors: list[ValidationError] = []
    for flag_name, source_map in (
        ("--submission-source", submission_sources),
        ("--verify-source", verify_sources),
    ):
        if source_map is None:
            continue
        for repository_url in sorted(source_map):
            if validate_canonical_repository(repository_url) is None:
                errors.append(
                    ValidationError(
                        flag_name,
                        "invalid_repository",
                        f"source URL {repository_url!r} must be a canonical HTTPS Git repository URL",
                    )
                )

    if submission_sources is not None and verify_sources is not None:
        for shared_url in sorted(set(submission_sources) & set(verify_sources)):
            if not _paths_alias(submission_sources[shared_url], verify_sources[shared_url]):
                errors.append(
                    ValidationError(
                        "--verify-source",
                        "conflicting_source_binding",
                        f"source URL '{shared_url}' is bound to conflicting local Git directories between '--submission-source' and '--verify-source'",
                    )
                )
    return errors


def _apply_submission_overlay(
    request: _SubmissionOverlayRequest,
    *,
    catalog: NormalizedCatalog,
    resolved_approved_origins: object | None,
    baseline_catalog: NormalizedCatalog | None,
    authorized_withdrawals: frozenset[tuple[str, str]],
) -> tuple[NormalizedCatalog, ValidatedSubmissionRecord | None, list[ValidationError]]:
    from scripts.check_submission import (
        ReviewedOrigin as SubmissionReviewedOrigin,
        check_submission_with_history,
        load_mod_metadata_file,
    )

    assert request.submission_path is not None
    new_mod_metadata = None
    if request.mod_metadata_path is not None:
        loaded_metadata, metadata_errors = load_mod_metadata_file(
            request.mod_metadata_path
        )
        if metadata_errors:
            return catalog, None, list(metadata_errors)
        new_mod_metadata = loaded_metadata

    submission_origin: SubmissionReviewedOrigin | None = None
    if (
        request.repository is not None
        or request.commit is not None
        or request.subdir is not None
    ):
        submission_origin = SubmissionReviewedOrigin(
            repository="" if request.repository is None else request.repository,
            commit="" if request.commit is None else request.commit,
            subdir=request.subdir,
        )

    approved_origins_map = (
        resolved_approved_origins if isinstance(resolved_approved_origins, Mapping) else None
    )
    sources_map = dict(request.sources) if request.sources is not None else {}
    submission_result = check_submission_with_history(
        request.submission_path,
        request.author_input_path,
        submission_origin,
        sources_map,
        catalog,
        approved_origins=approved_origins_map,
        baseline=baseline_catalog,
        new_mod_metadata=new_mod_metadata,
        allowed_withdrawals=authorized_withdrawals,
    )
    if not submission_result.is_valid or submission_result.history is None:
        return catalog, None, list(submission_result.errors)
    return submission_result.history, submission_result.record, []


def _verify_v2_active_sources(
    catalog: NormalizedCatalog,
    verify_sources: Mapping[str, Path],
    *,
    baseline_path: Path | None,
    approved_origins: Mapping[str, object] | None = None,
) -> tuple[V2SourceVerificationResult | None, list[ValidationError]]:
    from scripts.verify_source import verify_v2_catalog_sources

    if baseline_path is None:
        return None, [
            ValidationError(
                "--baseline",
                "missing_baseline",
                "v2 active Git-source verification requires a prior immutable external '--baseline' catalog",
            )
        ]

    verification = verify_v2_catalog_sources(
        catalog,
        verify_sources,
        approved_origins=approved_origins,
    )
    return verification, list(verification.errors)


def check_external_baseline_path(
    baseline_path: Path,
    repo_root: Path,
    mods_dir: Path | None = None,
) -> ValidationError | None:
    if _is_path_inside(baseline_path, repo_root):
        return ValidationError(
            str(baseline_path),
            "baseline_inside_candidate",
            "external baseline must reside outside the candidate repository",
        )
    if mods_dir is not None and _is_path_inside(baseline_path, mods_dir):
        return ValidationError(
            str(baseline_path),
            "baseline_inside_candidate",
            "external baseline must reside outside the candidate mods directory",
        )
    return None


def check_external_origins_path(
    origins_path: Path,
    repo_root: Path,
    mods_dir: Path | None = None,
) -> ValidationError | None:
    if _is_path_inside(origins_path, repo_root):
        return ValidationError(
            str(origins_path),
            "approved_origins_inside_candidate",
            "external approved origins must reside outside the candidate repository",
        )
    if mods_dir is not None and _is_path_inside(origins_path, mods_dir):
        return ValidationError(
            str(origins_path),
            "approved_origins_inside_candidate",
            "external approved origins must reside outside the candidate mods directory",
        )
    return None


def load_approved_origins_file(
    origins_path: Path,
) -> tuple[dict[str, object] | None, list[ValidationError]]:
    origins_label = str(origins_path)
    try:
        parsed = load_strict_json_file(origins_path)
    except OSError as error:
        return None, [
            ValidationError(
                origins_label,
                "invalid_approved_origins",
                f"unable to read approved origins: {error}",
            )
        ]
    except UnicodeDecodeError as error:
        return None, [
            ValidationError(
                origins_label,
                "invalid_approved_origins",
                f"approved origins must be valid UTF-8: {error}",
            )
        ]
    except ValueError as error:
        return None, [
            ValidationError(
                origins_label,
                "invalid_approved_origins",
                f"invalid approved origins JSON: {error}",
            )
        ]

    if not isinstance(parsed, dict):
        return None, [
            ValidationError(
                origins_label,
                "invalid_approved_origins",
                "approved origins JSON root must be an object mapping mod id to origin",
            )
        ]
    return parsed, []


def bootstrap_approved_origins_from_baseline(
    baseline: NormalizedCatalog,
) -> tuple[dict[str, dict[str, object]], list[ValidationError]]:
    bootstrapped: dict[str, dict[str, object]] = {}
    errors: list[ValidationError] = []

    for mod in baseline.sorted_mods():
        active_origins: set[tuple[str, str, str | None]] = set()
        for release in mod.sorted_releases():
            if not release.is_active:
                continue
            if release.repository is None:
                continue
            active_origins.add(
                (release.source_kind, release.repository, release.source_directory)
            )
        if not active_origins:
            continue
        if len(active_origins) > 1:
            errors.append(
                ValidationError(
                    "baseline",
                    "invalid_baseline",
                    f"baseline mod '{mod.mod_id}' has conflicting active origins",
                )
            )
            continue
        source_kind, repository, source_directory = next(iter(active_origins))
        entry: dict[str, object] = {
            "source_kind": source_kind,
            "repository": repository,
        }
        if source_directory is not None:
            entry["subdir"] = source_directory
        bootstrapped[mod.mod_id] = entry

    return bootstrapped, errors


_BRACKETED_ERROR_PATTERN = re.compile(
    r"\A(?P<subject>.+?) \[(?P<code>[a-z0-9_]+)\]: (?P<message>.+)\Z"
)
_ORIGIN_SUBJECT_MOD_PATTERN = re.compile(r"\Amod '(?P<mod_id>[a-z][a-z0-9-]*)'(?:\Z| )")


def validate_catalog_origins(
    catalog: NormalizedCatalog,
    approved_origins: object,
    manifest_paths: Mapping[str, str] | None = None,
) -> list[ValidationError]:
    from scripts.release_origins import validate_release_origins

    raw_errors = validate_release_origins(catalog.to_v2_dict(), approved_origins)
    errors: list[ValidationError] = []
    for raw_error in raw_errors:
        matched = _BRACKETED_ERROR_PATTERN.fullmatch(raw_error)
        if matched is None:
            errors.append(ValidationError("approved_origins", "origin_validation_error", raw_error))
            continue
        subject = matched.group("subject")
        code = matched.group("code")
        message = matched.group("message")
        mod_match = _ORIGIN_SUBJECT_MOD_PATTERN.match(subject)
        if mod_match is not None:
            mod_id = mod_match.group("mod_id")
            path = (
                manifest_paths.get(mod_id, f"mods/{mod_id}.json")
                if manifest_paths is not None
                else f"mods/{mod_id}.json"
            )
            errors.append(ValidationError(path, code, f"{subject}: {message}"))
        else:
            errors.append(ValidationError(subject, code, message))
    return errors


def parse_withdrawal_authorizations(
    specifications: Collection[str],
) -> tuple[frozenset[tuple[str, str]], list[ValidationError]]:
    authorized: set[tuple[str, str]] = set()
    errors: list[ValidationError] = []
    for specification in specifications:
        if "@" not in specification:
            errors.append(
                ValidationError(
                    "--allow-withdrawal",
                    "invalid_withdrawal_authorization",
                    f"authorization {specification!r} must use '<mod-id>@<MAJOR.MINOR.PATCH>' format",
                )
            )
            continue
        mod_id, version = specification.split("@", 1)
        if (
            len(mod_id) > MAX_ID_LENGTH
            or SLUG_PATTERN.fullmatch(mod_id) is None
            or parse_canonical_version(version) is None
        ):
            errors.append(
                ValidationError(
                    "--allow-withdrawal",
                    "invalid_withdrawal_authorization",
                    f"authorization {specification!r} must use a valid mod slug and canonical version",
                )
            )
            continue
        authorized.add((mod_id, version))
    return frozenset(authorized), errors


def _parse_baseline_v1_mod(
    raw_mod: object,
    baseline_label: str,
    seen_ids: set[str],
    errors: list[ValidationError],
) -> ModHistory | None:
    if not isinstance(raw_mod, dict):
        errors.append(
            ValidationError(
                baseline_label, "invalid_baseline", "each baseline mod entry must be an object"
            )
        )
        return None

    local_errors: list[ValidationError] = []
    for missing_key in sorted(V1_INDEX_MOD_REQUIRED_KEYS - raw_mod.keys()):
        local_errors.append(
            ValidationError(
                baseline_label, "invalid_baseline", f"baseline mod missing '{missing_key}'"
            )
        )
    for unknown_key in sorted(raw_mod.keys() - V1_INDEX_MOD_ALLOWED_KEYS):
        local_errors.append(
            ValidationError(
                baseline_label,
                "invalid_baseline",
                f"baseline mod unexpected field '{unknown_key}'",
            )
        )

    mod_id = raw_mod.get("id")
    if (
        not isinstance(mod_id, str)
        or len(mod_id) > MAX_ID_LENGTH
        or SLUG_PATTERN.fullmatch(mod_id) is None
        or mod_id in RESERVED_MOD_IDS
    ):
        local_errors.append(
            ValidationError(
                baseline_label, "invalid_baseline", f"baseline has invalid mod id {mod_id!r}"
            )
        )
        valid_mod_id: str | None = None
    elif mod_id in seen_ids:
        local_errors.append(
            ValidationError(
                baseline_label, "invalid_baseline", f"baseline has duplicate mod id '{mod_id}'"
            )
        )
        valid_mod_id = None
    else:
        seen_ids.add(mod_id)
        valid_mod_id = mod_id

    valid_name = validate_non_empty_text(
        raw_mod.get("name"), "name", MAX_NAME_LENGTH, baseline_label, local_errors
    )
    valid_description = validate_non_empty_text(
        raw_mod.get("description"),
        "description",
        MAX_DESCRIPTION_LENGTH,
        baseline_label,
        local_errors,
    )
    valid_tags = validate_slug_list(
        raw_mod.get("tags"), "tags", MAX_TAGS, MAX_TAG_LENGTH, baseline_label, local_errors
    )

    synthetic_release: dict[str, object] = {
        "version": raw_mod.get("version"),
        "status": "active",
        "repository": raw_mod.get("repository"),
        "commit": raw_mod.get("commit"),
        "requires": raw_mod.get("requires"),
        "engine_min": raw_mod.get("engine_min"),
        "sha256": raw_mod.get("sha256"),
    }
    if "subdir" in raw_mod:
        synthetic_release["subdir"] = raw_mod["subdir"]

    release = validate_release_entry(
        synthetic_release,
        valid_mod_id,
        baseline_label,
        local_errors,
        allow_v2_requirements=False,
    )
    if local_errors:
        errors.extend(
            ValidationError(baseline_label, "invalid_baseline", error.message)
            for error in local_errors
        )
        return None

    assert valid_mod_id is not None
    assert valid_name is not None
    assert valid_description is not None
    assert valid_tags is not None
    assert release is not None
    return ModHistory(
        schema_version=V1_FORMAT_VERSION,
        mod_id=valid_mod_id,
        name=valid_name,
        description=valid_description,
        authors=(),
        tags=valid_tags,
        releases=(release,),
    )


def _parse_baseline_v2_mod(
    raw_mod: object,
    baseline_label: str,
    seen_ids: set[str],
    errors: list[ValidationError],
) -> ModHistory | None:
    if not isinstance(raw_mod, dict):
        errors.append(
            ValidationError(
                baseline_label, "invalid_baseline", "each baseline mod entry must be an object"
            )
        )
        return None

    local_errors: list[ValidationError] = []
    for missing_key in sorted(V2_INDEX_MOD_REQUIRED_KEYS - raw_mod.keys()):
        local_errors.append(
            ValidationError(
                baseline_label, "invalid_baseline", f"baseline mod missing '{missing_key}'"
            )
        )
    for unknown_key in sorted(raw_mod.keys() - V2_INDEX_MOD_REQUIRED_KEYS):
        local_errors.append(
            ValidationError(
                baseline_label,
                "invalid_baseline",
                f"baseline mod unexpected field '{unknown_key}'",
            )
        )

    mod_id = raw_mod.get("id")
    if (
        not isinstance(mod_id, str)
        or len(mod_id) > MAX_ID_LENGTH
        or SLUG_PATTERN.fullmatch(mod_id) is None
        or mod_id in RESERVED_MOD_IDS
    ):
        local_errors.append(
            ValidationError(
                baseline_label, "invalid_baseline", f"baseline has invalid mod id {mod_id!r}"
            )
        )
        valid_mod_id: str | None = None
    elif mod_id in seen_ids:
        local_errors.append(
            ValidationError(
                baseline_label, "invalid_baseline", f"baseline has duplicate mod id '{mod_id}'"
            )
        )
        valid_mod_id = None
    else:
        seen_ids.add(mod_id)
        valid_mod_id = mod_id

    valid_name = validate_non_empty_text(
        raw_mod.get("name"), "name", MAX_NAME_LENGTH, baseline_label, local_errors
    )
    valid_description = validate_non_empty_text(
        raw_mod.get("description"),
        "description",
        MAX_DESCRIPTION_LENGTH,
        baseline_label,
        local_errors,
    )
    valid_tags = validate_slug_list(
        raw_mod.get("tags"), "tags", MAX_TAGS, MAX_TAG_LENGTH, baseline_label, local_errors
    )

    raw_releases = raw_mod.get("releases")
    releases: list[ReleaseRecord] = []
    seen_versions: set[str] = set()
    if not isinstance(raw_releases, list) or len(raw_releases) == 0:
        local_errors.append(
            ValidationError(
                baseline_label, "invalid_baseline", "'releases' must be a non-empty array"
            )
        )
    else:
        for raw_release in raw_releases:
            release = validate_release_entry(
                raw_release, valid_mod_id, baseline_label, local_errors
            )
            if release is None:
                continue
            if release.version in seen_versions:
                local_errors.append(
                    ValidationError(
                        baseline_label,
                        "invalid_baseline",
                        f"baseline mod '{valid_mod_id}' has duplicate release version '{release.version}'",
                    )
                )
                continue
            seen_versions.add(release.version)
            releases.append(release)

    if local_errors:
        errors.extend(
            ValidationError(baseline_label, "invalid_baseline", error.message)
            for error in local_errors
        )
        return None

    assert valid_mod_id is not None
    assert valid_name is not None
    assert valid_description is not None
    assert valid_tags is not None
    sorted_releases = tuple(sorted(releases, key=lambda item: item.version_key))
    return ModHistory(
        schema_version=V2_FORMAT_VERSION,
        mod_id=valid_mod_id,
        name=valid_name,
        description=valid_description,
        authors=(),
        tags=valid_tags,
        releases=sorted_releases,
    )


def load_baseline_catalog(
    baseline_path: Path,
) -> tuple[NormalizedCatalog | None, list[ValidationError]]:
    baseline_label = str(baseline_path)
    try:
        parsed = load_strict_json_file(baseline_path)
    except (OSError, ValueError) as error:
        return None, [
            ValidationError(
                baseline_label, "invalid_baseline", f"failed to read baseline JSON: {error}"
            )
        ]

    if not isinstance(parsed, dict):
        return None, [
            ValidationError(baseline_label, "invalid_baseline", "baseline root must be an object")
        ]

    errors: list[ValidationError] = []
    for missing_key in sorted(INDEX_ROOT_REQUIRED_KEYS - parsed.keys()):
        errors.append(
            ValidationError(baseline_label, "invalid_baseline", f"baseline missing '{missing_key}'")
        )
    for unknown_key in sorted(parsed.keys() - INDEX_ROOT_ALLOWED_KEYS):
        errors.append(
            ValidationError(
                baseline_label, "invalid_baseline", f"baseline has unexpected field '{unknown_key}'"
            )
        )

    if parsed.get("format") != INDEX_FORMAT:
        errors.append(
            ValidationError(
                baseline_label,
                "invalid_baseline",
                f"baseline 'format' must be '{INDEX_FORMAT}'",
            )
        )

    format_version = parsed.get("format_version")
    if not is_strict_int(format_version) or format_version not in (
        V1_FORMAT_VERSION,
        V2_FORMAT_VERSION,
    ):
        errors.append(
            ValidationError(
                baseline_label,
                "invalid_baseline",
                "baseline 'format_version' must be integer 1 or 2",
            )
        )

    raw_mods = parsed.get("mods")
    if not isinstance(raw_mods, list):
        errors.append(
            ValidationError(baseline_label, "invalid_baseline", "baseline 'mods' must be an array")
        )
        return None, errors

    if errors:
        return None, errors

    seen_ids: set[str] = set()
    mods: list[ModHistory] = []
    parser = (
        _parse_baseline_v1_mod if format_version == V1_FORMAT_VERSION else _parse_baseline_v2_mod
    )
    for raw_mod in raw_mods:
        parsed_mod = parser(raw_mod, baseline_label, seen_ids, errors)
        if parsed_mod is not None:
            mods.append(parsed_mod)

    if errors:
        return None, errors

    sorted_mods = tuple(sorted(mods, key=lambda mod: mod.mod_id))
    return NormalizedCatalog(format_version=V2_FORMAT_VERSION, mods=sorted_mods), []


def _active_field_differences(
    baseline_release: ReleaseRecord,
    candidate_release: ReleaseRecord,
) -> list[str]:
    changed_fields: list[str] = []
    if baseline_release.sha256 != candidate_release.sha256:
        changed_fields.append("sha256")
    if baseline_release.source_kind != candidate_release.source_kind:
        changed_fields.append("source_kind")
    if baseline_release.repository != candidate_release.repository:
        changed_fields.append("repository")
    if baseline_release.commit != candidate_release.commit:
        changed_fields.append("commit")
    if baseline_release.source_directory != candidate_release.source_directory:
        changed_fields.append("subdir")
    if baseline_release.requires != candidate_release.requires:
        changed_fields.append("requires")
    if baseline_release.required_features != candidate_release.required_features:
        changed_fields.append("required_features")
    if baseline_release.engine_min != candidate_release.engine_min:
        changed_fields.append("engine_min")
    if baseline_release.extra_technical_fields != candidate_release.extra_technical_fields:
        changed_fields.append("extra_technical_fields")
    return changed_fields


def compare_against_baseline(
    candidate: NormalizedCatalog,
    baseline: NormalizedCatalog,
    allowed_withdrawals: frozenset[tuple[str, str]] = frozenset(),
    manifest_paths: Mapping[str, str] | None = None,
) -> list[ValidationError]:
    errors: list[ValidationError] = []
    candidate_by_id = {mod.mod_id: mod for mod in candidate.mods}
    baseline_release_keys: set[tuple[str, str]] = set()

    for baseline_mod in baseline.sorted_mods():
        rel_path = (
            manifest_paths.get(baseline_mod.mod_id, f"mods/{baseline_mod.mod_id}.json")
            if manifest_paths is not None
            else f"mods/{baseline_mod.mod_id}.json"
        )
        candidate_mod = candidate_by_id.get(baseline_mod.mod_id)
        candidate_releases = (
            {release.version: release for release in candidate_mod.releases}
            if candidate_mod is not None
            else {}
        )

        for baseline_release in baseline_mod.sorted_releases():
            release_key = (baseline_mod.mod_id, baseline_release.version)
            baseline_release_keys.add(release_key)
            release_label = f"{baseline_mod.mod_id}@{baseline_release.version}"

            candidate_release = candidate_releases.get(baseline_release.version)
            if candidate_release is None:
                detail = (
                    " (withdrawal requires an explicit tombstone, not deletion)"
                    if release_key in allowed_withdrawals
                    else ""
                )
                errors.append(
                    ValidationError(
                        rel_path,
                        "missing_history",
                        f"accepted release '{release_label}' is missing from candidate history{detail}",
                    )
                )
                continue

            if baseline_release.is_active and candidate_release.is_active:
                changed = _active_field_differences(baseline_release, candidate_release)
                if changed:
                    changed_display = ", ".join(changed)
                    errors.append(
                        ValidationError(
                            rel_path,
                            "rewritten_history",
                            f"accepted release '{release_label}' modified immutable technical field(s): {changed_display}",
                        )
                    )
                continue

            if baseline_release.is_active and candidate_release.is_withdrawn:
                if baseline_release.sha256 != candidate_release.sha256:
                    errors.append(
                        ValidationError(
                            rel_path,
                            "rewritten_history",
                            f"withdrawn tombstone for '{release_label}' altered locked sha256",
                        )
                    )
                if release_key not in allowed_withdrawals:
                    errors.append(
                        ValidationError(
                            rel_path,
                            "unauthorized_withdrawal",
                            f"withdrawal of accepted release '{release_label}' requires explicit maintainer authorization",
                        )
                    )
                continue

            if baseline_release.is_withdrawn and candidate_release.is_active:
                errors.append(
                    ValidationError(
                        rel_path,
                        "withdrawn_reactivation",
                        f"withdrawn release '{release_label}' cannot be reactivated or promoted",
                    )
                )
                continue

            if (
                baseline_release.sha256 != candidate_release.sha256
                or baseline_release.withdrawal != candidate_release.withdrawal
            ):
                errors.append(
                    ValidationError(
                        rel_path,
                        "rewritten_history",
                        f"accepted withdrawn tombstone '{release_label}' modified immutable digest or withdrawal metadata",
                    )
                )

    for candidate_mod in candidate.sorted_mods():
        rel_path = (
            manifest_paths.get(candidate_mod.mod_id, f"mods/{candidate_mod.mod_id}.json")
            if manifest_paths is not None
            else f"mods/{candidate_mod.mod_id}.json"
        )
        for candidate_release in candidate_mod.sorted_releases():
            release_key = (candidate_mod.mod_id, candidate_release.version)
            if release_key not in baseline_release_keys and candidate_release.is_withdrawn:
                if release_key not in allowed_withdrawals:
                    release_label = f"{candidate_mod.mod_id}@{candidate_release.version}"
                    errors.append(
                        ValidationError(
                            rel_path,
                            "unauthorized_withdrawal",
                            f"new withdrawn tombstone '{release_label}' requires explicit maintainer authorization",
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


_EXCLUSION_TARGET_PATTERN = re.compile(
    r"\A(?P<mod_id>[^@\s]+)(?:@(?P<version>[^\s]+))? \[(?P<code>[a-z0-9_]+)\]: (?P<message>.+)\Z"
)


def _project_v1_via_legacy(
    catalog: NormalizedCatalog,
    manifest_paths: Mapping[str, str] | None = None,
    *,
    report_missing_catalog_deps: bool = True,
    allow_v2_only_exclusions: bool = False,
) -> tuple[tuple[HubManifest, ...], tuple[str, ...], list[ValidationError]]:
    from scripts.legacy_projection import project_legacy

    v1_index, exclusions = project_legacy(catalog.to_v2_dict())
    mods_by_id = {mod.mod_id: mod for mod in catalog.sorted_mods()}

    def path_for(mod_id: str) -> str:
        if manifest_paths is not None and mod_id in manifest_paths:
            return manifest_paths[mod_id]
        return f"mods/{mod_id}.json"

    projected_manifests: list[HubManifest] = []
    projected_ids: set[str] = set()
    raw_projected_mods = v1_index.get("mods", [])
    assert isinstance(raw_projected_mods, list)
    for raw_mod in raw_projected_mods:
        assert isinstance(raw_mod, Mapping)
        mod_id = raw_mod["id"]
        version = raw_mod["version"]
        assert isinstance(mod_id, str) and isinstance(version, str)
        mod = mods_by_id[mod_id]
        release = next(item for item in mod.releases if item.version == version)
        assert release.is_v1_representable
        assert release.repository is not None
        assert release.commit is not None
        assert release.engine_min is not None
        projected_ids.add(mod_id)
        projected_manifests.append(
            HubManifest(
                schema_version=V1_FORMAT_VERSION,
                mod_id=mod.mod_id,
                version=release.version,
                name=mod.name,
                description=mod.description,
                authors=mod.authors,
                repository=release.repository,
                commit=release.commit,
                subdir=release.subdir,
                requires=release.bare_requires,
                engine_min=release.engine_min,
                tags=mod.tags,
                sha256=release.sha256,
            )
        )

    exclusions_by_mod: dict[str, list[tuple[str, str]]] = {}
    for entry in exclusions:
        matched = _EXCLUSION_TARGET_PATTERN.fullmatch(entry)
        if matched is None:
            continue
        exclusions_by_mod.setdefault(matched.group("mod_id"), []).append(
            (matched.group("code"), matched.group("message"))
        )

    errors: list[ValidationError] = []
    had_unprojectable_mod = False
    for mod_id in sorted(mods_by_id):
        if mod_id in projected_ids:
            continue
        mod = mods_by_id[mod_id]
        if not any(release.is_active for release in mod.releases):
            continue

        mod_exclusions = exclusions_by_mod.get(mod_id, [])
        cycle_item = next((item for item in mod_exclusions if item[0] == "dependency_cycle"), None)
        withdrawn_dep = next(
            (item for item in mod_exclusions if item[0] == "withdrawn_dependency"), None
        )
        missing_dep = next(
            (item for item in mod_exclusions if item[0] == "missing_dependency"), None
        )
        if cycle_item is not None:
            had_unprojectable_mod = True
            errors.append(ValidationError(path_for(mod_id), "dependency_cycle", cycle_item[1]))
        elif withdrawn_dep is not None:
            had_unprojectable_mod = True
            errors.append(
                ValidationError(path_for(mod_id), "dangling_dependency", withdrawn_dep[1])
            )
        elif missing_dep is not None:
            had_unprojectable_mod = True
            if report_missing_catalog_deps:
                errors.append(
                    ValidationError(path_for(mod_id), "dangling_dependency", missing_dep[1])
                )
        else:
            non_withdrawn_codes = [code for code, _message in mod_exclusions if code != "withdrawn"]
            if (
                allow_v2_only_exclusions
                and non_withdrawn_codes
                and all(code in V2_ONLY_LEGACY_EXCLUSION_CODES for code in non_withdrawn_codes)
            ):
                continue
            had_unprojectable_mod = True
            message = (
                mod_exclusions[0][1]
                if mod_exclusions
                else f"mod '{mod_id}' has no v1-representable active release"
            )
            errors.append(
                ValidationError(path_for(mod_id), "unrepresentable_v1_projection", message)
            )

    if errors or had_unprojectable_mod:
        return (), tuple(exclusions), errors
    return tuple(projected_manifests), tuple(exclusions), []


def project_v1_manifests(
    catalog: NormalizedCatalog,
    manifest_paths: Mapping[str, str] | None = None,
    *,
    report_missing_catalog_deps: bool = True,
    allow_v2_only_exclusions: bool = False,
) -> tuple[tuple[HubManifest, ...], list[ValidationError]]:
    projected, _exclusions, errors = _project_v1_via_legacy(
        catalog,
        manifest_paths,
        report_missing_catalog_deps=report_missing_catalog_deps,
        allow_v2_only_exclusions=allow_v2_only_exclusions,
    )
    return projected, errors


def _validate_keys(
    raw_object: dict[str, object],
    required_keys: frozenset[str],
    allowed_keys: frozenset[str],
    rel_path: str,
    errors: list[ValidationError],
) -> None:
    for key in sorted(required_keys - raw_object.keys()):
        errors.append(ValidationError(rel_path, "missing_field", f"missing required field '{key}'"))
    for key in sorted(raw_object.keys() - allowed_keys):
        errors.append(ValidationError(rel_path, "unknown_field", f"unexpected field '{key}'"))


def _validate_common_mod_fields(
    parsed: dict[str, object],
    manifest_path: Path,
    rel_path: str,
    errors: list[ValidationError],
) -> tuple[str | None, str | None, str | None, tuple[str, ...] | None, tuple[str, ...] | None]:
    if "$schema" in parsed and (
        not isinstance(parsed["$schema"], str) or len(parsed["$schema"].strip()) == 0
    ):
        errors.append(ValidationError(rel_path, "invalid_schema_ref", "'$schema' must be non-empty"))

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

    valid_name = validate_non_empty_text(
        parsed.get("name"), "name", MAX_NAME_LENGTH, rel_path, errors
    )
    valid_description = validate_non_empty_text(
        parsed.get("description"), "description", MAX_DESCRIPTION_LENGTH, rel_path, errors
    )
    valid_authors = _validate_authors(parsed.get("authors"), rel_path, errors)
    valid_tags = validate_slug_list(
        parsed.get("tags"), "tags", MAX_TAGS, MAX_TAG_LENGTH, rel_path, errors
    )
    return valid_mod_id, valid_name, valid_description, valid_authors, valid_tags


def _validate_v1_manifest_object(
    parsed: dict[str, object],
    manifest_path: Path,
    rel_path: str,
) -> tuple[HubManifest | None, list[ValidationError]]:
    errors: list[ValidationError] = []
    _validate_keys(parsed, REQUIRED_KEYS, ALLOWED_KEYS, rel_path, errors)
    valid_mod_id, valid_name, valid_description, valid_authors, valid_tags = (
        _validate_common_mod_fields(parsed, manifest_path, rel_path, errors)
    )

    version = parsed.get("version")
    if not is_valid_legacy_v1_semver(version):
        errors.append(
            ValidationError(
                rel_path,
                "invalid_version",
                f"'version' must be a valid semantic version (<= {MAX_LEGACY_V1_VERSION_LENGTH} ASCII chars)",
            )
        )
        valid_version: str | None = None
    else:
        assert isinstance(version, str)
        valid_version = version

    valid_repository = validate_repository_url(parsed.get("repository"), rel_path, errors)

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
        valid_subdir = validate_subdir(parsed["subdir"], rel_path, errors)

    valid_requires = validate_slug_list(
        parsed.get("requires"), "requires", MAX_REQUIRES, MAX_ID_LENGTH, rel_path, errors
    )
    if valid_mod_id is not None and valid_requires is not None and valid_mod_id in valid_requires:
        errors.append(
            ValidationError(
                rel_path, "self_dependency", f"mod '{valid_mod_id}' cannot require itself"
            )
        )

    engine_min = parsed.get("engine_min")
    if not is_valid_legacy_v1_semver(engine_min):
        errors.append(
            ValidationError(
                rel_path,
                "invalid_engine_min",
                f"'engine_min' must be a valid semantic version (<= {MAX_LEGACY_V1_VERSION_LENGTH} ASCII chars)",
            )
        )
        valid_engine_min: str | None = None
    else:
        assert isinstance(engine_min, str)
        valid_engine_min = engine_min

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


def _v1_manifest_to_mod_history(
    manifest: HubManifest,
    rel_path: str,
) -> tuple[ModHistory | None, list[ValidationError]]:
    errors: list[ValidationError] = []
    if parse_canonical_version(manifest.version) is None:
        errors.append(
            ValidationError(
                rel_path,
                "invalid_version",
                "'version' must be canonical MAJOR.MINOR.PATCH (<= 32 ASCII bytes, uint64 components) for v2 catalog emission",
            )
        )
    if parse_canonical_version(manifest.engine_min) is None:
        errors.append(
            ValidationError(
                rel_path,
                "invalid_engine_min",
                "'engine_min' must be canonical MAJOR.MINOR.PATCH (<= 32 ASCII bytes, uint64 components) for v2 catalog emission",
            )
        )
    if errors:
        return None, errors

    release = ReleaseRecord(
        version=manifest.version,
        status="active",
        sha256=manifest.sha256,
        repository=manifest.repository,
        commit=manifest.commit,
        subdir=manifest.subdir,
        requires=manifest.requires,
        engine_min=manifest.engine_min,
    )
    return (
        ModHistory(
            schema_version=SCHEMA_VERSION,
            mod_id=manifest.mod_id,
            name=manifest.name,
            description=manifest.description,
            authors=manifest.authors,
            tags=manifest.tags,
            releases=(release,),
        ),
        [],
    )


def _validate_v2_manifest_object(
    parsed: dict[str, object],
    manifest_path: Path,
    rel_path: str,
) -> tuple[ModHistory | None, list[ValidationError]]:
    errors: list[ValidationError] = []
    _validate_keys(parsed, V2_REQUIRED_KEYS, V2_ALLOWED_KEYS, rel_path, errors)
    valid_mod_id, valid_name, valid_description, valid_authors, valid_tags = (
        _validate_common_mod_fields(parsed, manifest_path, rel_path, errors)
    )

    raw_releases = parsed.get("releases")
    releases: list[ReleaseRecord] = []
    seen_versions: set[str] = set()
    if not isinstance(raw_releases, list) or len(raw_releases) == 0:
        errors.append(
            ValidationError(rel_path, "invalid_releases", "'releases' must be a non-empty array")
        )
    else:
        for raw_release in raw_releases:
            release = validate_release_entry(raw_release, valid_mod_id, rel_path, errors)
            if release is None:
                continue
            if release.version in seen_versions:
                mod_label = valid_mod_id or manifest_path.stem
                errors.append(
                    ValidationError(
                        rel_path,
                        "duplicate_version",
                        f"mod '{mod_label}' claims duplicate release version '{release.version}'",
                    )
                )
                continue
            seen_versions.add(release.version)
            releases.append(release)

        for release in releases:
            if (
                release.withdrawal is not None
                and release.withdrawal.superseded_by is not None
                and release.withdrawal.superseded_by not in seen_versions
            ):
                errors.append(
                    ValidationError(
                        rel_path,
                        "invalid_withdrawal",
                        f"'withdrawal.superseded_by' version '{release.withdrawal.superseded_by}' does not exist in mod '{valid_mod_id or manifest_path.stem}'",
                    )
                )

    if errors:
        return None, errors

    assert valid_mod_id is not None
    assert valid_name is not None
    assert valid_description is not None
    assert valid_authors is not None
    assert valid_tags is not None

    sorted_releases = tuple(sorted(releases, key=lambda item: item.version_key))
    return (
        ModHistory(
            schema_version=V2_SCHEMA_VERSION,
            mod_id=valid_mod_id,
            name=valid_name,
            description=valid_description,
            authors=valid_authors,
            tags=valid_tags,
            releases=sorted_releases,
        ),
        [],
    )


def _load_manifest_entry(
    manifest_path: Path,
    repo_root: Path,
) -> tuple[HubManifest | None, ModHistory | None, list[ValidationError]]:
    rel_path = (
        manifest_path.relative_to(repo_root).as_posix()
        if manifest_path.is_relative_to(repo_root)
        else manifest_path.name
    )

    try:
        parsed: object = load_strict_json_file(manifest_path)
    except (OSError, ValueError) as error:
        return (
            None,
            None,
            [ValidationError(rel_path, "invalid_json", f"failed to parse JSON: {error}")],
        )

    if not isinstance(parsed, dict):
        return (
            None,
            None,
            [ValidationError(rel_path, "invalid_root", "manifest root must be an object")],
        )

    schema_version = parsed.get("schema_version")
    if not is_strict_int(schema_version) or schema_version not in SUPPORTED_SCHEMA_VERSIONS:
        return (
            None,
            None,
            [
                ValidationError(
                    rel_path,
                    "invalid_schema_version",
                    f"'schema_version' must be integer {SCHEMA_VERSION} or {V2_SCHEMA_VERSION}",
                )
            ],
        )

    if schema_version == SCHEMA_VERSION:
        manifest, errors = _validate_v1_manifest_object(parsed, manifest_path, rel_path)
        return manifest, None, errors
    history, errors = _validate_v2_manifest_object(parsed, manifest_path, rel_path)
    return None, history, errors


def validate_mod_manifest_file(
    manifest_path: Path,
    repo_root: Path,
) -> tuple[ModHistory | None, list[ValidationError]]:
    rel_path = (
        manifest_path.relative_to(repo_root).as_posix()
        if manifest_path.is_relative_to(repo_root)
        else manifest_path.name
    )
    manifest, history, errors = _load_manifest_entry(manifest_path, repo_root)
    if errors:
        return None, errors
    if history is not None:
        return history, []
    assert manifest is not None
    return _v1_manifest_to_mod_history(manifest, rel_path)


def validate_manifest_file(
    manifest_path: Path,
    repo_root: Path,
) -> tuple[HubManifest | None, list[ValidationError]]:
    rel_path = (
        manifest_path.relative_to(repo_root).as_posix()
        if manifest_path.is_relative_to(repo_root)
        else manifest_path.name
    )
    try:
        parsed: object = load_strict_json_file(manifest_path)
    except (OSError, ValueError) as error:
        return None, [ValidationError(rel_path, "invalid_json", f"failed to parse JSON: {error}")]

    if not isinstance(parsed, dict):
        return None, [ValidationError(rel_path, "invalid_root", "manifest root must be an object")]

    schema_version = parsed.get("schema_version")
    if not is_strict_int(schema_version) or schema_version != SCHEMA_VERSION:
        return None, [
            ValidationError(
                rel_path,
                "invalid_schema_version",
                f"'schema_version' must be integer {SCHEMA_VERSION}",
            )
        ]

    return _validate_v1_manifest_object(parsed, manifest_path, rel_path)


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


def _release_satisfies_v2_dependency(
    dependency: ReleaseDependency,
    candidate_release: ReleaseRecord,
) -> bool:
    if isinstance(dependency, str):
        return True
    parsed_range = parse_release_version_range(dependency.version_range)
    parsed_version = parse_canonical_version(candidate_release.version)
    return (
        isinstance(parsed_range, ReleaseVersionRange)
        and parsed_version is not None
        and parsed_range.contains(parsed_version)
    )


def _matching_active_releases(
    dependency: ReleaseDependency,
    active_mods: Mapping[str, tuple[ReleaseRecord, ...]],
) -> tuple[ReleaseRecord, ...]:
    target_id = dependency if isinstance(dependency, str) else dependency.mod_id
    candidates = active_mods.get(target_id, ())
    return tuple(
        candidate
        for candidate in candidates
        if _release_satisfies_v2_dependency(dependency, candidate)
    )


def _dependency_sort_key(dependency: ReleaseDependency) -> tuple[str, str]:
    if isinstance(dependency, str):
        return (dependency, "")
    return (dependency.mod_id, dependency.version_range)


def _format_dependency_spec(dependency: ReleaseDependency) -> str:
    if isinstance(dependency, str):
        return dependency
    return f"{dependency.mod_id} {dependency.version_range}"


def _blocking_dependencies_for_release(
    release_key: tuple[str, str],
    matching_by_release: Mapping[
        tuple[str, str],
        tuple[tuple[ReleaseDependency, tuple[ReleaseRecord, ...]], ...],
    ],
    feasible_releases: set[tuple[str, str]],
) -> tuple[tuple[ReleaseDependency, tuple[ReleaseRecord, ...]], ...]:
    blocking: list[tuple[ReleaseDependency, tuple[ReleaseRecord, ...]]] = []
    for dependency, matching in sorted(
        matching_by_release.get(release_key, ()),
        key=lambda item: _dependency_sort_key(item[0]),
    ):
        dep_id = dependency if isinstance(dependency, str) else dependency.mod_id
        if any((dep_id, candidate.version) in feasible_releases for candidate in matching):
            continue
        blocking.append((dependency, matching))
    return tuple(blocking)


def _format_cycle_path(cycle_nodes: tuple[tuple[str, str], ...]) -> str:
    labels = [f"{node_mod}@{node_version}" for node_mod, node_version in cycle_nodes]
    if len(labels) <= MAX_CYCLE_DIAGNOSTIC_NODES + 1:
        return " -> ".join(labels)
    head = labels[:MAX_CYCLE_DIAGNOSTIC_NODES]
    omitted = len(labels) - MAX_CYCLE_DIAGNOSTIC_NODES - 1
    return f"{' -> '.join(head)} -> ... ({omitted} more) -> {labels[-1]}"


def _find_unavoidable_release_cycle(
    start_mod: str,
    active_mods: Mapping[str, tuple[ReleaseRecord, ...]],
    matching_by_release: Mapping[
        tuple[str, str],
        tuple[tuple[ReleaseDependency, tuple[ReleaseRecord, ...]], ...],
    ],
    feasible_releases: set[tuple[str, str]],
) -> tuple[tuple[str, str], ...] | None:
    visit_state: dict[tuple[str, str], int] = {}
    path_stack: list[tuple[str, str]] = []
    frame_stack: list[tuple[tuple[str, str], tuple[tuple[str, str], ...], int]] = []

    def blocking_neighbors(node_key: tuple[str, str]) -> tuple[tuple[str, str], ...]:
        seen: set[tuple[str, str]] = set()
        neighbors: list[tuple[str, str]] = []
        for dependency, matching in _blocking_dependencies_for_release(
            node_key,
            matching_by_release,
            feasible_releases,
        ):
            dep_id = dependency if isinstance(dependency, str) else dependency.mod_id
            for candidate in matching:
                candidate_key = (dep_id, candidate.version)
                if candidate_key not in seen:
                    seen.add(candidate_key)
                    neighbors.append(candidate_key)
        return tuple(neighbors)

    for start_release in active_mods[start_mod]:
        start_key = (start_mod, start_release.version)
        if start_key in feasible_releases or visit_state.get(start_key, 0) != 0:
            continue
        visit_state[start_key] = 1
        path_stack.append(start_key)
        frame_stack.append((start_key, blocking_neighbors(start_key), 0))

        while frame_stack:
            node_key, neighbors, next_index = frame_stack[-1]
            if next_index >= len(neighbors):
                frame_stack.pop()
                path_stack.pop()
                visit_state[node_key] = 2
                continue

            frame_stack[-1] = (node_key, neighbors, next_index + 1)
            neighbor_key = neighbors[next_index]
            neighbor_state = visit_state.get(neighbor_key, 0)
            if neighbor_state == 1:
                cycle_start = path_stack.index(neighbor_key)
                return tuple([*path_stack[cycle_start:], neighbor_key])
            if neighbor_state == 0:
                visit_state[neighbor_key] = 1
                path_stack.append(neighbor_key)
                frame_stack.append((neighbor_key, blocking_neighbors(neighbor_key), 0))

    return None


def _summarize_blocking_dependencies(
    mod_id: str,
    active_releases: tuple[ReleaseRecord, ...],
    matching_by_release: Mapping[
        tuple[str, str],
        tuple[tuple[ReleaseDependency, tuple[ReleaseRecord, ...]], ...],
    ],
    feasible_releases: set[tuple[str, str]],
) -> str:
    specs = sorted(
        {
            _format_dependency_spec(dependency)
            for release in active_releases
            for dependency, _matching in _blocking_dependencies_for_release(
                (mod_id, release.version),
                matching_by_release,
                feasible_releases,
            )
        }
    )
    if not specs:
        return ""
    if len(specs) <= MAX_BLOCKING_DIAGNOSTIC_ITEMS:
        return f" (unsatisfiable dependency chain via {', '.join(specs)})"
    shown = ", ".join(specs[:MAX_BLOCKING_DIAGNOSTIC_ITEMS])
    remaining = len(specs) - MAX_BLOCKING_DIAGNOSTIC_ITEMS
    return f" (unsatisfiable dependency chain via {shown}, and {remaining} more)"


def _validate_catalog_dependency_targets(
    mods_by_id: dict[str, ModHistory],
    manifest_paths: dict[str, str],
) -> list[ValidationError]:
    errors: list[ValidationError] = []
    reported: set[tuple[str, str]] = set()
    mods_with_dangling_error: set[str] = set()
    active_mods: dict[str, tuple[ReleaseRecord, ...]] = {}
    withdrawn_only_ids: set[str] = set()

    for mod_id in sorted(mods_by_id):
        mod = mods_by_id[mod_id]
        active_releases = tuple(release for release in mod.sorted_releases() if release.is_active)
        if active_releases:
            active_mods[mod_id] = active_releases
        else:
            withdrawn_only_ids.add(mod_id)

        for release in active_releases:
            for dependency_id in release.required_mod_ids:
                if dependency_id not in mods_by_id and (mod_id, dependency_id) not in reported:
                    reported.add((mod_id, dependency_id))
                    mods_with_dangling_error.add(mod_id)
                    errors.append(
                        ValidationError(
                            manifest_paths[mod_id],
                            "dangling_dependency",
                            f"required mod '{dependency_id}' does not exist in the hub",
                        )
                    )

    matching_by_release: dict[
        tuple[str, str],
        tuple[tuple[ReleaseDependency, tuple[ReleaseRecord, ...]], ...],
    ] = {}
    for mod_id, active_releases in active_mods.items():
        for release in active_releases:
            matching_by_release[(mod_id, release.version)] = tuple(
                (dependency, _matching_active_releases(dependency, active_mods))
                for dependency in release.requires
            )

    for mod_id, active_releases in sorted(active_mods.items()):
        if all(
            any(dep_id in withdrawn_only_ids for dep_id in release.required_mod_ids)
            for release in active_releases
        ):
            withdrawn_deps = sorted(
                {
                    dep_id
                    for release in active_releases
                    for dep_id in release.required_mod_ids
                    if dep_id in withdrawn_only_ids
                }
            )
            mods_with_dangling_error.add(mod_id)
            for dep_id in withdrawn_deps:
                errors.append(
                    ValidationError(
                        manifest_paths[mod_id],
                        "dangling_dependency",
                        f"required mod '{dep_id}' has only withdrawn releases",
                    )
                )
            continue

        if all(
            any(
                isinstance(dependency, ReleaseRequirement)
                and dependency.mod_id in active_mods
                and not matching
                for dependency, matching in matching_by_release[(mod_id, release.version)]
            )
            for release in active_releases
        ):
            unsatisfied_ranges = sorted(
                {
                    (dependency.mod_id, dependency.version_range)
                    for release in active_releases
                    for dependency, matching in matching_by_release[(mod_id, release.version)]
                    if isinstance(dependency, ReleaseRequirement)
                    and dependency.mod_id in active_mods
                    and not matching
                }
            )
            mods_with_dangling_error.add(mod_id)
            for dep_id, raw_range in unsatisfied_ranges:
                errors.append(
                    ValidationError(
                        manifest_paths[mod_id],
                        "dangling_dependency",
                        f"no active release of required mod '{dep_id}' satisfies version range {raw_range!r}",
                    )
                )

    feasible_releases: set[tuple[str, str]] = set()
    changed = True
    while changed:
        changed = False
        for mod_id, active_releases in active_mods.items():
            for release in active_releases:
                release_key = (mod_id, release.version)
                if release_key in feasible_releases:
                    continue
                if all(
                    any(
                        (
                            (dependency if isinstance(dependency, str) else dependency.mod_id),
                            dep_release.version,
                        )
                        in feasible_releases
                        for dep_release in matching
                    )
                    for dependency, matching in matching_by_release[release_key]
                ):
                    feasible_releases.add(release_key)
                    changed = True

    feasible_mods = {mod_id for mod_id, _version in feasible_releases}
    unfeasible_mods = set(active_mods) - feasible_mods
    for mod_id in sorted(unfeasible_mods):
        cycle_nodes = _find_unavoidable_release_cycle(
            mod_id,
            active_mods,
            matching_by_release,
            feasible_releases,
        )
        if cycle_nodes is not None:
            cycle_display = _format_cycle_path(cycle_nodes)
            relation = (
                "participates in"
                if any(node_mod == mod_id for node_mod, _node_version in cycle_nodes)
                else "depends on"
            )
            errors.append(
                ValidationError(
                    manifest_paths[mod_id],
                    "dependency_cycle",
                    f"mod '{mod_id}' {relation} an unavoidable dependency cycle ({cycle_display})",
                )
            )
        elif mod_id not in mods_with_dangling_error:
            detail = _summarize_blocking_dependencies(
                mod_id,
                active_mods[mod_id],
                matching_by_release,
                feasible_releases,
            )
            errors.append(
                ValidationError(
                    manifest_paths[mod_id],
                    "dangling_dependency",
                    f"mod '{mod_id}' has no satisfiable active release{detail}",
                )
            )
    return errors


def validate_repository(
    repo_root: Path,
    mods_dir: Path | None = None,
    *,
    baseline_path: Path | None = None,
    allowed_withdrawals: Collection[str] = (),
    approved_origins: Mapping[str, object] | None = None,
    approved_origins_path: Path | None = None,
    require_v2: bool = False,
    packs_path: Path | None = None,
    pack_baseline_path: Path | None = None,
    pack_origins: Mapping[str, str] | None = None,
    pack_origins_path: Path | None = None,
    pack_choices_path: Path | None = None,
    pack_choices_history_path: Path | None = None,
    pack_choices_origins: Mapping[str, str] | None = None,
    pack_choices_origins_path: Path | None = None,
    submission_path: Path | None = None,
    submission_author_input_path: Path | None = None,
    submission_repository: str | None = None,
    submission_commit: str | None = None,
    submission_subdir: str | None = None,
    submission_sources: Mapping[str, Path] | None = None,
    submission_mod_metadata_path: Path | None = None,
    verify_sources: Mapping[str, Path] | None = None,
) -> ValidationResult:
    resolved_root = repo_root.resolve()
    resolved_mods_dir = (mods_dir or (resolved_root / "mods")).resolve()
    errors: list[ValidationError] = _scan_forbidden_assets(resolved_root)

    authorized_withdrawals, auth_errors = parse_withdrawal_authorizations(allowed_withdrawals)
    errors.extend(auth_errors)
    if allowed_withdrawals and baseline_path is None:
        errors.append(
            ValidationError(
                "--allow-withdrawal",
                "missing_baseline",
                "'--allow-withdrawal' requires an external '--baseline' catalog",
            )
        )

    baseline_catalog: NormalizedCatalog | None = None
    if baseline_path is not None:
        boundary_error = check_external_baseline_path(
            baseline_path,
            resolved_root,
            resolved_mods_dir,
        )
        if boundary_error is not None:
            errors.append(boundary_error)
        else:
            baseline_catalog, baseline_errors = load_baseline_catalog(baseline_path)
            errors.extend(baseline_errors)

    explicit_origins: Mapping[str, object] | None = None
    explicit_origins_failed = False
    if approved_origins is not None and approved_origins_path is not None:
        explicit_origins_failed = True
        errors.append(
            ValidationError(
                "--approved-origins",
                "conflicting_approved_origins",
                "supply either 'approved_origins' or 'approved_origins_path', not both",
            )
        )
    elif approved_origins_path is not None:
        origins_boundary_error = check_external_origins_path(
            approved_origins_path,
            resolved_root,
            resolved_mods_dir,
        )
        if origins_boundary_error is not None:
            explicit_origins_failed = True
            errors.append(origins_boundary_error)
        else:
            loaded_origins, origins_errors = load_approved_origins_file(approved_origins_path)
            errors.extend(origins_errors)
            if loaded_origins is None:
                explicit_origins_failed = True
            else:
                explicit_origins = loaded_origins
    elif approved_origins is not None:
        explicit_origins = approved_origins

    pack_binding_requested = (
        packs_path is not None
        or pack_baseline_path is not None
        or pack_origins is not None
        or pack_origins_path is not None
    )
    candidate_packs: list[object] | None = None
    accepted_pack_baseline: AcceptedPackBaseline | None = None
    explicit_pack_origins: Mapping[str, str] | None = None
    explicit_pack_origins_failed = False

    if pack_binding_requested:
        if packs_path is None:
            errors.append(
                ValidationError(
                    "--packs",
                    "missing_pack_candidates",
                    "pack opt-in validation requires '--packs' candidate pack input",
                )
            )
        else:
            if _is_path_inside(packs_path, resolved_mods_dir):
                errors.append(
                    ValidationError(
                        str(packs_path),
                        "packs_inside_mods_dir",
                        "candidate pack file must reside outside the mods/ directory",
                    )
                )
            else:
                if baseline_path is not None and _paths_alias(baseline_path, packs_path):
                    errors.append(
                        ValidationError(
                            str(baseline_path),
                            "baseline_aliases_pack_candidate",
                            "external mod baseline must not alias the candidate packs input",
                        )
                    )
                if approved_origins_path is not None and _paths_alias(
                    approved_origins_path, packs_path
                ):
                    errors.append(
                        ValidationError(
                            str(approved_origins_path),
                            "approved_origins_aliases_pack_candidate",
                            "external approved mod origins must not alias the candidate packs input",
                        )
                    )
                loaded_packs, pack_load_errors = _load_pack_candidates_file(packs_path)
                errors.extend(pack_load_errors)
                candidate_packs = loaded_packs

        if pack_baseline_path is not None:
            pack_baseline_boundary = check_external_pack_baseline_path(
                pack_baseline_path,
                resolved_root,
                resolved_mods_dir,
                packs_path,
            )
            if pack_baseline_boundary is not None:
                errors.append(pack_baseline_boundary)
            else:
                loaded_pack_baseline, pack_baseline_errors = _load_pack_baseline_file(
                    pack_baseline_path
                )
                errors.extend(pack_baseline_errors)
                accepted_pack_baseline = loaded_pack_baseline

        if pack_origins is not None and pack_origins_path is not None:
            explicit_pack_origins_failed = True
            errors.append(
                ValidationError(
                    "--pack-origins",
                    "conflicting_pack_origins",
                    "supply either 'pack_origins' or 'pack_origins_path', not both",
                )
            )
        elif pack_origins_path is not None:
            pack_origins_boundary = check_external_pack_origins_path(
                pack_origins_path,
                resolved_root,
                resolved_mods_dir,
                packs_path,
            )
            if pack_origins_boundary is not None:
                explicit_pack_origins_failed = True
                errors.append(pack_origins_boundary)
            elif pack_baseline_path is not None and _paths_alias(
                pack_origins_path, pack_baseline_path
            ):
                explicit_pack_origins_failed = True
                errors.append(
                    ValidationError(
                        str(pack_origins_path),
                        "pack_origins_aliases_baseline",
                        "external pack origins must not alias external pack baseline",
                    )
                )
            else:
                loaded_pack_origins, pack_origins_errors = _load_pack_origins_file(
                    pack_origins_path
                )
                errors.extend(pack_origins_errors)
                if loaded_pack_origins is None:
                    explicit_pack_origins_failed = True
                else:
                    explicit_pack_origins = loaded_pack_origins
        elif pack_origins is not None:
            if not isinstance(pack_origins, Mapping) or not all(
                isinstance(key, str) and isinstance(value, str)
                for key, value in pack_origins.items()
            ):
                explicit_pack_origins_failed = True
                errors.append(
                    ValidationError(
                        "pack_origins",
                        "invalid_pack_origins",
                        "'pack_origins' must map pack ids to HTTPS repository URLs",
                    )
                )
            else:
                explicit_pack_origins = dict(pack_origins)

        if (
            explicit_pack_origins is None
            and pack_baseline_path is None
            and not explicit_pack_origins_failed
        ):
            errors.append(
                ValidationError(
                    "--pack-origins",
                    "missing_pack_origins",
                    "pack opt-in validation requires external approved pack origins or an external accepted pack baseline",
                )
            )

    pack_choices_binding_requested = (
        pack_choices_path is not None
        or pack_choices_history_path is not None
        or pack_choices_origins is not None
        or pack_choices_origins_path is not None
    )
    pack_choices_inputs = _PackChoicesInputs()
    if pack_choices_binding_requested:
        pack_choices_inputs, pack_choices_input_errors = _load_pack_choices_inputs(
            resolved_root=resolved_root,
            resolved_mods_dir=resolved_mods_dir,
            pack_choices_path=pack_choices_path,
            pack_choices_history_path=pack_choices_history_path,
            pack_choices_origins=pack_choices_origins,
            pack_choices_origins_path=pack_choices_origins_path,
            baseline_path=baseline_path,
            approved_origins_path=approved_origins_path,
            packs_path=packs_path,
            pack_baseline_path=pack_baseline_path,
            pack_origins_path=pack_origins_path,
        )
        errors.extend(pack_choices_input_errors)

    submission_request = _SubmissionOverlayRequest(
        submission_path=submission_path,
        author_input_path=submission_author_input_path,
        repository=submission_repository,
        commit=submission_commit,
        subdir=submission_subdir,
        sources=submission_sources,
        mod_metadata_path=submission_mod_metadata_path,
    )
    if submission_request.is_requested:
        errors.extend(
            _validate_submission_overlay_paths(
                submission_request,
                resolved_mods_dir=resolved_mods_dir,
                baseline_path=baseline_path,
                approved_origins_path=approved_origins_path,
                packs_path=packs_path,
                pack_baseline_path=pack_baseline_path,
                pack_origins_path=pack_origins_path,
                pack_choices_path=pack_choices_path,
                pack_choices_history_path=pack_choices_history_path,
                pack_choices_origins_path=pack_choices_origins_path,
                verify_sources=verify_sources,
            )
        )

    errors.extend(_validate_source_store_bindings(submission_request.sources, verify_sources))

    if verify_sources is not None and baseline_path is None:
        errors.append(
            ValidationError(
                "--baseline",
                "missing_baseline",
                "v2 active Git-source verification requires a prior immutable external '--baseline' catalog",
            )
        )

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
        return ValidationResult(manifests=(), errors=tuple(errors), history=NormalizedCatalog())

    v1_manifests_by_id: dict[str, HubManifest] = {}
    v2_mods_by_id: dict[str, ModHistory] = {}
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

        v1_manifest, mod_history, file_errors = _load_manifest_entry(entry, resolved_root)
        errors.extend(file_errors)
        if v1_manifest is not None:
            if v1_manifest.mod_id in v1_manifests_by_id or v1_manifest.mod_id in v2_mods_by_id:
                errors.append(
                    ValidationError(
                        rel_path,
                        "duplicate_id",
                        f"duplicate mod id '{v1_manifest.mod_id}'",
                    )
                )
                continue
            v1_manifests_by_id[v1_manifest.mod_id] = v1_manifest
            manifest_paths[v1_manifest.mod_id] = rel_path
        elif mod_history is not None:
            if mod_history.mod_id in v1_manifests_by_id or mod_history.mod_id in v2_mods_by_id:
                errors.append(
                    ValidationError(
                        rel_path,
                        "duplicate_id",
                        f"duplicate mod id '{mod_history.mod_id}'",
                    )
                )
                continue
            v2_mods_by_id[mod_history.mod_id] = mod_history
            manifest_paths[mod_history.mod_id] = rel_path

    is_v2_mode = (
        require_v2
        or pack_binding_requested
        or pack_choices_binding_requested
        or submission_request.is_requested
        or verify_sources is not None
        or baseline_path is not None
        or approved_origins is not None
        or approved_origins_path is not None
        or bool(allowed_withdrawals)
        or bool(v2_mods_by_id)
    )

    if not is_v2_mode:
        errors.extend(_validate_dependency_graph(v1_manifests_by_id, manifest_paths))
        ordered_v1 = tuple(v1_manifests_by_id[mod_id] for mod_id in sorted(v1_manifests_by_id))
        v1_history_mods: list[ModHistory] = []
        all_canonical_for_history = True
        for manifest in ordered_v1:
            converted, conversion_errors = _v1_manifest_to_mod_history(
                manifest, manifest_paths[manifest.mod_id]
            )
            if conversion_errors or converted is None:
                all_canonical_for_history = False
                break
            v1_history_mods.append(converted)
        v1_history = (
            NormalizedCatalog(format_version=V2_FORMAT_VERSION, mods=tuple(v1_history_mods))
            if all_canonical_for_history
            else NormalizedCatalog()
        )
        return ValidationResult(
            manifests=ordered_v1 if not errors else (),
            errors=tuple(errors),
            history=v1_history,
        )

    mods_by_id: dict[str, ModHistory] = dict(v2_mods_by_id)
    for mod_id in sorted(v1_manifests_by_id):
        converted, conversion_errors = _v1_manifest_to_mod_history(
            v1_manifests_by_id[mod_id],
            manifest_paths[mod_id],
        )
        errors.extend(conversion_errors)
        if converted is not None:
            mods_by_id[mod_id] = converted

    sorted_mods = tuple(mods_by_id[mod_id] for mod_id in sorted(mods_by_id))
    catalog = NormalizedCatalog(format_version=V2_FORMAT_VERSION, mods=sorted_mods)

    errors.extend(_validate_catalog_dependency_targets(mods_by_id, manifest_paths))
    if baseline_catalog is not None:
        errors.extend(
            compare_against_baseline(
                catalog,
                baseline_catalog,
                authorized_withdrawals,
                manifest_paths,
            )
        )

    resolved_approved_origins: object | None = None
    if explicit_origins is not None:
        resolved_approved_origins = explicit_origins
    elif not explicit_origins_failed:
        if baseline_catalog is not None:
            bootstrapped_origins, bootstrap_errors = bootstrap_approved_origins_from_baseline(
                baseline_catalog
            )
            errors.extend(bootstrap_errors)
            resolved_approved_origins = bootstrapped_origins
        elif baseline_path is None:
            errors.append(
                ValidationError(
                    "--approved-origins",
                    "missing_approved_origins",
                    "v2 validation requires external approved origins or an external trusted baseline",
                )
            )
            resolved_approved_origins = {}

    if resolved_approved_origins is not None:
        origin_errors = validate_catalog_origins(
            catalog, resolved_approved_origins, manifest_paths
        )
        if baseline_catalog is not None and explicit_origins is not None:
            seen_origin_errors = {
                (error.path, error.code, error.message) for error in origin_errors
            }
            for baseline_error in validate_catalog_origins(
                baseline_catalog, explicit_origins, manifest_paths
            ):
                error_key = (
                    baseline_error.path,
                    baseline_error.code,
                    baseline_error.message,
                )
                if error_key not in seen_origin_errors:
                    seen_origin_errors.add(error_key)
                    origin_errors.append(baseline_error)
        errors.extend(origin_errors)

    validated_submission: ValidatedSubmissionRecord | None = None
    if submission_request.is_requested and not errors:
        catalog, validated_submission, submission_errors = _apply_submission_overlay(
            submission_request,
            catalog=catalog,
            resolved_approved_origins=resolved_approved_origins,
            baseline_catalog=baseline_catalog,
            authorized_withdrawals=authorized_withdrawals,
        )
        errors.extend(submission_errors)

    source_verification: V2SourceVerificationResult | None = None
    if verify_sources is not None and not errors:
        verify_approved_origins = (
            resolved_approved_origins
            if isinstance(resolved_approved_origins, Mapping)
            else None
        )
        source_verification, source_verify_errors = _verify_v2_active_sources(
            catalog,
            verify_sources,
            baseline_path=baseline_path,
            approved_origins=verify_approved_origins,
        )
        errors.extend(source_verify_errors)

    projected_manifests, legacy_exclusions, projection_errors = _project_v1_via_legacy(
        catalog,
        manifest_paths,
        report_missing_catalog_deps=False,
        allow_v2_only_exclusions=True,
    )
    existing_error_keys = {(error.path, error.code) for error in errors}
    for projection_error in projection_errors:
        if (projection_error.path, projection_error.code) not in existing_error_keys:
            existing_error_keys.add((projection_error.path, projection_error.code))
            errors.append(projection_error)

    pack_advisory: AdvisoryCatalogSnapshot | None = None
    if pack_binding_requested and not errors and candidate_packs is not None:
        if explicit_pack_origins is not None:
            resolved_pack_origins: Mapping[str, str] = explicit_pack_origins
        elif accepted_pack_baseline is not None:
            resolved_pack_origins = accepted_pack_baseline.origin_map()
        else:
            resolved_pack_origins = {}
        pack_advisory, pack_binding_errors = _validate_pack_binding(
            catalog,
            candidate_packs,
            accepted_pack_baseline,
            resolved_pack_origins,
            str(packs_path),
        )
        errors.extend(pack_binding_errors)

    pack_choices_advisory: AdvisoryPackChoicesCatalog | None = None
    if (
        pack_choices_binding_requested
        and not errors
        and pack_choices_inputs.candidate_pack_choices is not None
    ):
        pack_choices_advisory, pack_choices_errors = _resolve_pack_choices_binding(
            catalog=catalog,
            pack_choices_inputs=pack_choices_inputs,
            packs_label=str(pack_choices_path),
            resolved_approved_origins=resolved_approved_origins,
            pack_advisory=pack_advisory,
            accepted_pack_baseline=accepted_pack_baseline,
            explicit_pack_origins=explicit_pack_origins,
        )
        errors.extend(pack_choices_errors)

    return ValidationResult(
        manifests=projected_manifests if not errors else (),
        errors=tuple(errors),
        history=catalog,
        legacy_exclusions=legacy_exclusions,
        pack_advisory=pack_advisory if not errors else None,
        pack_choices_advisory=pack_choices_advisory if not errors else None,
        validated_submission=validated_submission if not errors else None,
        source_verification=source_verification if not errors else None,
    )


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
    parser.add_argument(
        "--baseline",
        type=Path,
        default=None,
        help="Optional path to an external accepted v1 or v2 baseline catalog outside the repo.",
    )
    parser.add_argument(
        "--approved-origins",
        type=Path,
        default=None,
        help="Optional path to an external JSON mapping of approved mod IDs to canonical Git origins outside the repo.",
    )
    parser.add_argument(
        "--allow-withdrawal",
        action="append",
        default=[],
        metavar="MOD@VERSION",
        help="Explicitly authorize transitioning an accepted release to a withdrawn tombstone.",
    )
    parser.add_argument(
        "--packs",
        type=Path,
        default=None,
        help="Optional local opt-in path to a JSON array of candidate flat pack defaults.",
    )
    parser.add_argument(
        "--pack-baseline",
        type=Path,
        default=None,
        help="Optional external accepted pack baseline JSON path outside the candidate repository.",
    )
    parser.add_argument(
        "--pack-origins",
        type=Path,
        default=None,
        help="Optional external JSON mapping of approved pack IDs to HTTPS repository URLs outside the candidate repository.",
    )
    parser.add_argument(
        "--pack-choices",
        type=Path,
        default=None,
        help="Optional local opt-in path to a JSON array of candidate nested pack choices.",
    )
    parser.add_argument(
        "--pack-choices-history",
        type=Path,
        default=None,
        help="Optional external accepted pack choices history JSON path outside the candidate repository.",
    )
    parser.add_argument(
        "--pack-choices-origins",
        type=Path,
        default=None,
        help="Optional external JSON mapping of approved nested pack IDs to HTTPS repository URLs outside the candidate repository.",
    )
    parser.add_argument(
        "--submission",
        type=Path,
        default=None,
        help="Optional local opt-in path to a generated technical submission JSON claim.",
    )
    parser.add_argument(
        "--submission-author-input",
        type=Path,
        default=None,
        help="Optional local path to hub-submission.json paired with --submission.",
    )
    parser.add_argument(
        "--submission-repository",
        type=str,
        default=None,
        help="Reviewed HTTPS Git repository URL paired with --submission.",
    )
    parser.add_argument(
        "--submission-commit",
        type=str,
        default=None,
        help="Reviewed 40-character Git commit SHA paired with --submission.",
    )
    parser.add_argument(
        "--submission-subdir",
        type=str,
        default=None,
        help="Optional relative POSIX subdirectory inside the reviewed repository paired with --submission.",
    )
    parser.add_argument(
        "--submission-source",
        action="append",
        nargs=2,
        metavar=("URL", "GIT_DIR"),
        default=[],
        help="Reviewed local bare/non-bare Git directory mapping paired with --submission.",
    )
    parser.add_argument(
        "--submission-mod-metadata",
        type=Path,
        default=None,
        help="Optional human metadata JSON for introducing a new mod via --submission.",
    )
    parser.add_argument(
        "--verify-source",
        action="append",
        nargs=2,
        metavar=("URL", "GIT_DIR"),
        default=[],
        help="Opt-in read-only local Git source mapping for verifying active v2 releases against --baseline.",
    )
    return parser.parse_args(argv)


def _parse_source_pairs(
    raw_pairs: list[list[str]],
    flag_name: str,
) -> tuple[dict[str, Path] | None, str | None]:
    if not raw_pairs:
        return None, None
    sources: dict[str, Path] = {}
    for repository_url, git_dir in raw_pairs:
        if repository_url in sources:
            return None, f"{flag_name} [duplicate_source]: supply {flag_name} only once per repository URL"
        sources[repository_url] = Path(git_dir)
    return sources, None


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    submission_sources, submission_source_error = _parse_source_pairs(
        args.submission_source, "--submission-source"
    )
    if submission_source_error is not None:
        print(submission_source_error, file=sys.stderr)
        return 1

    verify_sources, verify_source_error = _parse_source_pairs(
        args.verify_source, "--verify-source"
    )
    if verify_source_error is not None:
        print(verify_source_error, file=sys.stderr)
        return 1

    result = validate_repository(
        args.repo_root,
        args.mods_dir,
        baseline_path=args.baseline,
        allowed_withdrawals=tuple(args.allow_withdrawal),
        approved_origins_path=args.approved_origins,
        packs_path=args.packs,
        pack_baseline_path=args.pack_baseline,
        pack_origins_path=args.pack_origins,
        pack_choices_path=args.pack_choices,
        pack_choices_history_path=args.pack_choices_history,
        pack_choices_origins_path=args.pack_choices_origins,
        submission_path=args.submission,
        submission_author_input_path=args.submission_author_input,
        submission_repository=args.submission_repository,
        submission_commit=args.submission_commit,
        submission_subdir=args.submission_subdir,
        submission_sources=submission_sources,
        submission_mod_metadata_path=args.submission_mod_metadata,
        verify_sources=verify_sources,
    )
    manifest_count = len(result.history.mods) if result.history.mods else len(result.manifests)
    if not result.is_valid:
        for error in result.errors:
            print(error.format_line(), file=sys.stderr)
        print(
            f"Validation failed: {len(result.errors)} error(s) across {manifest_count} valid manifest(s).",
            file=sys.stderr,
        )
        return 1

    summary_parts = [f"{manifest_count} manifest(s)"]
    if result.pack_advisory is not None:
        summary_parts.append(f"{len(result.pack_advisory.packs)} pack release(s)")
    if result.pack_choices_advisory is not None:
        summary_parts.append(
            f"{len(result.pack_choices_advisory.packs)} nested pack release(s)"
        )
    if result.source_verification is not None:
        summary_parts.append(
            f"{len(result.source_verification.verified_releases)} verified active source(s)"
        )
    print(f"Hub validation passed: {', '.join(summary_parts)}, 0 errors.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
