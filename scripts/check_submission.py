from __future__ import annotations

import argparse
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import tempfile

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.release_history import (
    SUPPORTED_SOURCE_KIND,
    V2_FORMAT_VERSION,
    ModHistory,
    NormalizedCatalog,
    ReleaseDependency,
    ReleaseRecord,
    ReleaseRequirement,
    ReleaseVersionRange,
    ValidationError,
    bootstrap_approved_origins_from_baseline,
    check_external_baseline_path,
    check_external_origins_path,
    compare_against_baseline,
    load_approved_origins_file,
    load_baseline_catalog,
    parse_canonical_version,
    parse_release_version_range,
    parse_withdrawal_authorizations,
    validate_catalog_origins,
)
from scripts.release_origins import validate_canonical_repository
from scripts.validate_hub import (
    COMMIT_SHA_PATTERN,
    MAX_DESCRIPTION_LENGTH,
    MAX_ID_LENGTH,
    MAX_NAME_LENGTH,
    MAX_REQUIRES,
    MAX_TAG_LENGTH,
    MAX_TAGS,
    RESERVED_MOD_IDS,
    SCHEMA_VERSION,
    SHA256_PATTERN,
    SLUG_PATTERN,
    SUBDIR_SEGMENT_PATTERN,
    V2_SCHEMA_VERSION,
    HubManifest,
    _is_path_inside,
    _paths_alias,
    _validate_authors,
    is_strict_int,
    validate_non_empty_text,
    validate_slug_list,
    validate_subdir,
)
from scripts.verify_source import (
    DOCUMENTS,
    MAX_DOCUMENT_BYTES,
    MAX_DOCUMENT_DEPTH,
    SUPPORTED_FORMAT_VERSIONS,
    SourceReadError,
    _chunks,
    _git,
    _hash_tree,
    _pinned_blobs,
    _reader,
    _reject_nonstandard_number,
    _request_blob,
    _strip_jsonc,
    _unique_fields,
)

SUBMISSION_FORMAT = "gen3-mod-submission"
SUBMISSION_FORMAT_VERSION = 1
VALIDATED_RECORD_FORMAT = "gen3-mod-hub-validated-submission"
VALIDATED_RECORD_FORMAT_VERSION = 1
SAMPLE_CATALOG_FORMAT = "gen3-mod-hub-submission-sample"
SAMPLE_CATALOG_FORMAT_VERSION = 1

AUTHOR_METADATA_FILENAME = b"hub-submission.json"
CONTENT_FORMAT_FEATURE_PREFIX = "content.format."
FORMAT_3_FEATURE = f"{CONTENT_FORMAT_FEATURE_PREFIX}3"
SUPPORTED_FEATURES = frozenset(
    f"{CONTENT_FORMAT_FEATURE_PREFIX}{version}" for version in SUPPORTED_FORMAT_VERSIONS
)
FEATURE_PATTERN = re.compile(r"\A[a-z][a-z0-9]*(?:\.[a-z0-9]+)*\Z")

MAX_AUTHOR_CLAIMS_BYTES = 64 * 1024
MAX_SUBMISSION_BYTES = 64 * 1024
MAX_VERSION_BYTES = 32
MAX_VERSION_DIGITS_TOTAL = MAX_VERSION_BYTES - 2
MAX_RANGE_BYTES = 128
MAX_RANGE_COMPARATORS = 8
MAX_FEATURE_LENGTH = 64
MAX_REQUIRED_FEATURES = 16
MAX_TREE_DEPTH = 16
MAX_TREE_PATH_BYTES = 256
MAX_SECTION_DIRECTORY_DEPTH = 4
MAX_SECTION_FILES = 2048
MAX_SECTION_VISITED_ENTRIES = MAX_SECTION_FILES * 4
MAX_AUTHORING_DIRECTORY_BYTES = 8 * 1024 * 1024
UINT64_MAX = (1 << 64) - 1

CONTENT_MOD_SECTION_DIRECTORIES = frozenset(
    {
        "trainers",
        "types",
        "moves",
        "abilities",
        "items",
        "species",
        "encounters",
        "evolutions",
        "texts",
        "shops",
        "tms",
        "ground_items",
        "gifts",
        "trades",
        "tilesets",
        "maps",
        "audio",
        "appearances",
        "trainer_classes",
        "trainer_pics",
        "npcs",
        "scripts",
        "triggers",
        "animations",
    }
)
SECTION_JSON_EXTENSIONS = frozenset({".json", ".jsonc"})

STABLE_VERSION_PATTERN = re.compile(r"\A(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\Z")
COMPARATOR_PATTERN = re.compile(r"\A(>=|>|<=|<|=)(.+)\Z")

AUTHOR_INPUT_KEYS = frozenset({"engine_min", "requires", "required_features"})
MOD_METADATA_REQUIRED_KEYS = frozenset({"name", "description", "authors"})
MOD_METADATA_OPTIONAL_KEYS = frozenset({"tags"})
MOD_METADATA_ALLOWED_KEYS = MOD_METADATA_REQUIRED_KEYS | MOD_METADATA_OPTIONAL_KEYS
REQUIREMENT_OBJECT_KEYS = frozenset({"id", "range"})
SUBMISSION_KEYS = frozenset(
    {
        "format",
        "format_version",
        "id",
        "version",
        "engine_min",
        "requires",
        "required_features",
        "sha256",
    }
)
FORBIDDEN_AUTHOR_FIELDS = frozenset(
    {
        "approved",
        "authors",
        "commit",
        "description",
        "display",
        "install",
        "name",
        "official",
        "path",
        "payload",
        "repository",
        "runtime",
        "status",
        "subdir",
        "tags",
        "trusted",
        "verified",
    }
)


def _decimal_digit_count(value: int) -> int:
    return len(str(value))


def _max_uint64_with_digits(digits: int) -> int:
    if digits >= 20:
        return UINT64_MAX
    return (10**digits) - 1


@dataclass(frozen=True, slots=True, order=True)
class StableVersion:
    major: int
    minor: int
    patch: int

    def canonical(self) -> str:
        return f"{self.major}.{self.minor}.{self.patch}"

    def next_version(self) -> StableVersion | None:
        major_digits = _decimal_digit_count(self.major)
        minor_digits = _decimal_digit_count(self.minor)
        if self.patch < UINT64_MAX:
            next_patch = self.patch + 1
            if major_digits + minor_digits + _decimal_digit_count(next_patch) <= MAX_VERSION_DIGITS_TOTAL:
                return StableVersion(self.major, self.minor, next_patch)
        if self.minor < UINT64_MAX:
            next_minor = self.minor + 1
            if major_digits + _decimal_digit_count(next_minor) + 1 <= MAX_VERSION_DIGITS_TOTAL:
                return StableVersion(self.major, next_minor, 0)
        if self.major < UINT64_MAX:
            next_major = self.major + 1
            if _decimal_digit_count(next_major) + 2 <= MAX_VERSION_DIGITS_TOTAL:
                return StableVersion(next_major, 0, 0)
        return None

    def previous_version(self) -> StableVersion | None:
        if self.patch > 0:
            return StableVersion(self.major, self.minor, self.patch - 1)
        if self.minor > 0:
            previous_minor = self.minor - 1
            used_digits = _decimal_digit_count(self.major) + _decimal_digit_count(previous_minor)
            if used_digits >= MAX_VERSION_DIGITS_TOTAL:
                return None
            return StableVersion(
                self.major,
                previous_minor,
                _max_uint64_with_digits(MAX_VERSION_DIGITS_TOTAL - used_digits),
            )
        if self.major > 0:
            previous_major = self.major - 1
            major_digits = _decimal_digit_count(previous_major)
            if major_digits + 2 > MAX_VERSION_DIGITS_TOTAL:
                return None
            maximum_minor = _max_uint64_with_digits(MAX_VERSION_DIGITS_TOTAL - major_digits - 1)
            used_digits = major_digits + _decimal_digit_count(maximum_minor)
            maximum_patch = _max_uint64_with_digits(MAX_VERSION_DIGITS_TOTAL - used_digits)
            return StableVersion(previous_major, maximum_minor, maximum_patch)
        return None


MIN_STABLE_VERSION = StableVersion(0, 0, 0)
MAX_STABLE_VERSION = StableVersion(UINT64_MAX, 999999999, 9)


@dataclass(frozen=True, slots=True)
class VersionRange:
    raw: str
    lower: StableVersion
    upper: StableVersion

    def contains(self, version: StableVersion) -> bool:
        return self.lower <= version <= self.upper

    def is_broader_than(self, expected: VersionRange) -> bool:
        covers_expected = self.lower <= expected.lower and self.upper >= expected.upper
        is_different = (self.lower, self.upper) != (expected.lower, expected.upper)
        return covers_expected and is_different


@dataclass(frozen=True, slots=True)
class RequirementClaim:
    mod_id: str
    version_range: VersionRange

    def to_dict(self) -> dict[str, str]:
        return {"id": self.mod_id, "range": self.version_range.raw}


@dataclass(frozen=True, slots=True)
class ReviewedOrigin:
    repository: str
    commit: str
    subdir: str | None = None

    @property
    def source_directory(self) -> str | None:
        return None if self.subdir == "." else self.subdir

    def to_dict(self) -> dict[str, str]:
        payload: dict[str, str] = {
            "repository": self.repository,
            "commit": self.commit,
        }
        if self.source_directory is not None:
            payload["subdir"] = self.source_directory
        return payload


@dataclass(frozen=True, slots=True)
class TechnicalSubmission:
    mod_id: str
    version: StableVersion
    engine_min: StableVersion
    requires: tuple[RequirementClaim, ...]
    required_features: tuple[str, ...]
    sha256: str

    def to_dict(self) -> dict[str, object]:
        return {
            "format": SUBMISSION_FORMAT,
            "format_version": SUBMISSION_FORMAT_VERSION,
            "id": self.mod_id,
            "version": self.version.canonical(),
            "engine_min": self.engine_min.canonical(),
            "requires": [claim.to_dict() for claim in self.requires],
            "required_features": list(self.required_features),
            "sha256": self.sha256,
        }

    def to_canonical_json(self) -> str:
        return render_canonical_json(self.to_dict())


@dataclass(frozen=True, slots=True)
class ValidatedSubmissionRecord:
    submission: TechnicalSubmission
    origin: ReviewedOrigin

    def to_dict(self) -> dict[str, object]:
        return {
            "format": VALIDATED_RECORD_FORMAT,
            "format_version": VALIDATED_RECORD_FORMAT_VERSION,
            "id": self.submission.mod_id,
            "version": self.submission.version.canonical(),
            "engine_min": self.submission.engine_min.canonical(),
            "requires": [claim.to_dict() for claim in self.submission.requires],
            "required_features": list(self.submission.required_features),
            "sha256": self.submission.sha256,
            "origin": self.origin.to_dict(),
        }

    def to_sample_entry(self) -> dict[str, object]:
        entry: dict[str, object] = {
            "id": self.submission.mod_id,
            "version": self.submission.version.canonical(),
            "repository": self.origin.repository,
            "commit": self.origin.commit,
        }
        if self.origin.source_directory is not None:
            entry["subdir"] = self.origin.source_directory
        entry["engine_min"] = self.submission.engine_min.canonical()
        entry["requires"] = [claim.to_dict() for claim in self.submission.requires]
        entry["required_features"] = list(self.submission.required_features)
        entry["sha256"] = self.submission.sha256
        return entry

    def to_v2_release_record(self) -> ReleaseRecord:
        return ReleaseRecord(
            version=self.submission.version.canonical(),
            status="active",
            sha256=self.submission.sha256,
            source_kind=SUPPORTED_SOURCE_KIND,
            repository=self.origin.repository,
            commit=self.origin.commit,
            subdir=self.origin.source_directory,
            requires=tuple(
                ReleaseRequirement(mod_id=claim.mod_id, version_range=claim.version_range.raw)
                for claim in self.submission.requires
            ),
            required_features=self.submission.required_features,
            engine_min=self.submission.engine_min.canonical(),
        )


@dataclass(frozen=True, slots=True)
class SubmissionCheckResult:
    record: ValidatedSubmissionRecord | None
    errors: tuple[ValidationError, ...]

    @property
    def is_valid(self) -> bool:
        return self.record is not None and len(self.errors) == 0


@dataclass(frozen=True, slots=True)
class SubmissionHistoryModMetadata:
    name: str
    description: str
    authors: tuple[str, ...]
    tags: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SubmissionHistoryResult:
    record: ValidatedSubmissionRecord | None
    release_record: ReleaseRecord | None
    history: NormalizedCatalog | None
    errors: tuple[ValidationError, ...]

    @property
    def is_valid(self) -> bool:
        return (
            self.record is not None
            and self.release_record is not None
            and self.history is not None
            and len(self.errors) == 0
        )


@dataclass(frozen=True, slots=True)
class _SourceFacts:
    mod_id: str
    version: StableVersion
    requires: tuple[str, ...]
    format_version: int
    required_features: tuple[str, ...]
    sha256: str


@dataclass(frozen=True, slots=True)
class _SectionFileSpec:
    section: str
    relative_path: str
    object_id: str


@dataclass(frozen=True, slots=True)
class _SectionSourceFile:
    section: str
    relative_path: str
    content_bytes: bytes


@dataclass(frozen=True, slots=True)
class _AuthorMetadata:
    engine_min: StableVersion
    requires: tuple[RequirementClaim, ...]
    required_features: tuple[str, ...]


def render_canonical_json(payload: dict[str, object]) -> str:
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=True)


def derive_required_features(format_version: int) -> tuple[str, ...]:
    if is_strict_int(format_version) and format_version in SUPPORTED_FORMAT_VERSIONS:
        return (f"{CONTENT_FORMAT_FEATURE_PREFIX}{format_version}",)
    return ()


def parse_stable_version(raw: object) -> StableVersion | str:
    if not isinstance(raw, str):
        return "version must be a string"
    if "\x00" in raw or "\n" in raw or "\r" in raw or not raw.isascii():
        return "version must contain printable ASCII without control characters"
    if len(raw) > MAX_VERSION_BYTES:
        return f"version exceeds {MAX_VERSION_BYTES} ASCII bytes"

    match = STABLE_VERSION_PATTERN.fullmatch(raw)
    if match is None:
        return "version must be canonical MAJOR.MINOR.PATCH without prerelease or build metadata"

    major = int(match.group(1))
    minor = int(match.group(2))
    patch = int(match.group(3))
    if major > UINT64_MAX or minor > UINT64_MAX or patch > UINT64_MAX:
        return "version component exceeds uint64 limit"
    return StableVersion(major=major, minor=minor, patch=patch)


def _parse_single_comparator(clause: str) -> tuple[str, StableVersion] | str:
    match = COMPARATOR_PATTERN.fullmatch(clause)
    if match is None:
        return f"unsupported range comparator {clause!r}"

    operator, version_text = match.groups()
    parsed = parse_stable_version(version_text)
    if isinstance(parsed, str):
        return f"invalid bound in range comparator {clause!r}: {parsed}"
    return operator, parsed


def _apply_lower_bound(operator: str, bound: StableVersion) -> StableVersion | str:
    if operator == ">=":
        return bound
    successor = bound.next_version()
    if successor is None:
        return "range lower bound has no representable version"
    return successor


def _apply_upper_bound(operator: str, bound: StableVersion) -> StableVersion | str:
    if operator == "<=":
        return bound
    predecessor = bound.previous_version()
    if predecessor is None:
        return "range upper bound has no representable version"
    return predecessor


def _parse_single_clause_range(raw: str, operator: str, bound: StableVersion) -> VersionRange | str:
    if operator == "=":
        return VersionRange(raw=raw, lower=bound, upper=bound)
    if operator in (">=", ">"):
        lower = _apply_lower_bound(operator, bound)
        if isinstance(lower, str):
            return lower
        return VersionRange(raw=raw, lower=lower, upper=MAX_STABLE_VERSION)

    upper = _apply_upper_bound(operator, bound)
    if isinstance(upper, str):
        return upper
    return VersionRange(raw=raw, lower=MIN_STABLE_VERSION, upper=upper)


def parse_version_range(raw: object) -> VersionRange | str:
    if not isinstance(raw, str) or len(raw) == 0:
        return "range must be a non-empty string"
    if len(raw) > MAX_RANGE_BYTES:
        return f"range exceeds {MAX_RANGE_BYTES} ASCII bytes"
    if "\x00" in raw or not raw.isascii() or any(character.isspace() for character in raw):
        return "range must be compact ASCII without whitespace or NUL bytes"
    if raw == "*":
        return VersionRange(raw="*", lower=MIN_STABLE_VERSION, upper=MAX_STABLE_VERSION)

    clauses = raw.split(",")
    if len(clauses) > MAX_RANGE_COMPARATORS:
        return f"range exceeds {MAX_RANGE_COMPARATORS} comparators"
    if len(clauses) > 2 or any(len(clause) == 0 for clause in clauses):
        return "range must be '*', '=X.Y.Z', or a normalized conjunctive interval"

    parsed_clauses: list[tuple[str, StableVersion]] = []
    for clause in clauses:
        parsed = _parse_single_comparator(clause)
        if isinstance(parsed, str):
            return parsed
        parsed_clauses.append(parsed)

    if len(parsed_clauses) == 1:
        operator, bound = parsed_clauses[0]
        return _parse_single_clause_range(raw, operator, bound)

    (first_operator, first_bound), (second_operator, second_bound) = parsed_clauses
    if first_operator not in (">=", ">") or second_operator not in ("<=", "<"):
        return "conjunctive range must place a lower bound before an upper bound"

    lower = _apply_lower_bound(first_operator, first_bound)
    if isinstance(lower, str):
        return lower
    upper = _apply_upper_bound(second_operator, second_bound)
    if isinstance(upper, str):
        return upper
    if lower > upper:
        return f"range {raw!r} is empty or inverted"
    return VersionRange(raw=raw, lower=lower, upper=upper)


def _check_json_structure(value: object, depth: int = 0) -> None:
    if depth > MAX_DOCUMENT_DEPTH:
        raise ValueError("document nesting exceeds the SDK limit")
    if isinstance(value, str):
        if "\x00" in value:
            raise ValueError("NUL character is not allowed in JSON strings")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            _check_json_structure(key, depth + 1)
            _check_json_structure(item, depth + 1)
        return
    if isinstance(value, list):
        for item in value:
            _check_json_structure(item, depth + 1)


def _load_strict_json_object(
    file_path: Path,
    source_label: str,
    *,
    max_bytes: int = MAX_AUTHOR_CLAIMS_BYTES,
) -> tuple[dict[str, object] | None, list[ValidationError]]:
    try:
        file_stat = file_path.stat()
        if stat.S_ISREG(file_stat.st_mode) and file_stat.st_size > max_bytes:
            return None, [
                ValidationError(
                    source_label,
                    "document_too_large",
                    f"JSON file exceeds {max_bytes} byte limit",
                )
            ]
        with file_path.open("rb") as handle:
            opened_stat = os.fstat(handle.fileno())
            if stat.S_ISREG(opened_stat.st_mode) and opened_stat.st_size > max_bytes:
                return None, [
                    ValidationError(
                        source_label,
                        "document_too_large",
                        f"JSON file exceeds {max_bytes} byte limit",
                    )
                ]
            raw_bytes = handle.read(max_bytes + 1)
    except OSError as error:
        return None, [ValidationError(source_label, "unreadable_file", f"cannot read file: {error}")]

    if len(raw_bytes) > max_bytes:
        return None, [
            ValidationError(
                source_label,
                "document_too_large",
                f"JSON file exceeds {max_bytes} byte limit",
            )
        ]
    if b"\x00" in raw_bytes:
        return None, [ValidationError(source_label, "invalid_json", "NUL byte is not allowed")]

    try:
        decoded_text = raw_bytes.decode("utf-8")
        parsed: object = json.loads(
            decoded_text,
            object_pairs_hook=_unique_fields,
            parse_constant=_reject_nonstandard_number,
        )
        _check_json_structure(parsed)
    except (UnicodeDecodeError, ValueError, RecursionError) as error:
        return None, [ValidationError(source_label, "invalid_json", f"invalid JSON: {error}")]

    if not isinstance(parsed, dict):
        return None, [ValidationError(source_label, "invalid_root", "JSON root must be an object")]
    return parsed, []


def _validate_mod_slug(
    value: object,
    field_name: str,
    source_label: str,
    errors: list[ValidationError],
) -> str | None:
    if (
        not isinstance(value, str)
        or "\x00" in value
        or len(value) > MAX_ID_LENGTH
        or SLUG_PATTERN.fullmatch(value) is None
    ):
        errors.append(
            ValidationError(
                source_label,
                "invalid_id",
                f"'{field_name}' must be a valid lowercase mod slug",
            )
        )
        return None
    if value in RESERVED_MOD_IDS:
        errors.append(
            ValidationError(
                source_label,
                "reserved_id",
                f"'{value}' is a reserved mod identifier",
            )
        )
        return None
    return value


def _validate_origin(
    origin: ReviewedOrigin | None,
    sources: dict[str, Path],
) -> list[ValidationError]:
    if origin is None:
        return [
            ValidationError(
                "origin",
                "missing_reviewed_origin",
                "a separately reviewed repository and commit pin are required",
            )
        ]

    errors: list[ValidationError] = []
    if origin.repository == "" and origin.commit == "":
        errors.append(
            ValidationError(
                "origin",
                "missing_reviewed_origin",
                "a separately reviewed repository and commit pin are required",
            )
        )
    if validate_canonical_repository(origin.repository) is None:
        errors.append(
            ValidationError(
                "origin",
                "invalid_repository",
                "'repository' must be a canonical HTTPS Git repository URL without credentials, default :443 port, query, fragment, or trailing slash",
            )
        )
    if not isinstance(origin.commit, str) or COMMIT_SHA_PATTERN.fullmatch(origin.commit) is None:
        errors.append(
            ValidationError(
                "origin",
                "unpinned_commit",
                "reviewed origin commit must be a 40-character lowercase hex SHA",
            )
        )
    if origin.subdir is not None:
        validate_subdir(origin.subdir, "origin", errors)

    source_dir = sources.get(origin.repository)
    if source_dir is None:
        errors.append(
            ValidationError(
                "origin",
                "unreviewed_origin",
                "no independently bound Git object store for reviewed repository",
            )
        )
    elif not (source_dir / "objects").is_dir():
        errors.append(
            ValidationError(
                "origin",
                "unreviewed_origin",
                "bound Git object store does not contain an objects directory",
            )
        )
    return errors


def _manifest_proxy_for_origin(origin: ReviewedOrigin) -> HubManifest:
    return HubManifest(
        schema_version=SCHEMA_VERSION,
        mod_id="reviewed-origin",
        version="0.0.0",
        name="Reviewed Origin",
        description="Transient pin proxy for read-only blob lookup.",
        authors=("reviewer",),
        repository=origin.repository,
        commit=origin.commit,
        subdir=origin.subdir,
        requires=(),
        engine_min="0.1.0",
        tags=(),
        sha256="0" * 64,
    )


def _contains_forbidden_payload_metadata(blobs: dict[bytes, str]) -> bool:
    for blob_path in blobs:
        basename = blob_path.rsplit(b"/", 1)[-1].lower()
        if basename == AUTHOR_METADATA_FILENAME:
            return True
    return False


def _validate_payload_tree_paths(blobs: dict[bytes, str]) -> str | None:
    for blob_path in sorted(blobs):
        if len(blob_path) == 0 or len(blob_path) > MAX_TREE_PATH_BYTES:
            return "pinned tree contains an unsafe relative path"
        if blob_path.count(b"/") > MAX_TREE_DEPTH:
            return "pinned tree exceeds the SDK directory depth limit"
        try:
            decoded_path = blob_path.decode("ascii")
        except UnicodeDecodeError:
            return "pinned tree contains a non-ASCII relative path"
        if decoded_path.startswith("/") or decoded_path.endswith("/"):
            return "pinned tree contains an unsafe relative path"
        for segment in decoded_path.split("/"):
            if (
                segment in ("", ".", "..", ".git")
                or SUBDIR_SEGMENT_PATTERN.fullmatch(segment) is None
            ):
                return "pinned tree contains an unsafe relative path"
    return None


def _validate_source_mod_name(
    metadata: dict[str, object],
    errors: list[ValidationError],
) -> None:
    if "name" not in metadata:
        errors.append(
            ValidationError("source", "missing_field", "mod.json or mod.jsonc is missing required 'mod.name'")
        )
        return
    raw_name = metadata["name"]
    if isinstance(raw_name, str):
        if len(raw_name.strip()) == 0:
            errors.append(
                ValidationError("source", "invalid_source", "mod.name must not be empty")
            )
        return
    if isinstance(raw_name, dict) and len(raw_name) > 0:
        for locale, label in raw_name.items():
            if (
                not isinstance(locale, str)
                or len(locale.strip()) == 0
                or not isinstance(label, str)
                or len(label.strip()) == 0
            ):
                errors.append(
                    ValidationError(
                        "source",
                        "invalid_source",
                        "mod.name localized entries must map non-empty locales to non-empty strings",
                    )
                )
                return
        return
    errors.append(
        ValidationError(
            "source",
            "invalid_source",
            "mod.name must be a non-empty string or localized string map",
        )
    )


def _validate_source_mod_game(
    metadata: dict[str, object],
    errors: list[ValidationError],
) -> None:
    if "game" not in metadata:
        errors.append(
            ValidationError("source", "missing_field", "mod.json or mod.jsonc is missing required 'mod.game'")
        )
        return
    raw_game = metadata["game"]
    if not isinstance(raw_game, str) or len(raw_game.strip()) == 0:
        errors.append(
            ValidationError("source", "invalid_source", "mod.game must be a non-empty string")
        )


def _parse_source_requires(
    raw_requires: object,
    mod_id: str | None,
    errors: list[ValidationError],
) -> tuple[str, ...]:
    if not isinstance(raw_requires, list):
        errors.append(
            ValidationError("source", "invalid_source", "mod.requires must be an array of mod IDs")
        )
        return ()
    if len(raw_requires) > MAX_REQUIRES:
        errors.append(
            ValidationError(
                "source",
                "too_many_items",
                f"mod.requires exceeds maximum of {MAX_REQUIRES} items",
            )
        )
        return ()

    seen_requires: set[str] = set()
    validated_requires: list[str] = []
    for entry in raw_requires:
        dependency_id = _validate_mod_slug(entry, "mod.requires", "source", errors)
        if dependency_id is None:
            continue
        if mod_id is not None and dependency_id == mod_id:
            errors.append(
                ValidationError("source", "self_dependency", f"mod '{mod_id}' cannot require itself")
            )
            continue
        if dependency_id in seen_requires:
            errors.append(
                ValidationError(
                    "source",
                    "duplicate_requirement",
                    f"duplicate mod.requires entry '{dependency_id}'",
                )
            )
            continue
        seen_requires.add(dependency_id)
        validated_requires.append(dependency_id)
    return tuple(validated_requires)


def _is_section_json_filename(filename: str) -> bool:
    dot_index = filename.rfind(".")
    if dot_index <= 0:
        return False
    return filename[dot_index:].lower() in SECTION_JSON_EXTENSIONS


def _collect_section_file_specs(
    blobs: dict[bytes, str],
) -> tuple[tuple[_SectionFileSpec, ...], str | None]:
    section_specs: list[_SectionFileSpec] = []
    visited_entries: set[tuple[str, ...]] = set()

    for blob_path in sorted(blobs):
        relative_path = blob_path.decode("ascii")
        segments = relative_path.split("/")
        section = segments[0]
        if section not in CONTENT_MOD_SECTION_DIRECTORIES:
            continue

        if len(segments) == 1:
            return (), f"section entry '{section}' is not a directory"

        subdirectory_depth = len(segments) - 2
        if subdirectory_depth > MAX_SECTION_DIRECTORY_DEPTH:
            return (
                (),
                f"{relative_path}: section subdirectory nesting exceeds depth limit",
            )

        for prefix_length in range(2, len(segments) + 1):
            visited_entries.add(tuple(segments[:prefix_length]))
        if len(visited_entries) > MAX_SECTION_VISITED_ENTRIES:
            return (), "content-mod directory holds too many section filesystem entries"

        if not _is_section_json_filename(segments[-1]):
            continue

        if len(section_specs) >= MAX_SECTION_FILES:
            return (
                (),
                f"content-mod directory holds at most {MAX_SECTION_FILES} section files",
            )

        section_specs.append(
            _SectionFileSpec(
                section=section,
                relative_path=relative_path,
                object_id=blobs[blob_path],
            )
        )

    section_specs.sort(key=lambda item: (item.section, item.relative_path))
    return tuple(section_specs), None


def _read_section_files(
    process: subprocess.Popen[bytes],
    section_specs: tuple[_SectionFileSpec, ...],
    manifest_byte_count: int,
) -> tuple[_SectionSourceFile, ...]:
    assert process.stdout is not None
    total_authoring_bytes = manifest_byte_count
    section_files: list[_SectionSourceFile] = []

    for spec in section_specs:
        size = _request_blob(process, spec.object_id)
        if size > MAX_DOCUMENT_BYTES:
            raise SourceReadError(
                f"{spec.relative_path}: section file exceeds the SDK size limit"
            )
        total_authoring_bytes += size
        if total_authoring_bytes > MAX_AUTHORING_DIRECTORY_BYTES:
            raise SourceReadError(
                "content-mod directory exceeds the SDK total authoring size limit"
            )
        content_bytes = b"".join(_chunks(process.stdout, size))
        section_files.append(
            _SectionSourceFile(
                section=spec.section,
                relative_path=spec.relative_path,
                content_bytes=content_bytes,
            )
        )

    return tuple(section_files)


def _parse_jsonc_bytes(raw_bytes: bytes) -> object:
    decoded_text = raw_bytes.decode("utf-8")
    parsed: object = json.loads(
        _strip_jsonc(decoded_text),
        object_pairs_hook=_unique_fields,
        parse_constant=_reject_nonstandard_number,
    )
    _check_json_structure(parsed)
    return parsed


def _validate_section_file_content(section_file: _SectionSourceFile) -> ValidationError | None:
    if b"\x00" in section_file.content_bytes:
        return ValidationError(
            "source",
            "invalid_source",
            f"{section_file.relative_path}: section file contains a NUL byte",
        )

    try:
        parsed_section = _parse_jsonc_bytes(section_file.content_bytes)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return ValidationError(
            "source",
            "invalid_source",
            f"{section_file.relative_path}: invalid or ambiguous section JSON or JSONC",
        )

    if isinstance(parsed_section, list):
        return None

    if not isinstance(parsed_section, dict):
        return ValidationError(
            "source",
            "invalid_source",
            f"{section_file.relative_path}: section file must hold an object or an array",
        )

    if "$schema" in parsed_section and not isinstance(parsed_section["$schema"], str):
        return ValidationError(
            "source",
            "invalid_source",
            f"{section_file.relative_path}: section '$schema' must be a string",
        )
    return None


def _validate_section_files(
    manifest: dict[str, object],
    section_files: tuple[_SectionSourceFile, ...],
    errors: list[ValidationError],
) -> None:
    reported_invalid_sections: set[str] = set()
    if "trainers" in manifest and not isinstance(manifest["trainers"], list):
        reported_invalid_sections.add("trainers")

    for section_file in section_files:
        content_error = _validate_section_file_content(section_file)
        if content_error is not None:
            errors.append(content_error)
            continue

        section_name = section_file.section
        if section_name not in manifest or isinstance(manifest[section_name], list):
            continue
        if section_name in reported_invalid_sections:
            continue
        reported_invalid_sections.add(section_name)
        errors.append(
            ValidationError(
                "source",
                "invalid_source",
                f"{section_file.relative_path}: manifest section '{section_name}' must be an array",
            )
        )


def _parse_source_document(
    document_bytes: bytes,
    computed_sha256: str,
    section_files: tuple[_SectionSourceFile, ...] = (),
) -> tuple[_SourceFacts | None, list[ValidationError]]:
    if b"\x00" in document_bytes:
        return None, [
            ValidationError("source", "invalid_source", "root mod document contains a NUL byte")
        ]

    try:
        parsed = _parse_jsonc_bytes(document_bytes)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None, [
            ValidationError("source", "invalid_source", "invalid or ambiguous mod.json or mod.jsonc")
        ]

    if not isinstance(parsed, dict) or parsed.get("format") != "gen3-content-mod":
        return None, [
            ValidationError("source", "invalid_source", "invalid mod.json or mod.jsonc format")
        ]

    format_version = parsed.get("format_version")
    if not is_strict_int(format_version) or format_version not in SUPPORTED_FORMAT_VERSIONS:
        return None, [
            ValidationError(
                "source",
                "invalid_source",
                "unsupported mod.json or mod.jsonc format_version",
            )
        ]

    metadata = parsed.get("mod")
    if not isinstance(metadata, dict):
        return None, [
            ValidationError("source", "invalid_source", "missing mod object in mod.json or mod.jsonc")
        ]

    errors: list[ValidationError] = []
    mod_id = _validate_mod_slug(metadata.get("id"), "mod.id", "source", errors)

    parsed_version = parse_stable_version(metadata.get("version"))
    if isinstance(parsed_version, str):
        errors.append(
            ValidationError("source", "invalid_version", f"invalid mod.version: {parsed_version}")
        )
        valid_version: StableVersion | None = None
    else:
        valid_version = parsed_version

    _validate_source_mod_name(metadata, errors)
    _validate_source_mod_game(metadata, errors)
    validated_requires = _parse_source_requires(metadata.get("requires", []), mod_id, errors)

    if section_files:
        _validate_section_files(parsed, section_files, errors)

    if "trainers" not in parsed and not section_files:
        errors.append(
            ValidationError(
                "source",
                "missing_field",
                "mod.json or mod.jsonc is missing required top-level 'trainers' array",
            )
        )
    elif "trainers" in parsed and not isinstance(parsed["trainers"], list):
        errors.append(
            ValidationError(
                "source",
                "invalid_source",
                "top-level 'trainers' in mod.json or mod.jsonc must be an array",
            )
        )

    if errors or mod_id is None or valid_version is None:
        return None, errors

    assert isinstance(format_version, int)
    return (
        _SourceFacts(
            mod_id=mod_id,
            version=valid_version,
            requires=validated_requires,
            format_version=format_version,
            required_features=derive_required_features(format_version),
            sha256=computed_sha256,
        ),
        [],
    )


def _read_reviewed_source(
    origin: ReviewedOrigin,
    source_dir: Path,
) -> tuple[_SourceFacts | None, list[ValidationError]]:
    objects_dir = source_dir / "objects"
    manifest_proxy = _manifest_proxy_for_origin(origin)
    try:
        with tempfile.TemporaryDirectory() as temp_dir:
            isolated_git = Path(temp_dir)
            _git(isolated_git, "init", "--quiet", "--bare", "--template=", "--object-format=sha1")
            blobs = _pinned_blobs(manifest_proxy, objects_dir, isolated_git)
            if isinstance(blobs, str):
                return None, [ValidationError("source", "invalid_source", blobs)]
            if _contains_forbidden_payload_metadata(blobs):
                return None, [
                    ValidationError(
                        "source",
                        "forbidden_payload_metadata",
                        "hub-submission.json must sit next to, never inside, the payload root",
                    )
                ]
            path_error = _validate_payload_tree_paths(blobs)
            if path_error is not None:
                return None, [ValidationError("source", "invalid_source", path_error)]
            if len(blobs.keys() & DOCUMENTS) != 1:
                return None, [
                    ValidationError(
                        "source",
                        "invalid_source",
                        "expected exactly one root mod.json or mod.jsonc",
                    )
                ]
            section_specs, section_tree_error = _collect_section_file_specs(blobs)
            if section_tree_error is not None:
                return None, [ValidationError("source", "invalid_source", section_tree_error)]
            with _reader(isolated_git, ["cat-file", "--batch"], objects_dir) as process:
                computed_sha256, document_bytes = _hash_tree(process, blobs)
                section_files = _read_section_files(
                    process,
                    section_specs,
                    len(document_bytes),
                )
    except SourceReadError as error:
        return None, [ValidationError("source", "invalid_source", str(error))]
    except (OSError, subprocess.CalledProcessError):
        return None, [
            ValidationError(
                "source",
                "invalid_source",
                "cannot read pinned commit, subdir or blob from reviewed Git store",
            )
        ]

    return _parse_source_document(document_bytes, computed_sha256, section_files)


def _check_object_keys(
    raw_object: dict[str, object],
    required_keys: frozenset[str],
    source_label: str,
    errors: list[ValidationError],
) -> None:
    for key in sorted(required_keys - raw_object.keys()):
        errors.append(ValidationError(source_label, "missing_field", f"missing required field '{key}'"))

    for key in sorted(raw_object.keys() - required_keys):
        if key in FORBIDDEN_AUTHOR_FIELDS:
            errors.append(
                ValidationError(
                    source_label,
                    "forbidden_claim_field",
                    f"forbidden trust, origin, display or runtime field '{key}'",
                )
            )
        else:
            errors.append(
                ValidationError(source_label, "unknown_field", f"unexpected field '{key}'")
            )


def _check_self_dependency(
    mod_id: str | None,
    requires: tuple[RequirementClaim, ...] | None,
    source_label: str,
    errors: list[ValidationError],
) -> None:
    if mod_id is None or requires is None:
        return
    for claim in requires:
        if claim.mod_id == mod_id:
            errors.append(
                ValidationError(
                    source_label,
                    "self_dependency",
                    f"mod '{mod_id}' cannot require itself",
                )
            )


def _parse_requirement_claims(
    raw_requires: object,
    source_label: str,
    *,
    require_canonical_order: bool,
    errors: list[ValidationError],
) -> tuple[RequirementClaim, ...] | None:
    if not isinstance(raw_requires, list):
        errors.append(ValidationError(source_label, "invalid_type", "'requires' must be an array"))
        return None
    if len(raw_requires) > MAX_REQUIRES:
        errors.append(
            ValidationError(
                source_label,
                "too_many_items",
                f"'requires' may contain at most {MAX_REQUIRES} items",
            )
        )
        return None

    seen_ids: set[str] = set()
    claims: list[RequirementClaim] = []
    for index, entry in enumerate(raw_requires):
        item_label = f"{source_label}.requires[{index}]"
        if not isinstance(entry, dict):
            errors.append(
                ValidationError(item_label, "invalid_type", "requirement entry must be an object")
            )
            continue

        _check_object_keys(entry, REQUIREMENT_OBJECT_KEYS, item_label, errors)
        dependency_id = _validate_mod_slug(entry.get("id"), "id", item_label, errors)
        parsed_range = parse_version_range(entry.get("range"))
        if isinstance(parsed_range, str):
            errors.append(
                ValidationError(item_label, "invalid_range", f"invalid requirement range: {parsed_range}")
            )
            continue
        if dependency_id is None:
            continue
        if dependency_id in seen_ids:
            errors.append(
                ValidationError(
                    item_label,
                    "duplicate_requirement",
                    f"duplicate requirement target '{dependency_id}'",
                )
            )
            continue
        seen_ids.add(dependency_id)
        claims.append(RequirementClaim(mod_id=dependency_id, version_range=parsed_range))

    if require_canonical_order and claims:
        ordered_ids = [claim.mod_id for claim in claims]
        if ordered_ids != sorted(ordered_ids):
            errors.append(
                ValidationError(
                    source_label,
                    "noncanonical_order",
                    "'requires' must be sorted in ascending ASCII order by id",
                )
            )
    return tuple(claims)


def _parse_feature_list(
    raw_features: object,
    source_label: str,
    *,
    require_canonical_order: bool,
    errors: list[ValidationError],
) -> tuple[str, ...] | None:
    if not isinstance(raw_features, list):
        errors.append(
            ValidationError(source_label, "invalid_type", "'required_features' must be an array")
        )
        return None
    if len(raw_features) > MAX_REQUIRED_FEATURES:
        errors.append(
            ValidationError(
                source_label,
                "too_many_items",
                f"'required_features' may contain at most {MAX_REQUIRED_FEATURES} items",
            )
        )
        return None

    seen_features: set[str] = set()
    validated: list[str] = []
    for index, entry in enumerate(raw_features):
        item_label = f"{source_label}.required_features[{index}]"
        if (
            not isinstance(entry, str)
            or "\x00" in entry
            or not entry.isascii()
            or len(entry) > MAX_FEATURE_LENGTH
            or FEATURE_PATTERN.fullmatch(entry) is None
        ):
            errors.append(
                ValidationError(
                    item_label,
                    "invalid_required_feature",
                    f"malformed required feature {entry!r}",
                )
            )
            continue
        if entry in seen_features:
            errors.append(
                ValidationError(
                    item_label,
                    "duplicate_required_feature",
                    f"duplicate required feature '{entry}'",
                )
            )
            continue
        if entry not in SUPPORTED_FEATURES:
            errors.append(
                ValidationError(
                    item_label,
                    "unsupported_required_feature",
                    f"unsupported required feature '{entry}'",
                )
            )
            continue
        seen_features.add(entry)
        validated.append(entry)

    if require_canonical_order and validated and validated != sorted(validated):
        errors.append(
            ValidationError(
                source_label,
                "noncanonical_order",
                "'required_features' must be sorted in ascending ASCII order",
            )
        )
    return tuple(validated)


def _load_author_metadata(
    author_input_path: Path | None,
) -> tuple[_AuthorMetadata | None, list[ValidationError]]:
    if author_input_path is None:
        return None, [
            ValidationError(
                "author_input",
                "missing_author_input",
                "independent hub-submission.json input is required; a generated claim cannot verify itself",
            )
        ]

    raw_object, load_errors = _load_strict_json_object(
        author_input_path,
        "author_input",
        max_bytes=MAX_AUTHOR_CLAIMS_BYTES,
    )
    if raw_object is None:
        return None, load_errors

    errors: list[ValidationError] = []
    _check_object_keys(raw_object, AUTHOR_INPUT_KEYS, "author_input", errors)

    parsed_engine = parse_stable_version(raw_object.get("engine_min"))
    if isinstance(parsed_engine, str):
        errors.append(
            ValidationError("author_input", "invalid_engine_min", f"invalid engine_min: {parsed_engine}")
        )
        valid_engine: StableVersion | None = None
    else:
        valid_engine = parsed_engine

    requires = _parse_requirement_claims(
        raw_object.get("requires"),
        "author_input",
        require_canonical_order=False,
        errors=errors,
    )
    features = _parse_feature_list(
        raw_object.get("required_features"),
        "author_input",
        require_canonical_order=False,
        errors=errors,
    )

    if errors or valid_engine is None or requires is None or features is None:
        return None, errors
    return _AuthorMetadata(
        engine_min=valid_engine,
        requires=requires,
        required_features=features,
    ), []


def _bind_author_metadata_to_source(
    source_facts: _SourceFacts,
    author_metadata: _AuthorMetadata,
) -> tuple[TechnicalSubmission | None, list[ValidationError]]:
    errors: list[ValidationError] = []
    declared_ids = set(source_facts.requires)
    author_by_id = {claim.mod_id: claim for claim in author_metadata.requires}

    for missing_id in sorted(declared_ids - author_by_id.keys()):
        errors.append(
            ValidationError(
                "author_input",
                "missing_requirement_range",
                f"declared mod.requires target '{missing_id}' is missing an explicit range in hub-submission.json",
            )
        )

    for invented_id in sorted(author_by_id.keys() - declared_ids):
        errors.append(
            ValidationError(
                "author_input",
                "invented_requirement",
                f"hub-submission.json requirement '{invented_id}' is not declared in mod.requires",
            )
        )

    _check_self_dependency(source_facts.mod_id, author_metadata.requires, "author_input", errors)

    derived_features = set(source_facts.required_features)
    claimed_features = set(author_metadata.required_features)

    for omitted_feature in sorted(derived_features - claimed_features):
        errors.append(
            ValidationError(
                "author_input",
                "omitted_required_feature",
                f"hub-submission.json omitted derived required feature '{omitted_feature}'",
            )
        )

    for extra_feature in sorted(claimed_features - derived_features):
        errors.append(
            ValidationError(
                "author_input",
                "unsupported_required_feature",
                f"feature '{extra_feature}' is not derivable from source format_version {source_facts.format_version}",
            )
        )

    if errors:
        return None, errors

    ordered_requires = tuple(sorted(author_metadata.requires, key=lambda claim: claim.mod_id))
    ordered_features = tuple(sorted(author_metadata.required_features))
    return (
        TechnicalSubmission(
            mod_id=source_facts.mod_id,
            version=source_facts.version,
            engine_min=author_metadata.engine_min,
            requires=ordered_requires,
            required_features=ordered_features,
            sha256=source_facts.sha256,
        ),
        [],
    )


def _load_submission_claim(
    submission_path: Path,
) -> tuple[TechnicalSubmission | None, list[ValidationError]]:
    raw_object, load_errors = _load_strict_json_object(
        submission_path,
        "submission",
        max_bytes=MAX_SUBMISSION_BYTES,
    )
    if raw_object is None:
        return None, load_errors

    errors: list[ValidationError] = []
    _check_object_keys(raw_object, SUBMISSION_KEYS, "submission", errors)

    if raw_object.get("format") != SUBMISSION_FORMAT:
        errors.append(
            ValidationError(
                "submission",
                "invalid_format",
                f"'format' must be '{SUBMISSION_FORMAT}'",
            )
        )

    format_version = raw_object.get("format_version")
    if not is_strict_int(format_version) or format_version != SUBMISSION_FORMAT_VERSION:
        errors.append(
            ValidationError(
                "submission",
                "invalid_format_version",
                f"'format_version' must be integer {SUBMISSION_FORMAT_VERSION}",
            )
        )

    mod_id = _validate_mod_slug(raw_object.get("id"), "id", "submission", errors)

    parsed_version = parse_stable_version(raw_object.get("version"))
    if isinstance(parsed_version, str):
        errors.append(
            ValidationError("submission", "invalid_version", f"invalid version: {parsed_version}")
        )
        valid_version: StableVersion | None = None
    else:
        valid_version = parsed_version

    parsed_engine = parse_stable_version(raw_object.get("engine_min"))
    if isinstance(parsed_engine, str):
        errors.append(
            ValidationError("submission", "invalid_engine_min", f"invalid engine_min: {parsed_engine}")
        )
        valid_engine: StableVersion | None = None
    else:
        valid_engine = parsed_engine

    requires = _parse_requirement_claims(
        raw_object.get("requires"),
        "submission",
        require_canonical_order=True,
        errors=errors,
    )
    _check_self_dependency(mod_id, requires, "submission", errors)

    features = _parse_feature_list(
        raw_object.get("required_features"),
        "submission",
        require_canonical_order=True,
        errors=errors,
    )

    sha256 = raw_object.get("sha256")
    if not isinstance(sha256, str) or SHA256_PATTERN.fullmatch(sha256) is None:
        errors.append(
            ValidationError(
                "submission",
                "invalid_sha256",
                "'sha256' must be a 64-character lowercase hexadecimal digest",
            )
        )
        valid_sha256: str | None = None
    else:
        valid_sha256 = sha256

    if (
        errors
        or mod_id is None
        or valid_version is None
        or valid_engine is None
        or requires is None
        or features is None
        or valid_sha256 is None
    ):
        return None, errors

    return (
        TechnicalSubmission(
            mod_id=mod_id,
            version=valid_version,
            engine_min=valid_engine,
            requires=requires,
            required_features=features,
            sha256=valid_sha256,
        ),
        [],
    )


def _compare_submissions(
    expected: TechnicalSubmission,
    claimed: TechnicalSubmission,
) -> list[ValidationError]:
    errors: list[ValidationError] = []

    if claimed.mod_id != expected.mod_id:
        errors.append(
            ValidationError(
                "submission.id",
                "claim_mismatch",
                f"claimed id '{claimed.mod_id}' does not match reviewed source '{expected.mod_id}'",
            )
        )

    if claimed.version != expected.version:
        errors.append(
            ValidationError(
                "submission.version",
                "claim_mismatch",
                f"claimed version '{claimed.version.canonical()}' does not match reviewed source '{expected.version.canonical()}'",
            )
        )

    if claimed.engine_min != expected.engine_min:
        errors.append(
            ValidationError(
                "submission.engine_min",
                "claim_mismatch",
                f"claimed engine_min '{claimed.engine_min.canonical()}' does not match author input '{expected.engine_min.canonical()}'",
            )
        )

    expected_requirements = {claim.mod_id: claim.version_range for claim in expected.requires}
    claimed_requirements = {claim.mod_id: claim.version_range for claim in claimed.requires}

    for missing_id in sorted(expected_requirements.keys() - claimed_requirements.keys()):
        errors.append(
            ValidationError(
                f"submission.requires.{missing_id}",
                "lost_requirement",
                f"submission omitted required dependency '{missing_id}' ({expected_requirements[missing_id].raw})",
            )
        )

    for extra_id in sorted(claimed_requirements.keys() - expected_requirements.keys()):
        errors.append(
            ValidationError(
                f"submission.requires.{extra_id}",
                "extra_requirement",
                f"submission added unexpected dependency '{extra_id}' ({claimed_requirements[extra_id].raw})",
            )
        )

    for shared_id in sorted(expected_requirements.keys() & claimed_requirements.keys()):
        expected_range = expected_requirements[shared_id]
        claimed_range = claimed_requirements[shared_id]
        if claimed_range.raw != expected_range.raw:
            qualifier = "broadened" if claimed_range.is_broader_than(expected_range) else "altered"
            errors.append(
                ValidationError(
                    f"submission.requires.{shared_id}",
                    "altered_requirement_range",
                    f"requirement '{shared_id}' range {qualifier}: claimed '{claimed_range.raw}', expected '{expected_range.raw}'",
                )
            )

    expected_features = set(expected.required_features)
    claimed_features = set(claimed.required_features)

    for omitted in sorted(expected_features - claimed_features):
        errors.append(
            ValidationError(
                "submission.required_features",
                "omitted_required_feature",
                f"submission omitted required feature '{omitted}'",
            )
        )

    for extra in sorted(claimed_features - expected_features):
        errors.append(
            ValidationError(
                "submission.required_features",
                "extra_required_feature",
                f"submission added unexpected required feature '{extra}'",
            )
        )

    if claimed.sha256 != expected.sha256:
        errors.append(
            ValidationError(
                "submission.sha256",
                "digest_mismatch",
                f"claimed sha256 '{claimed.sha256}' does not match reviewed raw tree digest '{expected.sha256}'",
            )
        )

    return errors


def build_expected_submission(
    origin: ReviewedOrigin | None,
    sources: dict[str, Path],
    author_input_path: Path | None,
) -> tuple[TechnicalSubmission | None, tuple[ValidationError, ...]]:
    origin_errors = _validate_origin(origin, sources)
    author_metadata, author_errors = _load_author_metadata(author_input_path)
    errors: list[ValidationError] = [*origin_errors, *author_errors]

    if origin_errors or origin is None:
        return None, tuple(errors)

    source_facts, source_errors = _read_reviewed_source(origin, sources[origin.repository])
    errors.extend(source_errors)
    if errors or source_facts is None or author_metadata is None:
        return None, tuple(errors)

    expected, bind_errors = _bind_author_metadata_to_source(source_facts, author_metadata)
    if bind_errors or expected is None:
        return None, tuple(bind_errors)
    return expected, ()


def _validate_submission_origin_against_approved_origins(
    origin: ReviewedOrigin | None,
    expected: TechnicalSubmission | None,
    claimed: TechnicalSubmission | None,
    approved_origins: Mapping[str, object],
) -> list[ValidationError]:
    source_submission = expected if expected is not None else claimed
    if origin is None or source_submission is None:
        return validate_catalog_origins(NormalizedCatalog(), approved_origins)

    subdir_errors: list[ValidationError] = []
    if origin.subdir is not None:
        validate_subdir(origin.subdir, "origin", subdir_errors)
    if (
        validate_canonical_repository(origin.repository) is None
        or COMMIT_SHA_PATTERN.fullmatch(origin.commit) is None
        or subdir_errors
    ):
        return validate_catalog_origins(NormalizedCatalog(), approved_origins)

    candidate_release = ValidatedSubmissionRecord(
        submission=source_submission,
        origin=origin,
    ).to_v2_release_record()
    candidate_catalog = NormalizedCatalog(
        format_version=V2_FORMAT_VERSION,
        mods=(
            ModHistory(
                schema_version=V2_SCHEMA_VERSION,
                mod_id=source_submission.mod_id,
                name=source_submission.mod_id,
                description=source_submission.mod_id,
                authors=(),
                tags=(),
                releases=(candidate_release,),
            ),
        ),
    )
    return validate_catalog_origins(candidate_catalog, approved_origins)


def check_submission(
    submission_path: Path,
    author_input_path: Path | None,
    origin: ReviewedOrigin | None,
    sources: dict[str, Path],
    *,
    approved_origins: Mapping[str, object] | None = None,
) -> SubmissionCheckResult:
    if author_input_path is not None and _paths_alias(submission_path, author_input_path):
        return SubmissionCheckResult(
            record=None,
            errors=(
                ValidationError(
                    "author_input",
                    "submission_aliases_author_input",
                    "submission and independent hub-submission.json author input must be distinct files",
                ),
            ),
        )

    claimed, claim_errors = _load_submission_claim(submission_path)
    expected, expected_errors = build_expected_submission(origin, sources, author_input_path)
    errors: list[ValidationError] = [*expected_errors, *claim_errors]

    if approved_origins is not None:
        _append_unique_errors(
            errors,
            _validate_submission_origin_against_approved_origins(
                origin,
                expected,
                claimed,
                approved_origins,
            ),
        )

    if errors or expected is None or claimed is None or origin is None:
        return SubmissionCheckResult(record=None, errors=tuple(errors))

    comparison_errors = _compare_submissions(expected, claimed)
    if comparison_errors:
        return SubmissionCheckResult(record=None, errors=tuple(comparison_errors))

    return SubmissionCheckResult(
        record=ValidatedSubmissionRecord(submission=expected, origin=origin),
        errors=(),
    )


def _check_sample_providers(
    records: list[ValidatedSubmissionRecord],
    versions_by_id: dict[str, list[StableVersion]],
    errors: list[ValidationError],
) -> None:
    for record in records:
        for requirement in record.submission.requires:
            candidates = versions_by_id.get(requirement.mod_id, [])
            if any(requirement.version_range.contains(candidate) for candidate in candidates):
                continue
            errors.append(
                ValidationError(
                    record.submission.mod_id,
                    "missing_provider",
                    f"no compatible provider for '{requirement.mod_id}' matching '{requirement.version_range.raw}'",
                )
            )


def build_provisional_catalog_sample(
    records: Iterable[ValidatedSubmissionRecord],
) -> tuple[dict[str, object] | None, tuple[ValidationError, ...]]:
    record_list = list(records)
    errors: list[ValidationError] = []
    seen_releases: set[tuple[str, StableVersion]] = set()
    versions_by_id: dict[str, list[StableVersion]] = {}

    for record in record_list:
        release_key = (record.submission.mod_id, record.submission.version)
        if release_key in seen_releases:
            errors.append(
                ValidationError(
                    record.submission.mod_id,
                    "duplicate_release",
                    f"duplicate release '{record.submission.mod_id}@{record.submission.version.canonical()}'",
                )
            )
            continue
        seen_releases.add(release_key)
        versions_by_id.setdefault(record.submission.mod_id, []).append(record.submission.version)

    _check_sample_providers(record_list, versions_by_id, errors)
    if errors:
        return None, tuple(errors)

    sorted_records = sorted(
        record_list,
        key=lambda item: (item.submission.mod_id, item.submission.version),
    )
    return (
        {
            "format": SAMPLE_CATALOG_FORMAT,
            "format_version": SAMPLE_CATALOG_FORMAT_VERSION,
            "entries": [record.to_sample_entry() for record in sorted_records],
        },
        (),
    )


def _validate_mod_metadata_values(
    raw_name: object,
    raw_description: object,
    raw_authors: object,
    raw_tags: object,
    subject: str,
) -> tuple[SubmissionHistoryModMetadata | None, list[ValidationError]]:
    errors: list[ValidationError] = []
    valid_name = validate_non_empty_text(raw_name, "name", MAX_NAME_LENGTH, subject, errors)
    if valid_name is not None and "\x00" in valid_name:
        errors.append(
            ValidationError(subject, "invalid_text", "'name' must not contain NUL characters")
        )

    valid_description = validate_non_empty_text(
        raw_description,
        "description",
        MAX_DESCRIPTION_LENGTH,
        subject,
        errors,
    )
    if valid_description is not None and "\x00" in valid_description:
        errors.append(
            ValidationError(
                subject, "invalid_text", "'description' must not contain NUL characters"
            )
        )

    authors_input = list(raw_authors) if isinstance(raw_authors, tuple) else raw_authors
    valid_authors = _validate_authors(authors_input, subject, errors)
    if valid_authors is not None and any("\x00" in author for author in valid_authors):
        errors.append(
            ValidationError(subject, "invalid_authors", "'authors' must not contain NUL characters")
        )

    tags_input = list(raw_tags) if isinstance(raw_tags, tuple) else raw_tags
    valid_tags = validate_slug_list(tags_input, "tags", MAX_TAGS, MAX_TAG_LENGTH, subject, errors)

    if (
        errors
        or valid_name is None
        or valid_description is None
        or valid_authors is None
        or valid_tags is None
    ):
        return None, errors

    return (
        SubmissionHistoryModMetadata(
            name=valid_name,
            description=valid_description,
            authors=valid_authors,
            tags=valid_tags,
        ),
        [],
    )


def load_mod_metadata_file(
    mod_metadata_path: Path,
) -> tuple[SubmissionHistoryModMetadata | None, tuple[ValidationError, ...]]:
    raw_object, load_errors = _load_strict_json_object(
        mod_metadata_path,
        "mod_metadata",
        max_bytes=MAX_AUTHOR_CLAIMS_BYTES,
    )
    if raw_object is None:
        return None, tuple(load_errors)

    errors: list[ValidationError] = []
    for missing_key in sorted(MOD_METADATA_REQUIRED_KEYS - raw_object.keys()):
        errors.append(
            ValidationError("mod_metadata", "missing_field", f"missing required field '{missing_key}'")
        )
    for extra_key in sorted(raw_object.keys() - MOD_METADATA_ALLOWED_KEYS):
        if extra_key in FORBIDDEN_AUTHOR_FIELDS:
            errors.append(
                ValidationError(
                    "mod_metadata",
                    "forbidden_claim_field",
                    f"forbidden trust, origin, display or runtime field '{extra_key}'",
                )
            )
        else:
            errors.append(
                ValidationError("mod_metadata", "unknown_field", f"unexpected field '{extra_key}'")
            )

    raw_tags: object = raw_object["tags"] if "tags" in raw_object else []
    validated_metadata, value_errors = _validate_mod_metadata_values(
        raw_object.get("name"),
        raw_object.get("description"),
        raw_object.get("authors"),
        raw_tags,
        "mod_metadata",
    )
    errors.extend(value_errors)
    if errors or validated_metadata is None:
        return None, tuple(errors)
    return validated_metadata, ()


def _release_satisfies_dependency(
    dependency: ReleaseDependency,
    candidate_version: tuple[int, int, int],
) -> bool:
    if isinstance(dependency, str):
        return True
    parsed_range = parse_release_version_range(dependency.version_range)
    if not isinstance(parsed_range, ReleaseVersionRange):
        return False
    return parsed_range.contains(candidate_version)


def _all_dependencies_well_founded(
    release: ReleaseRecord,
    active_by_mod: Mapping[str, tuple[tuple[ReleaseRecord, tuple[int, int, int]], ...]],
    well_founded: set[tuple[str, str]],
) -> bool:
    for dependency in release.requires:
        dependency_mod_id = dependency if isinstance(dependency, str) else dependency.mod_id
        dependency_entries = active_by_mod.get(dependency_mod_id, ())
        if not any(
            (dependency_mod_id, dependency_release.version) in well_founded
            and _release_satisfies_dependency(dependency, dependency_version)
            for dependency_release, dependency_version in dependency_entries
        ):
            return False
    return True


def _has_unavoidable_active_cycle_for_mod(
    target_mod_id: str,
    catalog: NormalizedCatalog,
) -> bool:
    active_by_mod: dict[str, tuple[tuple[ReleaseRecord, tuple[int, int, int]], ...]] = {}
    for mod_history in catalog.mods:
        active_entries: list[tuple[ReleaseRecord, tuple[int, int, int]]] = []
        for release in mod_history.releases:
            if not release.is_active:
                continue
            parsed_version = parse_canonical_version(release.version)
            if parsed_version is not None:
                active_entries.append((release, parsed_version))
        if active_entries:
            active_by_mod[mod_history.mod_id] = tuple(active_entries)

    if target_mod_id not in active_by_mod:
        return False

    well_founded: set[tuple[str, str]] = set()
    changed = True
    while changed:
        changed = False
        for owner_mod_id, release_entries in active_by_mod.items():
            for release, _version_tuple in release_entries:
                release_key = (owner_mod_id, release.version)
                if release_key in well_founded:
                    continue
                if _all_dependencies_well_founded(release, active_by_mod, well_founded):
                    well_founded.add(release_key)
                    changed = True

    if any(
        (target_mod_id, release.version) in well_founded
        for release, _version_tuple in active_by_mod[target_mod_id]
    ):
        return False

    visited: set[tuple[str, str]] = set()
    pending: list[tuple[str, ReleaseRecord]] = [
        (target_mod_id, release) for release, _version_tuple in active_by_mod[target_mod_id]
    ]
    while pending:
        _current_mod_id, current_release = pending.pop()
        for dependency in current_release.requires:
            dependency_mod_id = dependency if isinstance(dependency, str) else dependency.mod_id
            for dependency_release, dependency_version in active_by_mod.get(dependency_mod_id, ()):
                dependency_key = (dependency_mod_id, dependency_release.version)
                if dependency_key in well_founded:
                    continue
                if not _release_satisfies_dependency(dependency, dependency_version):
                    continue
                if dependency_mod_id == target_mod_id:
                    return True
                if dependency_key not in visited:
                    visited.add(dependency_key)
                    pending.append((dependency_mod_id, dependency_release))
    return False


def _index_reviewed_history(
    reviewed_history: NormalizedCatalog,
    errors: list[ValidationError],
) -> dict[str, ModHistory]:
    mods_by_id: dict[str, ModHistory] = {}
    for mod_history in reviewed_history.mods:
        if mod_history.mod_id in mods_by_id:
            errors.append(
                ValidationError(
                    mod_history.mod_id,
                    "duplicate_id",
                    f"reviewed history contains duplicate mod id '{mod_history.mod_id}'",
                )
            )
            continue
        mods_by_id[mod_history.mod_id] = mod_history
    return mods_by_id


def _validate_submission_providers(
    record: ValidatedSubmissionRecord,
    mods_by_id: Mapping[str, ModHistory],
    errors: list[ValidationError],
) -> None:
    mod_id = record.submission.mod_id
    for claim in record.submission.requires:
        if claim.mod_id == mod_id:
            errors.append(
                ValidationError(
                    mod_id,
                    "self_dependency",
                    f"mod '{mod_id}' cannot require itself",
                )
            )
            continue

        provider_mod = mods_by_id.get(claim.mod_id)
        has_compatible_provider = False
        if provider_mod is not None:
            for release in provider_mod.releases:
                if not release.is_active:
                    continue
                parsed_version = parse_canonical_version(release.version)
                if parsed_version is None:
                    continue
                if claim.version_range.contains(StableVersion(*parsed_version)):
                    has_compatible_provider = True
                    break

        if not has_compatible_provider:
            errors.append(
                ValidationError(
                    mod_id,
                    "missing_provider",
                    f"no active provider for '{claim.mod_id}' matching '{claim.version_range.raw}' in reviewed history",
                )
            )


def _append_unique_errors(
    target_errors: list[ValidationError],
    incoming_errors: Iterable[ValidationError],
) -> None:
    seen = {(error.path, error.code, error.message) for error in target_errors}
    for error in incoming_errors:
        error_key = (error.path, error.code, error.message)
        if error_key not in seen:
            seen.add(error_key)
            target_errors.append(error)


def _resolve_origin_authority(
    approved_origins: Mapping[str, object] | None,
    baseline: NormalizedCatalog | None,
    errors: list[ValidationError],
) -> object | None:
    if approved_origins is not None:
        return approved_origins
    if baseline is not None:
        bootstrapped_origins, bootstrap_errors = bootstrap_approved_origins_from_baseline(baseline)
        errors.extend(bootstrap_errors)
        return bootstrapped_origins
    errors.append(
        ValidationError(
            "origin",
            "missing_approved_origins",
            "external approved origins or an external accepted baseline are required",
        )
    )
    return None


def _validate_history_origins_and_baseline(
    catalog_to_validate: NormalizedCatalog,
    candidate_only_catalog: NormalizedCatalog | None,
    resolved_origins: object | None,
    approved_origins: Mapping[str, object] | None,
    baseline: NormalizedCatalog | None,
    errors: list[ValidationError],
    *,
    allowed_withdrawals: Collection[tuple[str, str]] = frozenset(),
) -> None:
    if resolved_origins is not None:
        origin_errors = validate_catalog_origins(catalog_to_validate, resolved_origins)
        if candidate_only_catalog is not None:
            _append_unique_errors(
                origin_errors,
                validate_catalog_origins(candidate_only_catalog, resolved_origins),
            )
        if baseline is not None and approved_origins is not None:
            _append_unique_errors(
                origin_errors,
                validate_catalog_origins(baseline, approved_origins),
            )
        errors.extend(origin_errors)

    if baseline is not None:
        errors.extend(
            compare_against_baseline(catalog_to_validate, baseline, frozenset(allowed_withdrawals))
        )


def connect_submission_to_history(
    record: ValidatedSubmissionRecord,
    reviewed_history: NormalizedCatalog,
    *,
    approved_origins: Mapping[str, object] | None = None,
    baseline: NormalizedCatalog | None = None,
    new_mod_metadata: SubmissionHistoryModMetadata | None = None,
    allowed_withdrawals: Collection[tuple[str, str]] = frozenset(),
) -> SubmissionHistoryResult:
    release_record = record.to_v2_release_record()
    mod_id = record.submission.mod_id
    release_version = release_record.version
    errors: list[ValidationError] = []

    mods_by_id = _index_reviewed_history(reviewed_history, errors)
    resolved_origins = _resolve_origin_authority(approved_origins, baseline, errors)

    existing_mod = mods_by_id.get(mod_id)
    has_collision = False
    if existing_mod is not None:
        for existing_release in existing_mod.releases:
            if existing_release.version != release_version:
                continue
            has_collision = True
            if existing_release.is_withdrawn:
                errors.append(
                    ValidationError(
                        mod_id,
                        "withdrawn_release_collision",
                        f"release '{mod_id}@{release_version}' collides with an existing withdrawn tombstone",
                    )
                )
            else:
                errors.append(
                    ValidationError(
                        mod_id,
                        "duplicate_release",
                        f"release '{mod_id}@{release_version}' already exists in reviewed history",
                    )
                )
            break

    _validate_submission_providers(record, mods_by_id, errors)

    updated_mod: ModHistory | None = None
    if existing_mod is not None and not has_collision:
        combined_releases = tuple(
            sorted(
                (*existing_mod.releases, release_record),
                key=lambda release: release.version_key,
            )
        )
        updated_mod = ModHistory(
            schema_version=V2_SCHEMA_VERSION,
            mod_id=existing_mod.mod_id,
            name=existing_mod.name,
            description=existing_mod.description,
            authors=existing_mod.authors,
            tags=existing_mod.tags,
            releases=combined_releases,
        )
    elif existing_mod is None:
        if new_mod_metadata is None:
            errors.append(
                ValidationError(
                    mod_id,
                    "missing_mod_metadata",
                    f"new mod '{mod_id}' requires explicit mod metadata (name, description, authors)",
                )
            )
        elif not isinstance(new_mod_metadata, SubmissionHistoryModMetadata):
            errors.append(
                ValidationError(
                    mod_id,
                    "invalid_mod_metadata",
                    "new_mod_metadata must be a SubmissionHistoryModMetadata instance",
                )
            )
        else:
            validated_metadata, metadata_errors = _validate_mod_metadata_values(
                new_mod_metadata.name,
                new_mod_metadata.description,
                new_mod_metadata.authors,
                new_mod_metadata.tags,
                mod_id,
            )
            errors.extend(metadata_errors)
            if validated_metadata is not None:
                updated_mod = ModHistory(
                    schema_version=V2_SCHEMA_VERSION,
                    mod_id=mod_id,
                    name=validated_metadata.name,
                    description=validated_metadata.description,
                    authors=validated_metadata.authors,
                    tags=validated_metadata.tags,
                    releases=(release_record,),
                )

    updated_history: NormalizedCatalog | None = None
    candidate_only_catalog: NormalizedCatalog | None = None
    if updated_mod is not None:
        updated_mods_by_id = dict(mods_by_id)
        updated_mods_by_id[mod_id] = updated_mod
        updated_history = NormalizedCatalog(
            format_version=V2_FORMAT_VERSION,
            mods=tuple(updated_mods_by_id[key] for key in sorted(updated_mods_by_id)),
        )
        if _has_unavoidable_active_cycle_for_mod(mod_id, updated_history):
            errors.append(
                ValidationError(
                    mod_id,
                    "dependency_cycle",
                    f"mod '{mod_id}' participates in an unavoidable active dependency cycle",
                )
            )
    else:
        candidate_only_catalog = NormalizedCatalog(
            format_version=V2_FORMAT_VERSION,
            mods=(
                ModHistory(
                    schema_version=V2_SCHEMA_VERSION,
                    mod_id=mod_id,
                    name=mod_id,
                    description=mod_id,
                    authors=(),
                    tags=(),
                    releases=(release_record,),
                ),
            ),
        )

    catalog_for_checks = updated_history if updated_history is not None else reviewed_history
    _validate_history_origins_and_baseline(
        catalog_for_checks,
        candidate_only_catalog,
        resolved_origins,
        approved_origins,
        baseline,
        errors,
        allowed_withdrawals=allowed_withdrawals,
    )

    if errors or updated_history is None:
        return SubmissionHistoryResult(
            record=record,
            release_record=release_record,
            history=None,
            errors=tuple(errors),
        )

    return SubmissionHistoryResult(
        record=record,
        release_record=release_record,
        history=updated_history,
        errors=(),
    )


def check_submission_with_history(
    submission_path: Path,
    author_input_path: Path | None,
    origin: ReviewedOrigin | None,
    sources: dict[str, Path],
    reviewed_history: NormalizedCatalog,
    *,
    approved_origins: Mapping[str, object] | None = None,
    baseline: NormalizedCatalog | None = None,
    new_mod_metadata: SubmissionHistoryModMetadata | None = None,
    allowed_withdrawals: Collection[tuple[str, str]] = frozenset(),
) -> SubmissionHistoryResult:
    check_result = check_submission(
        submission_path,
        author_input_path,
        origin,
        sources,
        approved_origins=approved_origins,
    )
    if not check_result.is_valid or check_result.record is None:
        return SubmissionHistoryResult(
            record=None,
            release_record=None,
            history=None,
            errors=check_result.errors,
        )

    return connect_submission_to_history(
        check_result.record,
        reviewed_history,
        approved_origins=approved_origins,
        baseline=baseline,
        new_mod_metadata=new_mod_metadata,
        allowed_withdrawals=allowed_withdrawals,
    )


def _parse_withdrawal_inputs(
    allowed_withdrawals: Collection[str | tuple[str, str]],
) -> tuple[frozenset[tuple[str, str]], list[ValidationError]]:
    raw_strings: list[str] = []
    parsed_pairs: set[tuple[str, str]] = set()
    errors: list[ValidationError] = []

    for entry in allowed_withdrawals:
        if isinstance(entry, str):
            raw_strings.append(entry)
            continue
        if (
            isinstance(entry, tuple)
            and len(entry) == 2
            and isinstance(entry[0], str)
            and isinstance(entry[1], str)
            and len(entry[0]) <= MAX_ID_LENGTH
            and SLUG_PATTERN.fullmatch(entry[0]) is not None
            and parse_canonical_version(entry[1]) is not None
        ):
            parsed_pairs.add((entry[0], entry[1]))
            continue
        errors.append(
            ValidationError(
                "--allow-withdrawal",
                "invalid_withdrawal_authorization",
                f"authorization {entry!r} must use a valid mod slug and canonical version",
            )
        )

    if raw_strings:
        string_pairs, string_errors = parse_withdrawal_authorizations(raw_strings)
        parsed_pairs.update(string_pairs)
        errors.extend(string_errors)

    return frozenset(parsed_pairs), errors


def load_submission_bundle_for_catalog(
    submission_path: Path,
    author_input_path: Path | None,
    origin: ReviewedOrigin | None,
    sources: dict[str, Path],
    reviewed_history: NormalizedCatalog | Path,
    approved_origins: Mapping[str, object] | Path | None = None,
    baseline: NormalizedCatalog | Path | None = None,
    new_mod_metadata_path: Path | None = None,
    repo_root: Path | None = None,
    *,
    new_mod_metadata: SubmissionHistoryModMetadata | None = None,
    mods_dir: Path | None = None,
    allowed_withdrawals: Collection[str | tuple[str, str]] = (),
) -> SubmissionHistoryResult:
    load_errors: list[ValidationError] = []
    resolved_repo_root = repo_root.resolve() if repo_root is not None else None
    resolved_mods_dir = (
        mods_dir.resolve()
        if mods_dir is not None
        else ((resolved_repo_root / "mods").resolve() if resolved_repo_root is not None else None)
    )

    authorized_withdrawals, withdrawal_errors = _parse_withdrawal_inputs(allowed_withdrawals)
    load_errors.extend(withdrawal_errors)
    if allowed_withdrawals and baseline is None:
        load_errors.append(
            ValidationError(
                "--allow-withdrawal",
                "missing_baseline",
                "'--allow-withdrawal' requires an external '--baseline' catalog",
            )
        )

    candidate_input_paths: tuple[tuple[str, Path | None], ...] = (
        ("submission", submission_path),
        ("author input", author_input_path),
        ("mod metadata", new_mod_metadata_path),
    )

    history_path: Path | None = None
    loaded_history: NormalizedCatalog | None = None
    if isinstance(reviewed_history, Path):
        history_path = reviewed_history
        history_blocked = False
        for input_label, input_path in candidate_input_paths:
            if input_path is not None and _paths_alias(history_path, input_path):
                load_errors.append(
                    ValidationError(
                        str(history_path),
                        "history_aliases_candidate",
                        f"reviewed history must not alias candidate {input_label}",
                    )
                )
                history_blocked = True
        if not history_blocked:
            loaded_history, history_errors = load_baseline_catalog(history_path)
            load_errors.extend(history_errors)
    else:
        loaded_history = reviewed_history

    resolved_metadata: SubmissionHistoryModMetadata | None = None
    if new_mod_metadata is not None and new_mod_metadata_path is not None:
        load_errors.append(
            ValidationError(
                "--mod-metadata",
                "conflicting_mod_metadata",
                "supply either 'new_mod_metadata' or 'new_mod_metadata_path', not both",
            )
        )
    elif new_mod_metadata_path is not None:
        resolved_metadata, metadata_errors = load_mod_metadata_file(new_mod_metadata_path)
        load_errors.extend(metadata_errors)
    else:
        resolved_metadata = new_mod_metadata

    baseline_path: Path | None = None
    loaded_baseline: NormalizedCatalog | None = None
    if isinstance(baseline, Path):
        baseline_path = baseline
        baseline_blocked = False
        if resolved_repo_root is not None:
            boundary_error = check_external_baseline_path(
                baseline_path,
                resolved_repo_root,
                resolved_mods_dir,
            )
            if boundary_error is not None:
                load_errors.append(boundary_error)
                baseline_blocked = True
        for input_label, input_path in candidate_input_paths:
            if input_path is not None and _paths_alias(baseline_path, input_path):
                load_errors.append(
                    ValidationError(
                        str(baseline_path),
                        "baseline_aliases_candidate",
                        f"external baseline must not alias candidate {input_label}",
                    )
                )
                baseline_blocked = True
        if not baseline_blocked:
            loaded_baseline, baseline_errors = load_baseline_catalog(baseline_path)
            load_errors.extend(baseline_errors)
    else:
        loaded_baseline = baseline

    loaded_origins: Mapping[str, object] | None = None
    if isinstance(approved_origins, Path):
        origins_path = approved_origins
        origins_blocked = False
        if resolved_repo_root is not None:
            origins_boundary_error = check_external_origins_path(
                origins_path,
                resolved_repo_root,
                resolved_mods_dir,
            )
            if origins_boundary_error is not None:
                load_errors.append(origins_boundary_error)
                origins_blocked = True
        if history_path is not None and _paths_alias(origins_path, history_path):
            load_errors.append(
                ValidationError(
                    str(origins_path),
                    "approved_origins_aliases_history",
                    "approved origins must not alias reviewed history",
                )
            )
            origins_blocked = True
        if baseline_path is not None and _paths_alias(origins_path, baseline_path):
            load_errors.append(
                ValidationError(
                    str(origins_path),
                    "approved_origins_aliases_baseline",
                    "approved origins must not alias baseline catalog",
                )
            )
            origins_blocked = True
        for input_label, input_path in candidate_input_paths:
            if input_path is not None and _paths_alias(origins_path, input_path):
                load_errors.append(
                    ValidationError(
                        str(origins_path),
                        "approved_origins_aliases_candidate",
                        f"external approved origins must not alias candidate {input_label}",
                    )
                )
                origins_blocked = True
        if not origins_blocked:
            parsed_origins, origins_errors = load_approved_origins_file(origins_path)
            load_errors.extend(origins_errors)
            loaded_origins = parsed_origins
    else:
        loaded_origins = approved_origins

    if load_errors or loaded_history is None:
        return SubmissionHistoryResult(
            record=None,
            release_record=None,
            history=None,
            errors=tuple(load_errors),
        )

    return check_submission_with_history(
        submission_path,
        author_input_path,
        origin,
        sources,
        loaded_history,
        approved_origins=loaded_origins,
        baseline=loaded_baseline,
        new_mod_metadata=resolved_metadata,
        allowed_withdrawals=authorized_withdrawals,
    )


def _write_text_atomically(
    output_path: Path,
    rendered_text: str,
    *,
    temp_prefix: str = ".submission-",
) -> None:
    rendered = rendered_text.encode("utf-8")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    candidate = output_path.parent / f"{temp_prefix}{secrets.token_hex(12)}.tmp"
    descriptor = os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(rendered)
        candidate.replace(output_path)
    except OSError:
        candidate.unlink(missing_ok=True)
        raise


def _write_json_atomically(output_path: Path, payload: dict[str, object]) -> None:
    _write_text_atomically(
        output_path,
        json.dumps(payload, indent=2, ensure_ascii=True) + "\n",
        temp_prefix=".submission-",
    )


def _is_inside_mods_dir(candidate_path: Path, repo_root: Path | None) -> bool:
    default_repo_mods = Path(__file__).resolve().parent.parent / "mods"
    if _is_path_inside(candidate_path, default_repo_mods):
        return True
    if repo_root is not None:
        return _is_path_inside(candidate_path, repo_root.resolve() / "mods")
    if _is_path_inside(candidate_path, Path.cwd() / "mods"):
        return True
    raw_parts = Path(os.path.abspath(candidate_path)).parts
    resolved_parts = candidate_path.resolve().parts
    return "mods" in raw_parts[:-1] or "mods" in resolved_parts[:-1]


def _check_output_target_path(
    output_path: Path,
    output_label: str,
    inside_mods_code: str,
    repo_root: Path | None,
    input_paths: tuple[tuple[str, Path | None], ...],
    sources: Mapping[str, Path],
    errors: list[ValidationError],
) -> None:
    if output_path.exists() and output_path.is_dir():
        errors.append(
            ValidationError(
                str(output_path),
                "output_is_directory",
                f"{output_label} path points to an existing directory",
            )
        )
    if _is_inside_mods_dir(output_path, repo_root):
        errors.append(
            ValidationError(
                str(output_path),
                inside_mods_code,
                f"{output_label} must reside outside the mods/ directory",
            )
        )
    for input_label, input_path in input_paths:
        if input_path is not None and _paths_alias(output_path, input_path):
            errors.append(
                ValidationError(
                    str(output_path),
                    "output_aliases_input",
                    f"{output_label} must not alias {input_label} ({input_path})",
                )
            )
    for source_url, source_dir in sorted(sources.items()):
        if _is_path_inside(output_path, source_dir):
            errors.append(
                ValidationError(
                    str(output_path),
                    "output_aliases_input",
                    f"{output_label} must not reside inside bound source store for '{source_url}'",
                )
            )


def _check_history_cli_paths(
    args: argparse.Namespace,
    sources: Mapping[str, Path],
) -> list[ValidationError]:
    errors: list[ValidationError] = []
    history_only_flags: tuple[tuple[str, object], ...] = (
        ("--baseline", args.baseline),
        ("--mod-metadata", args.mod_metadata),
        ("--history-output", args.history_output),
    )
    if args.v2_history is None:
        for flag_name, flag_value in history_only_flags:
            if flag_value is not None:
                errors.append(
                    ValidationError(
                        flag_name,
                        "missing_v2_history",
                        f"'{flag_name}' requires '--v2-history'",
                    )
                )
        if args.allow_withdrawal:
            errors.append(
                ValidationError(
                    "--allow-withdrawal",
                    "missing_v2_history",
                    "'--allow-withdrawal' requires '--v2-history'",
                )
            )
        if args.repo_root is not None and args.approved_origins is None:
            errors.append(
                ValidationError(
                    "--repo-root",
                    "missing_v2_history",
                    "'--repo-root' requires '--v2-history' or '--approved-origins'",
                )
            )
    elif args.allow_withdrawal and args.baseline is None:
        errors.append(
            ValidationError(
                "--allow-withdrawal",
                "missing_baseline",
                "'--allow-withdrawal' requires an external '--baseline' catalog",
            )
        )

    input_paths: tuple[tuple[str, Path | None], ...] = (
        ("submission", args.submission),
        ("author input", args.author_input),
        ("v2 history", args.v2_history),
        ("baseline", args.baseline),
        ("approved origins", args.approved_origins),
        ("mod metadata", args.mod_metadata),
    )
    if args.output is not None:
        _check_output_target_path(
            args.output,
            "validated submission output",
            "output_inside_mods_dir",
            args.repo_root,
            input_paths,
            sources,
            errors,
        )

    if args.v2_history is None or args.history_output is None:
        return errors

    history_output: Path = args.history_output
    if args.output is not None and _paths_alias(history_output, args.output):
        errors.append(
            ValidationError(
                str(history_output),
                "history_output_aliases_output",
                "'--history-output' must be separate from '--output'",
            )
        )
    _check_output_target_path(
        history_output,
        "history output",
        "history_output_inside_mods_dir",
        args.repo_root,
        input_paths,
        sources,
        errors,
    )
    return errors


def _load_standalone_approved_origins(
    origins_path: Path,
    submission_path: Path,
    author_input_path: Path | None,
    repo_root: Path | None,
) -> tuple[dict[str, object] | None, list[ValidationError]]:
    errors: list[ValidationError] = []
    if repo_root is not None:
        resolved_root = repo_root.resolve()
        boundary_error = check_external_origins_path(
            origins_path,
            resolved_root,
            (resolved_root / "mods").resolve(),
        )
        if boundary_error is not None:
            errors.append(boundary_error)
    for input_label, input_path in (
        ("submission", submission_path),
        ("author input", author_input_path),
    ):
        if input_path is not None and _paths_alias(origins_path, input_path):
            errors.append(
                ValidationError(
                    str(origins_path),
                    "approved_origins_aliases_candidate",
                    f"external approved origins must not alias candidate {input_label}",
                )
            )
    if errors:
        return None, errors
    return load_approved_origins_file(origins_path)


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Verify generated technical submission claims against a reviewed Git source."
    )
    parser.add_argument("--submission", type=Path, required=True)
    parser.add_argument("--author-input", type=Path, default=None)
    parser.add_argument("--repository", type=str, default=None)
    parser.add_argument("--commit", type=str, default=None)
    parser.add_argument("--subdir", type=str, default=None)
    parser.add_argument(
        "--source",
        action="append",
        nargs=2,
        metavar=("URL", "GIT_DIR"),
        default=[],
    )
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--v2-history", type=Path, default=None)
    parser.add_argument("--baseline", type=Path, default=None)
    parser.add_argument("--approved-origins", type=Path, default=None)
    parser.add_argument(
        "--allow-withdrawal",
        action="append",
        default=[],
        metavar="MOD@VERSION",
    )
    parser.add_argument("--mod-metadata", type=Path, default=None)
    parser.add_argument("--history-output", type=Path, default=None)
    parser.add_argument("--repo-root", type=Path, default=None)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    sources = {url: Path(directory) for url, directory in args.source}
    if len(sources) != len(args.source):
        print("origin [duplicate_source]: supply --source only once per repository URL", file=sys.stderr)
        return 1

    invalid_source_urls = [
        ValidationError(
            "origin",
            "invalid_repository",
            f"source repository URL {url!r} must be a canonical HTTPS Git repository URL",
        )
        for url in sorted(sources)
        if validate_canonical_repository(url) is None
    ]
    if invalid_source_urls:
        for error in invalid_source_urls:
            print(error.format_line(), file=sys.stderr)
        return 1

    history_cli_errors = _check_history_cli_paths(args, sources)
    if history_cli_errors:
        for error in history_cli_errors:
            print(error.format_line(), file=sys.stderr)
        return 1

    origin: ReviewedOrigin | None = None
    if args.repository is not None or args.commit is not None or args.subdir is not None:
        origin = ReviewedOrigin(
            repository="" if args.repository is None else args.repository,
            commit="" if args.commit is None else args.commit,
            subdir=args.subdir,
        )

    if args.v2_history is not None:
        history_result = load_submission_bundle_for_catalog(
            args.submission,
            args.author_input,
            origin,
            sources,
            args.v2_history,
            approved_origins=args.approved_origins,
            baseline=args.baseline,
            new_mod_metadata_path=args.mod_metadata,
            repo_root=args.repo_root,
            allowed_withdrawals=tuple(args.allow_withdrawal),
        )
        if (
            not history_result.is_valid
            or history_result.record is None
            or history_result.history is None
        ):
            for error in history_result.errors:
                print(error.format_line(), file=sys.stderr)
            return 1

        if args.output is not None:
            try:
                _write_json_atomically(args.output, history_result.record.to_dict())
            except OSError:
                print("output [write_error]: cannot write validated submission record", file=sys.stderr)
                return 1

        if args.history_output is not None:
            try:
                _write_text_atomically(
                    args.history_output,
                    history_result.history.render_v2_json(),
                    temp_prefix=".history-",
                )
            except OSError:
                print("history_output [write_error]: cannot write updated v2 history", file=sys.stderr)
                return 1
        return 0

    standalone_origins: dict[str, object] | None = None
    if args.approved_origins is not None:
        loaded_origins, origins_errors = _load_standalone_approved_origins(
            args.approved_origins,
            args.submission,
            args.author_input,
            args.repo_root,
        )
        if origins_errors or loaded_origins is None:
            for error in origins_errors:
                print(error.format_line(), file=sys.stderr)
            return 1
        standalone_origins = loaded_origins

    result = check_submission(
        args.submission,
        args.author_input,
        origin,
        sources,
        approved_origins=standalone_origins,
    )
    if not result.is_valid or result.record is None:
        for error in result.errors:
            print(error.format_line(), file=sys.stderr)
        return 1

    if args.output is not None:
        try:
            _write_json_atomically(args.output, result.record.to_dict())
        except OSError:
            print("output [write_error]: cannot write validated submission record", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
