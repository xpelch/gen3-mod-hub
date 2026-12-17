from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import Literal

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.build_index import render_index_json
from scripts.release_origins import (
    MAX_REPOSITORY_LENGTH,
    MIN_REPOSITORY_LENGTH,
    validate_canonical_repository,
)
from scripts.validate_hub import (
    COMMIT_SHA_PATTERN,
    FEATURE_PATTERN,
    MAX_AUTHOR_LENGTH,
    MAX_AUTHORS,
    MAX_DESCRIPTION_LENGTH,
    MAX_FEATURE_LENGTH,
    MAX_ID_LENGTH,
    MAX_NAME_LENGTH,
    MAX_REQUIRED_FEATURES,
    MAX_REQUIRES,
    MAX_SUBDIR_LENGTH,
    REQUIREMENT_OBJECT_ALLOWED_KEYS,
    REQUIREMENT_OBJECT_REQUIRED_KEYS,
    RESERVED_MOD_IDS,
    SHA256_PATTERN,
    SLUG_PATTERN,
    SUBDIR_SEGMENT_PATTERN,
    SUPPORTED_REQUIRED_FEATURES,
    HubManifest,
    ReleaseVersionRange,
    load_strict_json_file,
    parse_canonical_version,
    parse_release_version_range,
    validate_repository,
)


ADVISORY_FORMAT = "gen3-mod-hub-advisory-pack-check"
ADVISORY_FORMAT_VERSION = 1

ENTITY_KIND_MOD: Literal["mod"] = "mod"
ENTITY_KIND_PACK: Literal["pack"] = "pack"

MAX_VERSION_LENGTH = 32
MAX_UINT64 = (1 << 64) - 1
MIN_INT64 = -(1 << 63)
MAX_INT64 = (1 << 63) - 1
MAX_MODS = 1024
MAX_PACKS = 1024
MAX_PACK_MEMBERS = 32
MAX_PRESETS = 32
PROFILE_LOCK_MAX_SETTING_KEY_BYTES = 64
PROFILE_LOCK_MAX_SETTING_VALUE_BYTES = 256
PROFILE_LOCK_MAX_CUSTOM_SETTINGS = 128
# Official profile creation adds one `profile.kind=official` provenance entry.
OFFICIAL_PROFILE_RESERVED_PROVENANCE_SETTINGS = 1
MAX_EFFECTIVE_PROFILE_CUSTOM_SETTINGS = (
    PROFILE_LOCK_MAX_CUSTOM_SETTINGS - OFFICIAL_PROFILE_RESERVED_PROVENANCE_SETTINGS
)
RESERVED_PROFILE_SETTING_PREFIX = "profile."
MAX_PRESET_KEY_LENGTH = PROFILE_LOCK_MAX_SETTING_KEY_BYTES
MAX_PRESET_VALUE_LENGTH = 120

STRICT_STABLE_VERSION_PATTERN = re.compile(
    r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$"
)
PRESET_KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_.-]*$")
PROFILE_LOCK_SETTING_KEY_PATTERN = re.compile(r"\A[A-Za-z0-9._:-]+\Z")

SELF_CLAIM_KEYS = frozenset(
    {
        "accepted_baseline",
        "approved",
        "authority",
        "baseline",
        "canonical",
        "certified",
        "maintainer_approved",
        "official",
        "override_origin",
        "owner",
        "prior_release",
        "replaces",
        "reviewed",
        "signed",
        "supersedes",
        "trust_level",
        "trusted",
        "verified",
    }
)

NESTED_CHOICE_KEYS = frozenset(
    {
        "alternatives",
        "any_of",
        "branches",
        "choices",
        "conditional",
        "groups",
        "mutually_exclusive",
        "nested_packs",
        "one_of",
        "optional",
        "optional_members",
        "options",
        "packs",
        "profiles",
        "select",
        "selectable",
        "subpacks",
        "variants",
    }
)

ORIGIN_REQUIRED_KEYS = frozenset({"repository", "commit"})
ORIGIN_OPTIONAL_KEYS = frozenset({"subdir"})
ORIGIN_ALLOWED_KEYS = ORIGIN_REQUIRED_KEYS | ORIGIN_OPTIONAL_KEYS

MOD_REQUIRED_KEYS = frozenset({"id", "version", "name", "reviewed_origin", "sha256"})
MOD_OPTIONAL_KEYS = frozenset({"kind", "requires", "required_features"})
MOD_ALLOWED_KEYS = MOD_REQUIRED_KEYS | MOD_OPTIONAL_KEYS

MEMBER_REQUIRED_KEYS = frozenset({"id", "version", "reviewed_origin", "sha256"})
MEMBER_OPTIONAL_KEYS = frozenset({"kind"})
MEMBER_ALLOWED_KEYS = MEMBER_REQUIRED_KEYS | MEMBER_OPTIONAL_KEYS

PACK_REQUIRED_KEYS = frozenset(
    {"kind", "id", "version", "name", "reviewed_origin", "members", "presets"}
)
PACK_OPTIONAL_KEYS = frozenset({"description", "authors"})
PACK_ALLOWED_KEYS = PACK_REQUIRED_KEYS | PACK_OPTIONAL_KEYS

BASELINE_REQUIRED_KEYS = frozenset({"packs"})
BASELINE_OPTIONAL_KEYS = frozenset({"approved_origins"})
BASELINE_ALLOWED_KEYS = BASELINE_REQUIRED_KEYS | BASELINE_OPTIONAL_KEYS

PresetValue = bool | int | str


@dataclass(frozen=True, slots=True)
class StrictVersion:
    raw: str
    major: int
    minor: int
    patch: int

    @property
    def as_tuple(self) -> tuple[int, int, int]:
        return (self.major, self.minor, self.patch)


@dataclass(frozen=True, slots=True)
class PackValidationError:
    path: str
    code: str
    message: str
    field: str | None = None

    def format_line(self) -> str:
        field_suffix = f" ({self.field})" if self.field is not None else ""
        return f"{self.path}{field_suffix} [{self.code}]: {self.message}"


@dataclass(frozen=True, slots=True)
class ReviewedOrigin:
    repository: str
    commit: str
    subdir: str | None = None

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "repository": self.repository,
            "commit": self.commit,
        }
        if self.subdir is not None:
            payload["subdir"] = self.subdir
        return payload


@dataclass(frozen=True, slots=True)
class ReviewedModRelease:
    mod_id: str
    version: str
    name: str
    reviewed_origin: ReviewedOrigin
    sha256: str
    requires: tuple[str, ...] = ()
    kind: Literal["mod"] = ENTITY_KIND_MOD
    ranged_requires: tuple[tuple[str, str], ...] = ()
    required_features: tuple[str, ...] = ()

    @property
    def required_mod_ids(self) -> tuple[str, ...]:
        ordered: list[str] = list(self.requires)
        seen = set(ordered)
        for dependency_id, _raw_range in self.ranged_requires:
            if dependency_id not in seen:
                seen.add(dependency_id)
                ordered.append(dependency_id)
        return tuple(ordered)

    @property
    def has_v2_only_requirements(self) -> bool:
        return len(self.ranged_requires) > 0 or len(self.required_features) > 0

    @property
    def is_flat_advisory_representable(self) -> bool:
        return not self.has_v2_only_requirements

    @classmethod
    def from_hub_manifest(cls, manifest: HubManifest) -> ReviewedModRelease:
        if parse_strict_stable_version(manifest.version) is None:
            raise ValueError(
                f"manifest '{manifest.mod_id}' version {manifest.version!r} is not a strict stable MAJOR.MINOR.PATCH"
            )
        return cls(
            mod_id=manifest.mod_id,
            version=manifest.version,
            name=manifest.name,
            reviewed_origin=ReviewedOrigin(
                repository=manifest.repository,
                commit=manifest.commit,
                subdir=manifest.source_directory,
            ),
            sha256=manifest.sha256,
            requires=manifest.requires,
        )

    def to_advisory_dict(self) -> dict[str, object]:
        if not self.is_flat_advisory_representable:
            raise ValueError(
                f"reviewed mod '{self.mod_id}@{self.version}' declares v2-only requirements "
                "(ranged requires or required_features) that cannot be flattened into flat pack advisory mods[]"
            )
        return {
            "kind": self.kind,
            "id": self.mod_id,
            "version": self.version,
            "name": self.name,
            "reviewed_origin": self.reviewed_origin.to_dict(),
            "requires": list(self.requires),
            "sha256": self.sha256,
        }


@dataclass(frozen=True, slots=True)
class PackMemberPin:
    member_id: str
    version: str
    reviewed_origin: ReviewedOrigin
    sha256: str

    def to_advisory_dict(self) -> dict[str, object]:
        return {
            "kind": ENTITY_KIND_MOD,
            "id": self.member_id,
            "version": self.version,
            "reviewed_origin": self.reviewed_origin.to_dict(),
            "sha256": self.sha256,
        }


@dataclass(frozen=True, slots=True)
class FlatPackDefault:
    pack_id: str
    version: str
    name: str
    reviewed_origin: ReviewedOrigin
    members: tuple[PackMemberPin, ...]
    presets: tuple[tuple[str, PresetValue], ...]
    description: str | None = None
    authors: tuple[str, ...] = ()
    kind: Literal["pack"] = ENTITY_KIND_PACK

    def presets_dict(self) -> dict[str, PresetValue]:
        return dict(self.presets)

    def to_advisory_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "kind": self.kind,
            "id": self.pack_id,
            "version": self.version,
            "name": self.name,
            "reviewed_origin": self.reviewed_origin.to_dict(),
            "members": [member.to_advisory_dict() for member in self.members],
            "presets": {key: value for key, value in self.presets},
        }
        if self.description is not None:
            payload["description"] = self.description
        if self.authors:
            payload["authors"] = list(self.authors)
        return payload


@dataclass(frozen=True, slots=True)
class AcceptedPackBaseline:
    packs: tuple[FlatPackDefault, ...]
    approved_origins: tuple[tuple[str, str], ...] = ()

    def origin_map(self) -> dict[str, str]:
        origins = dict(self.approved_origins)
        for pack in self.packs:
            origins.setdefault(pack.pack_id, pack.reviewed_origin.repository)
        return origins


@dataclass(frozen=True, slots=True)
class AdvisoryCatalogSnapshot:
    mods: tuple[ReviewedModRelease, ...]
    packs: tuple[FlatPackDefault, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "format": ADVISORY_FORMAT,
            "format_version": ADVISORY_FORMAT_VERSION,
            "provisional": True,
            "mods": [mod.to_advisory_dict() for mod in self.mods],
            "packs": [pack.to_advisory_dict() for pack in self.packs],
        }

    def render_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, ensure_ascii=True) + "\n"


@dataclass(frozen=True, slots=True)
class PackCheckResult:
    errors: tuple[PackValidationError, ...]
    advisory_catalog: AdvisoryCatalogSnapshot | None

    @property
    def is_valid(self) -> bool:
        return len(self.errors) == 0


@dataclass(frozen=True, slots=True)
class LegacyV1ComparisonResult:
    matches: bool
    actual_size: int
    expected_size: int
    actual_sha256: str
    expected_sha256: str
    errors: tuple[PackValidationError, ...]


def parse_strict_stable_version(value: object) -> StrictVersion | None:
    if not isinstance(value, str):
        return None
    if not value.isascii() or len(value) == 0 or len(value) > MAX_VERSION_LENGTH:
        return None

    match = STRICT_STABLE_VERSION_PATTERN.fullmatch(value)
    if match is None:
        return None

    major = int(match.group(1))
    minor = int(match.group(2))
    patch = int(match.group(3))
    if major > MAX_UINT64 or minor > MAX_UINT64 or patch > MAX_UINT64:
        return None

    return StrictVersion(raw=value, major=major, minor=minor, patch=patch)


def _version_sort_key(version_text: str) -> tuple[int, int, int]:
    parsed = parse_strict_stable_version(version_text)
    if parsed is None:
        return (0, 0, 0)
    return parsed.as_tuple


def _is_strict_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _contains_ascii_control(value: str) -> bool:
    return any(ord(character) < 0x20 or ord(character) == 0x7F for character in value)


def _validate_slug(
    value: object,
    field_name: str,
    path: str,
    errors: list[PackValidationError],
) -> str | None:
    if not isinstance(value, str) or len(value) == 0 or len(value) > MAX_ID_LENGTH:
        errors.append(
            PackValidationError(
                path,
                "invalid_id",
                f"'{field_name}' must be a non-empty slug of at most {MAX_ID_LENGTH} characters",
                field=field_name,
            )
        )
        return None
    if SLUG_PATTERN.fullmatch(value) is None:
        errors.append(
            PackValidationError(
                path,
                "invalid_id",
                f"'{field_name}' value {value!r} must match lowercase slug pattern",
                field=field_name,
            )
        )
        return None
    if value in RESERVED_MOD_IDS:
        errors.append(
            PackValidationError(
                path,
                "reserved_id",
                f"'{field_name}' value {value!r} is reserved",
                field=field_name,
            )
        )
        return None
    return value


def _validate_non_empty_text(
    value: object,
    field_name: str,
    max_length: int,
    path: str,
    errors: list[PackValidationError],
) -> str | None:
    if not isinstance(value, str):
        errors.append(
            PackValidationError(
                path,
                "invalid_type",
                f"'{field_name}' must be a string",
                field=field_name,
            )
        )
        return None
    if len(value.strip()) == 0:
        errors.append(
            PackValidationError(
                path,
                "empty_value",
                f"'{field_name}' must not be empty",
                field=field_name,
            )
        )
        return None
    if len(value.encode("utf-8")) > max_length:
        errors.append(
            PackValidationError(
                path,
                "value_too_long",
                f"'{field_name}' exceeds maximum length of {max_length}",
                field=field_name,
            )
        )
        return None
    if _contains_ascii_control(value):
        errors.append(
            PackValidationError(
                path,
                "invalid_text",
                f"'{field_name}' must not contain ASCII control characters",
                field=field_name,
            )
        )
        return None
    return value


def _validate_repository_url(
    value: object,
    path: str,
    errors: list[PackValidationError],
    field_name: str = "repository",
) -> str | None:
    if not isinstance(value, str) or len(value) == 0:
        errors.append(
            PackValidationError(
                path,
                "invalid_repository",
                f"'{field_name}' must be a non-empty HTTPS URL",
                field=field_name,
            )
        )
        return None
    if any(character.isspace() for character in value):
        errors.append(
            PackValidationError(
                path,
                "invalid_repository",
                f"'{field_name}' must not contain whitespace",
                field=field_name,
            )
        )
        return None
    if not (MIN_REPOSITORY_LENGTH <= len(value.encode("utf-8")) <= MAX_REPOSITORY_LENGTH):
        errors.append(
            PackValidationError(
                path,
                "invalid_repository",
                f"'{field_name}' length must be between {MIN_REPOSITORY_LENGTH} and {MAX_REPOSITORY_LENGTH} bytes",
                field=field_name,
            )
        )
        return None
    # urlparse in release_origins raises ValueError on malformed bracketed hosts such as "https://[bad/org/pack.git".
    try:
        canonical_repository = validate_canonical_repository(value)
    except ValueError:
        canonical_repository = None
    if canonical_repository is None:
        errors.append(
            PackValidationError(
                path,
                "invalid_repository",
                f"'{field_name}' must be a canonical HTTPS Git URL without credentials, query, fragment, default port, or trailing slash",
                field=field_name,
            )
        )
        return None
    return canonical_repository


def _validate_subdir(
    value: object,
    path: str,
    errors: list[PackValidationError],
) -> str | None:
    if not isinstance(value, str) or len(value) == 0:
        errors.append(
            PackValidationError(
                path,
                "invalid_subdir",
                "'subdir' must be a non-empty relative POSIX path",
                field="subdir",
            )
        )
        return None
    if len(value) > MAX_SUBDIR_LENGTH:
        errors.append(
            PackValidationError(
                path,
                "invalid_subdir",
                f"'subdir' exceeds maximum length of {MAX_SUBDIR_LENGTH}",
                field="subdir",
            )
        )
        return None
    if value == ".":
        return None
    if "\\" in value or ":" in value or value.startswith("/") or value.endswith("/"):
        errors.append(
            PackValidationError(
                path,
                "invalid_subdir",
                "'subdir' must be a relative POSIX path without drive letters or edge slashes",
                field="subdir",
            )
        )
        return None
    for segment in value.split("/"):
        if segment in ("", ".", "..") or SUBDIR_SEGMENT_PATTERN.fullmatch(segment) is None:
            errors.append(
                PackValidationError(
                    path,
                    "invalid_subdir",
                    f"'subdir' contains disallowed path segment {segment!r}",
                    field="subdir",
                )
            )
            return None
    return value


def _validate_keys(
    raw_mapping: Mapping[str, object],
    required_keys: frozenset[str],
    allowed_keys: frozenset[str],
    path: str,
    errors: list[PackValidationError],
    *,
    reject_self_claims: bool = True,
    reject_nested_choices: bool = True,
) -> bool:
    start_count = len(errors)
    for key in sorted(raw_mapping):
        if reject_self_claims and key in SELF_CLAIM_KEYS:
            errors.append(
                PackValidationError(
                    path,
                    "self_claimed_authority",
                    f"self-claimed authority or embedded baseline key '{key}' is forbidden; authority comes only from external reviewed state",
                    field=key,
                )
            )
            continue
        if reject_nested_choices and key in NESTED_CHOICE_KEYS:
            errors.append(
                PackValidationError(
                    path,
                    "nested_choice_forbidden",
                    f"nested choice or variant key '{key}' is forbidden in a flat pack default",
                    field=key,
                )
            )
            continue
        if key not in allowed_keys:
            errors.append(
                PackValidationError(
                    path,
                    "unknown_key",
                    f"unexpected key '{key}'",
                    field=key,
                )
            )

    for key in sorted(required_keys):
        if key not in raw_mapping:
            errors.append(
                PackValidationError(
                    path,
                    "missing_key",
                    f"missing required key '{key}'",
                    field=key,
                )
            )
    return len(errors) == start_count


def _parse_origin(
    raw_origin: object,
    path: str,
    errors: list[PackValidationError],
) -> ReviewedOrigin | None:
    if not isinstance(raw_origin, Mapping):
        errors.append(
            PackValidationError(
                path,
                "invalid_origin",
                "'reviewed_origin' must be an object with 'repository' and 'commit'",
                field="reviewed_origin",
            )
        )
        return None

    origin_map: dict[str, object] = {}
    for key, value in raw_origin.items():
        if not isinstance(key, str):
            errors.append(
                PackValidationError(
                    path,
                    "invalid_origin",
                    "'reviewed_origin' keys must be strings",
                    field="reviewed_origin",
                )
            )
            return None
        origin_map[key] = value

    keys_ok = _validate_keys(
        origin_map,
        ORIGIN_REQUIRED_KEYS,
        ORIGIN_ALLOWED_KEYS,
        f"{path}.reviewed_origin",
        errors,
    )
    if not keys_ok:
        return None

    repository = _validate_repository_url(
        origin_map["repository"],
        f"{path}.reviewed_origin",
        errors,
    )
    commit_value = origin_map["commit"]
    commit: str | None = None
    if not isinstance(commit_value, str) or COMMIT_SHA_PATTERN.fullmatch(commit_value) is None:
        errors.append(
            PackValidationError(
                f"{path}.reviewed_origin",
                "invalid_commit",
                "'commit' must be a pinned 40-character lowercase hex Git SHA",
                field="commit",
            )
        )
    else:
        commit = commit_value

    subdir: str | None = None
    if "subdir" in origin_map:
        before_subdir = len(errors)
        subdir = _validate_subdir(origin_map["subdir"], f"{path}.reviewed_origin", errors)
        if len(errors) != before_subdir:
            return None

    if repository is None or commit is None:
        return None

    return ReviewedOrigin(repository=repository, commit=commit, subdir=subdir)


def _validate_sha256(
    value: object,
    path: str,
    errors: list[PackValidationError],
) -> str | None:
    if not isinstance(value, str) or SHA256_PATTERN.fullmatch(value) is None:
        errors.append(
            PackValidationError(
                path,
                "invalid_sha256",
                "'sha256' must be a 64-character lowercase hex digest",
                field="sha256",
            )
        )
        return None
    return value


def _validate_version_field(
    value: object,
    path: str,
    errors: list[PackValidationError],
    field_name: str = "version",
) -> str | None:
    parsed = parse_strict_stable_version(value)
    if parsed is None:
        errors.append(
            PackValidationError(
                path,
                "invalid_version",
                f"'{field_name}' must be canonical MAJOR.MINOR.PATCH (uint64 decimal, no leading zeros, <= {MAX_VERSION_LENGTH} ASCII bytes, no prerelease or build metadata)",
                field=field_name,
            )
        )
        return None
    return parsed.raw


def _validate_preset_entry(
    raw_key: object,
    raw_value: object,
    settings_path: str,
    errors: list[PackValidationError],
) -> tuple[str, PresetValue] | None:
    if not isinstance(raw_key, str):
        errors.append(
            PackValidationError(
                settings_path,
                "invalid_preset_key",
                "preset keys must be strings",
                field="presets",
            )
        )
        return None
    if raw_key in SELF_CLAIM_KEYS:
        errors.append(
            PackValidationError(
                settings_path,
                "self_claimed_authority",
                f"preset key '{raw_key}' cannot self-claim authority",
                field=raw_key,
            )
        )
        return None
    if raw_key in NESTED_CHOICE_KEYS:
        errors.append(
            PackValidationError(
                settings_path,
                "nested_choice_forbidden",
                f"preset key '{raw_key}' cannot encode nested choices",
                field=raw_key,
            )
        )
        return None
    if raw_key.startswith(RESERVED_PROFILE_SETTING_PREFIX):
        errors.append(
            PackValidationError(
                settings_path,
                "reserved_preset_key",
                f"preset key '{raw_key}' collides with reserved '{RESERVED_PROFILE_SETTING_PREFIX}*' profile provenance keys",
                field=raw_key,
            )
        )
        return None
    if (
        len(raw_key.encode("utf-8")) > MAX_PRESET_KEY_LENGTH
        or PRESET_KEY_PATTERN.fullmatch(raw_key) is None
    ):
        errors.append(
            PackValidationError(
                settings_path,
                "invalid_preset_key",
                f"preset key {raw_key!r} is not a valid flat setting identifier",
                field=raw_key,
            )
        )
        return None

    if isinstance(raw_value, (Mapping, list, tuple, set)):
        errors.append(
            PackValidationError(
                settings_path,
                "nested_choice_forbidden",
                f"preset '{raw_key}' must be a flat scalar value, not a nested container",
                field=raw_key,
            )
        )
        return None

    if isinstance(raw_value, bool):
        return (raw_key, raw_value)

    if _is_strict_int(raw_value):
        assert isinstance(raw_value, int)
        if not (MIN_INT64 <= raw_value <= MAX_INT64):
            errors.append(
                PackValidationError(
                    settings_path,
                    "invalid_preset_value",
                    f"preset '{raw_key}' integer value must fit in signed 64-bit range",
                    field=raw_key,
                )
            )
            return None
        return (raw_key, raw_value)

    if isinstance(raw_value, str):
        if (
            len(raw_value.strip()) == 0
            or len(raw_value.encode("utf-8")) > MAX_PRESET_VALUE_LENGTH
            or _contains_ascii_control(raw_value)
        ):
            errors.append(
                PackValidationError(
                    settings_path,
                    "invalid_preset_value",
                    f"preset '{raw_key}' string value must be non-empty, <= {MAX_PRESET_VALUE_LENGTH} bytes, and free of ASCII control characters",
                    field=raw_key,
                )
            )
            return None
        return (raw_key, raw_value)

    errors.append(
        PackValidationError(
            settings_path,
            "invalid_preset_value",
            f"preset '{raw_key}' must be a boolean, integer, or string",
            field=raw_key,
        )
    )
    return None


def _validate_flat_pack_presets(
    presets: Sequence[tuple[str, PresetValue]],
    path: str,
    errors: list[PackValidationError],
) -> None:
    if len(presets) > MAX_PRESETS:
        errors.append(
            PackValidationError(
                path,
                "too_many_presets",
                f"'presets' may contain at most {MAX_PRESETS} entries",
                field="presets",
            )
        )
        return

    settings_path = f"{path}.presets"
    seen_keys: set[str] = set()
    for raw_key, raw_value in presets:
        validated = _validate_preset_entry(raw_key, raw_value, settings_path, errors)
        if validated is None:
            continue
        preset_key, _ = validated
        if preset_key in seen_keys:
            errors.append(
                PackValidationError(
                    settings_path,
                    "duplicate_preset_key",
                    f"duplicate preset key '{preset_key}'",
                    field=preset_key,
                )
            )
            continue
        seen_keys.add(preset_key)


def _parse_presets(
    raw_presets: object,
    path: str,
    errors: list[PackValidationError],
) -> tuple[tuple[str, PresetValue], ...] | None:
    if not isinstance(raw_presets, Mapping):
        code = "nested_choice_forbidden" if isinstance(raw_presets, list) else "invalid_presets"
        errors.append(
            PackValidationError(
                path,
                code,
                "'presets' must be a flat object mapping keys to scalar values",
                field="presets",
            )
        )
        return None

    if len(raw_presets) > MAX_PRESETS:
        errors.append(
            PackValidationError(
                path,
                "too_many_presets",
                f"'presets' may contain at most {MAX_PRESETS} entries",
                field="presets",
            )
        )
        return None

    start_count = len(errors)
    parsed_items: list[tuple[str, PresetValue]] = []
    settings_path = f"{path}.presets"

    for raw_key, raw_value in sorted(raw_presets.items(), key=lambda pair: str(pair[0])):
        validated = _validate_preset_entry(raw_key, raw_value, settings_path, errors)
        if validated is not None:
            parsed_items.append(validated)

    if len(errors) != start_count:
        return None
    return tuple(parsed_items)


def _parse_authors(
    raw_authors: object,
    path: str,
    errors: list[PackValidationError],
) -> tuple[str, ...] | None:
    if not isinstance(raw_authors, list) or len(raw_authors) == 0:
        errors.append(
            PackValidationError(
                path,
                "invalid_authors",
                "'authors' must be a non-empty array of strings",
                field="authors",
            )
        )
        return None
    if len(raw_authors) > MAX_AUTHORS:
        errors.append(
            PackValidationError(
                path,
                "too_many_items",
                f"'authors' may contain at most {MAX_AUTHORS} entries",
                field="authors",
            )
        )
        return None

    seen: set[str] = set()
    authors: list[str] = []
    start_count = len(errors)
    for item in raw_authors:
        if (
            not isinstance(item, str)
            or len(item.strip()) == 0
            or len(item.encode("utf-8")) > MAX_AUTHOR_LENGTH
            or _contains_ascii_control(item)
        ):
            errors.append(
                PackValidationError(
                    path,
                    "invalid_authors",
                    f"'authors' entry {item!r} must be a non-empty string (<= {MAX_AUTHOR_LENGTH} bytes) without ASCII control characters",
                    field="authors",
                )
            )
            continue
        if item in seen:
            errors.append(
                PackValidationError(
                    path,
                    "duplicate_entry",
                    f"'authors' contains duplicate entry {item!r}",
                    field="authors",
                )
            )
            continue
        seen.add(item)
        authors.append(item)

    if len(errors) != start_count:
        return None
    return tuple(authors)


def _parse_member_pin(
    raw_member: object,
    path: str,
    errors: list[PackValidationError],
) -> PackMemberPin | None:
    if isinstance(raw_member, list):
        errors.append(
            PackValidationError(
                path,
                "nested_choice_forbidden",
                "pack member entry cannot be a nested list or choice group",
                field="members",
            )
        )
        return None
    if not isinstance(raw_member, Mapping):
        errors.append(
            PackValidationError(
                path,
                "invalid_type",
                "pack member entry must be an object",
                field="members",
            )
        )
        return None

    member_map: dict[str, object] = {}
    for key, value in raw_member.items():
        if not isinstance(key, str):
            errors.append(
                PackValidationError(
                    path,
                    "invalid_type",
                    "pack member keys must be strings",
                    field="members",
                )
            )
            return None
        member_map[key] = value

    start_count = len(errors)
    _validate_keys(member_map, MEMBER_REQUIRED_KEYS, MEMBER_ALLOWED_KEYS, path, errors)

    if "kind" in member_map:
        member_kind = member_map["kind"]
        if member_kind == ENTITY_KIND_PACK:
            errors.append(
                PackValidationError(
                    path,
                    "nested_pack_forbidden",
                    "pack members must be reviewed mods; nested packs are forbidden",
                    field="kind",
                )
            )
        elif member_kind != ENTITY_KIND_MOD:
            errors.append(
                PackValidationError(
                    path,
                    "invalid_kind",
                    f"member 'kind' must be {ENTITY_KIND_MOD!r}",
                    field="kind",
                )
            )

    member_id = _validate_slug(member_map.get("id"), "id", path, errors) if "id" in member_map else None
    version = (
        _validate_version_field(member_map.get("version"), path, errors)
        if "version" in member_map
        else None
    )
    origin = (
        _parse_origin(member_map.get("reviewed_origin"), path, errors)
        if "reviewed_origin" in member_map
        else None
    )
    sha256 = (
        _validate_sha256(member_map.get("sha256"), path, errors)
        if "sha256" in member_map
        else None
    )

    if len(errors) != start_count or member_id is None or version is None or origin is None or sha256 is None:
        return None

    return PackMemberPin(
        member_id=member_id,
        version=version,
        reviewed_origin=origin,
        sha256=sha256,
    )


def _parse_flat_pack(
    raw_pack: object,
    path: str,
    errors: list[PackValidationError],
) -> FlatPackDefault | None:
    if not isinstance(raw_pack, Mapping):
        errors.append(
            PackValidationError(
                path,
                "invalid_type",
                "pack entry must be a JSON object",
            )
        )
        return None

    pack_map: dict[str, object] = {}
    for key, value in raw_pack.items():
        if not isinstance(key, str):
            errors.append(
                PackValidationError(
                    path,
                    "invalid_type",
                    "pack keys must be strings",
                )
            )
            return None
        pack_map[key] = value

    _validate_keys(pack_map, PACK_REQUIRED_KEYS, PACK_ALLOWED_KEYS, path, errors)

    if "kind" in pack_map and pack_map["kind"] != ENTITY_KIND_PACK:
        errors.append(
            PackValidationError(
                path,
                "invalid_kind",
                f"pack 'kind' must be {ENTITY_KIND_PACK!r}",
                field="kind",
            )
        )

    pack_id = _validate_slug(pack_map.get("id"), "id", path, errors) if "id" in pack_map else None
    version = (
        _validate_version_field(pack_map.get("version"), path, errors)
        if "version" in pack_map
        else None
    )
    name = (
        _validate_non_empty_text(pack_map.get("name"), "name", MAX_NAME_LENGTH, path, errors)
        if "name" in pack_map
        else None
    )
    origin = (
        _parse_origin(pack_map.get("reviewed_origin"), path, errors)
        if "reviewed_origin" in pack_map
        else None
    )
    presets = (
        _parse_presets(pack_map.get("presets"), path, errors)
        if "presets" in pack_map
        else None
    )

    description: str | None = None
    if "description" in pack_map:
        description = _validate_non_empty_text(
            pack_map["description"],
            "description",
            MAX_DESCRIPTION_LENGTH,
            path,
            errors,
        )

    authors: tuple[str, ...] = ()
    if "authors" in pack_map:
        parsed_authors = _parse_authors(pack_map["authors"], path, errors)
        if parsed_authors is not None:
            authors = parsed_authors

    members: list[PackMemberPin] = []
    seen_member_ids: set[str] = set()
    raw_members = pack_map.get("members")
    if "members" in pack_map:
        if not isinstance(raw_members, list) or len(raw_members) == 0:
            errors.append(
                PackValidationError(
                    path,
                    "invalid_members",
                    "'members' must be a non-empty ordered array of flat mod pins",
                    field="members",
                )
            )
        elif len(raw_members) > MAX_PACK_MEMBERS:
            errors.append(
                PackValidationError(
                    path,
                    "too_many_members",
                    f"'members' may contain at most {MAX_PACK_MEMBERS} pins",
                    field="members",
                )
            )
        else:
            for index, raw_member in enumerate(raw_members):
                member = _parse_member_pin(raw_member, f"{path}.members[{index}]", errors)
                if member is None:
                    continue
                if pack_id is not None and member.member_id == pack_id:
                    errors.append(
                        PackValidationError(
                            f"{path}.members[{index}]",
                            "nested_pack_forbidden",
                            f"pack '{pack_id}' cannot reference itself as a member",
                            field="id",
                        )
                    )
                    continue
                if member.member_id in seen_member_ids:
                    errors.append(
                        PackValidationError(
                            f"{path}.members[{index}]",
                            "duplicate_member",
                            f"duplicate member '{member.member_id}' in pack",
                            field="id",
                        )
                    )
                    continue
                seen_member_ids.add(member.member_id)
                members.append(member)

    if (
        pack_id is None
        or version is None
        or name is None
        or origin is None
        or presets is None
    ):
        return None

    return FlatPackDefault(
        pack_id=pack_id,
        version=version,
        name=name,
        reviewed_origin=origin,
        members=tuple(members),
        presets=presets,
        description=description,
        authors=authors,
    )


def _parse_mod_requires(
    raw_requires: object,
    mod_id: str | None,
    path: str,
    errors: list[PackValidationError],
) -> tuple[tuple[str, ...], tuple[tuple[str, str], ...]] | None:
    if not isinstance(raw_requires, list):
        errors.append(
            PackValidationError(
                path,
                "invalid_type",
                "'requires' must be an array of mod slugs or {id, range} objects",
                field="requires",
            )
        )
        return None
    if len(raw_requires) > MAX_REQUIRES:
        errors.append(
            PackValidationError(
                path,
                "too_many_items",
                f"'requires' may contain at most {MAX_REQUIRES} entries",
                field="requires",
            )
        )
        return None

    start_count = len(errors)
    seen_requires: set[str] = set()
    bare_requires: list[str] = []
    ranged_requires: list[tuple[str, str]] = []

    for index, raw_dependency in enumerate(raw_requires):
        if isinstance(raw_dependency, str):
            dependency_id = _validate_slug(raw_dependency, "requires", path, errors)
            if dependency_id is None:
                continue
            if mod_id is not None and dependency_id == mod_id:
                errors.append(
                    PackValidationError(
                        path,
                        "self_dependency",
                        f"mod '{mod_id}' cannot require itself",
                        field="requires",
                    )
                )
                continue
            if dependency_id in seen_requires:
                errors.append(
                    PackValidationError(
                        path,
                        "duplicate_entry",
                        f"'requires' contains duplicate entry {dependency_id!r}",
                        field="requires",
                    )
                )
                continue
            seen_requires.add(dependency_id)
            bare_requires.append(dependency_id)
            continue

        if isinstance(raw_dependency, Mapping):
            item_path = f"{path}.requires[{index}]"
            item_map: dict[str, object] = {}
            valid_keys = True
            for key, value in raw_dependency.items():
                if not isinstance(key, str):
                    errors.append(
                        PackValidationError(
                            item_path,
                            "invalid_type",
                            "requirement object keys must be strings",
                            field="requires",
                        )
                    )
                    valid_keys = False
                    break
                item_map[key] = value
            if not valid_keys:
                continue

            item_start_errors = len(errors)
            _validate_keys(
                item_map,
                REQUIREMENT_OBJECT_REQUIRED_KEYS,
                REQUIREMENT_OBJECT_ALLOWED_KEYS,
                item_path,
                errors,
            )
            dependency_id = (
                _validate_slug(item_map.get("id"), "id", item_path, errors)
                if "id" in item_map
                else None
            )
            raw_range = item_map.get("range")
            parsed_range: ReleaseVersionRange | str | None = None
            if "range" in item_map:
                parsed_range = parse_release_version_range(raw_range)
                if isinstance(parsed_range, str):
                    errors.append(
                        PackValidationError(
                            item_path,
                            "invalid_range",
                            parsed_range,
                            field="range",
                        )
                    )
            if dependency_id is not None and mod_id is not None and dependency_id == mod_id:
                errors.append(
                    PackValidationError(
                        item_path,
                        "self_dependency",
                        f"mod '{mod_id}' cannot require itself",
                        field="id",
                    )
                )
            if dependency_id is not None:
                if dependency_id in seen_requires:
                    errors.append(
                        PackValidationError(
                            item_path,
                            "duplicate_entry",
                            f"'requires' contains duplicate entry {dependency_id!r}",
                            field="id",
                        )
                    )
                else:
                    seen_requires.add(dependency_id)

            if (
                len(errors) != item_start_errors
                or dependency_id is None
                or not isinstance(raw_range, str)
                or not isinstance(parsed_range, ReleaseVersionRange)
            ):
                continue
            ranged_requires.append((dependency_id, raw_range))
            continue

        errors.append(
            PackValidationError(
                path,
                "invalid_requires",
                f"'requires[{index}]' must be a lowercase mod slug or an {{id, range}} object",
                field="requires",
            )
        )

    if len(errors) != start_count:
        return None
    return tuple(bare_requires), tuple(ranged_requires)


def _parse_mod_required_features(
    raw_features: object,
    path: str,
    errors: list[PackValidationError],
) -> tuple[str, ...] | None:
    if not isinstance(raw_features, list):
        errors.append(
            PackValidationError(
                path,
                "invalid_type",
                "'required_features' must be an array of supported feature strings",
                field="required_features",
            )
        )
        return None
    if len(raw_features) > MAX_REQUIRED_FEATURES:
        errors.append(
            PackValidationError(
                path,
                "too_many_items",
                f"'required_features' may contain at most {MAX_REQUIRED_FEATURES} entries",
                field="required_features",
            )
        )
        return None

    start_count = len(errors)
    seen_features: set[str] = set()
    validated: list[str] = []
    for index, raw_feature in enumerate(raw_features):
        if (
            not isinstance(raw_feature, str)
            or len(raw_feature) == 0
            or len(raw_feature) > MAX_FEATURE_LENGTH
            or not all(0x20 <= ord(character) <= 0x7E for character in raw_feature)
            or FEATURE_PATTERN.fullmatch(raw_feature) is None
        ):
            errors.append(
                PackValidationError(
                    path,
                    "invalid_required_feature",
                    f"'required_features[{index}]' entry {raw_feature!r} is not a valid feature identifier",
                    field="required_features",
                )
            )
            continue
        if raw_feature in seen_features:
            errors.append(
                PackValidationError(
                    path,
                    "duplicate_entry",
                    f"'required_features' contains duplicate entry {raw_feature!r}",
                    field="required_features",
                )
            )
            continue
        if raw_feature not in SUPPORTED_REQUIRED_FEATURES:
            errors.append(
                PackValidationError(
                    path,
                    "unsupported_required_feature",
                    f"unsupported required feature '{raw_feature}'",
                    field="required_features",
                )
            )
            continue
        seen_features.add(raw_feature)
        validated.append(raw_feature)

    if len(errors) != start_count:
        return None
    return tuple(validated)


def _validate_reviewed_mod_instance(
    raw_mod: ReviewedModRelease,
    path: str,
    errors: list[PackValidationError],
) -> ReviewedModRelease | None:
    start_count = len(errors)
    if raw_mod.kind != ENTITY_KIND_MOD:
        errors.append(
            PackValidationError(
                path,
                "invalid_kind",
                f"reviewed mod 'kind' must be {ENTITY_KIND_MOD!r}",
                field="kind",
            )
        )

    mod_id = _validate_slug(raw_mod.mod_id, "id", path, errors)
    version = _validate_version_field(raw_mod.version, path, errors)
    name = _validate_non_empty_text(raw_mod.name, "name", MAX_NAME_LENGTH, path, errors)
    repository: str | None = None
    commit: str | None = None
    subdir: str | None = None
    if not isinstance(raw_mod.reviewed_origin, ReviewedOrigin):
        errors.append(
            PackValidationError(
                path,
                "invalid_origin",
                "'reviewed_origin' must be a ReviewedOrigin instance",
                field="reviewed_origin",
            )
        )
    else:
        repository = _validate_repository_url(
            raw_mod.reviewed_origin.repository,
            f"{path}.reviewed_origin",
            errors,
        )
        if (
            not isinstance(raw_mod.reviewed_origin.commit, str)
            or COMMIT_SHA_PATTERN.fullmatch(raw_mod.reviewed_origin.commit) is None
        ):
            errors.append(
                PackValidationError(
                    f"{path}.reviewed_origin",
                    "invalid_commit",
                    "'commit' must be a pinned 40-character lowercase hex Git SHA",
                    field="commit",
                )
            )
        else:
            commit = raw_mod.reviewed_origin.commit

        if raw_mod.reviewed_origin.subdir is not None:
            subdir = _validate_subdir(
                raw_mod.reviewed_origin.subdir,
                f"{path}.reviewed_origin",
                errors,
            )

    sha256 = _validate_sha256(raw_mod.sha256, path, errors)

    combined_requires: list[object] = []
    requires_shape_ok = True
    if not isinstance(raw_mod.requires, tuple):
        errors.append(
            PackValidationError(
                path,
                "invalid_type",
                "'requires' must be a tuple of mod slugs",
                field="requires",
            )
        )
        requires_shape_ok = False
    else:
        combined_requires.extend(raw_mod.requires)

    if not isinstance(raw_mod.ranged_requires, tuple):
        errors.append(
            PackValidationError(
                path,
                "invalid_type",
                "'ranged_requires' must be a tuple of (id, range) pairs",
                field="requires",
            )
        )
        requires_shape_ok = False
    else:
        for raw_pair in raw_mod.ranged_requires:
            if not isinstance(raw_pair, tuple) or len(raw_pair) != 2:
                errors.append(
                    PackValidationError(
                        path,
                        "invalid_requires",
                        "ranged_requires entries must be (id, range) pairs",
                        field="requires",
                    )
                )
                continue
            combined_requires.append({"id": raw_pair[0], "range": raw_pair[1]})

    parsed_requires = (
        _parse_mod_requires(combined_requires, mod_id, path, errors)
        if requires_shape_ok
        else None
    )
    if not isinstance(raw_mod.required_features, tuple):
        errors.append(
            PackValidationError(
                path,
                "invalid_type",
                "'required_features' must be a tuple of supported feature strings",
                field="required_features",
            )
        )
        parsed_features: tuple[str, ...] | None = None
    else:
        parsed_features = _parse_mod_required_features(
            list(raw_mod.required_features), path, errors
        )

    if (
        len(errors) != start_count
        or mod_id is None
        or version is None
        or name is None
        or repository is None
        or commit is None
        or sha256 is None
        or parsed_requires is None
        or parsed_features is None
    ):
        return None

    bare_requires, ranged_requires = parsed_requires
    return ReviewedModRelease(
        mod_id=mod_id,
        version=version,
        name=name,
        reviewed_origin=ReviewedOrigin(repository=repository, commit=commit, subdir=subdir),
        sha256=sha256,
        requires=bare_requires,
        ranged_requires=ranged_requires,
        required_features=parsed_features,
    )


def _parse_reviewed_mod(
    raw_mod: ReviewedModRelease | Mapping[str, object],
    path: str,
    errors: list[PackValidationError],
) -> ReviewedModRelease | None:
    if isinstance(raw_mod, ReviewedModRelease):
        return _validate_reviewed_mod_instance(raw_mod, path, errors)

    if not isinstance(raw_mod, Mapping):
        errors.append(
            PackValidationError(path, "invalid_type", "reviewed mod entry must be an object")
        )
        return None

    mod_map: dict[str, object] = {}
    for key, value in raw_mod.items():
        if not isinstance(key, str):
            errors.append(
                PackValidationError(path, "invalid_type", "reviewed mod keys must be strings")
            )
            return None
        mod_map[key] = value

    start_count = len(errors)
    _validate_keys(mod_map, MOD_REQUIRED_KEYS, MOD_ALLOWED_KEYS, path, errors)

    if "kind" in mod_map and mod_map["kind"] != ENTITY_KIND_MOD:
        errors.append(
            PackValidationError(
                path,
                "invalid_kind",
                f"reviewed mod 'kind' must be {ENTITY_KIND_MOD!r}",
                field="kind",
            )
        )

    mod_id = _validate_slug(mod_map.get("id"), "id", path, errors) if "id" in mod_map else None
    version = (
        _validate_version_field(mod_map.get("version"), path, errors)
        if "version" in mod_map
        else None
    )
    name = (
        _validate_non_empty_text(mod_map.get("name"), "name", MAX_NAME_LENGTH, path, errors)
        if "name" in mod_map
        else None
    )
    origin = (
        _parse_origin(mod_map.get("reviewed_origin"), path, errors)
        if "reviewed_origin" in mod_map
        else None
    )
    sha256 = (
        _validate_sha256(mod_map.get("sha256"), path, errors)
        if "sha256" in mod_map
        else None
    )

    bare_requires: tuple[str, ...] = ()
    ranged_requires: tuple[tuple[str, str], ...] = ()
    if "requires" in mod_map:
        parsed_requires = _parse_mod_requires(mod_map["requires"], mod_id, path, errors)
        if parsed_requires is not None:
            bare_requires, ranged_requires = parsed_requires

    required_features: tuple[str, ...] = ()
    if "required_features" in mod_map:
        parsed_features = _parse_mod_required_features(
            mod_map["required_features"], path, errors
        )
        if parsed_features is not None:
            required_features = parsed_features

    if (
        len(errors) != start_count
        or mod_id is None
        or version is None
        or name is None
        or origin is None
        or sha256 is None
    ):
        return None

    return ReviewedModRelease(
        mod_id=mod_id,
        version=version,
        name=name,
        reviewed_origin=origin,
        sha256=sha256,
        requires=bare_requires,
        ranged_requires=ranged_requires,
        required_features=required_features,
    )


def parse_accepted_baseline(
    raw_baseline: object,
) -> tuple[AcceptedPackBaseline | None, tuple[PackValidationError, ...]]:
    errors: list[PackValidationError] = []
    if not isinstance(raw_baseline, Mapping):
        errors.append(
            PackValidationError(
                "baseline",
                "invalid_baseline",
                "accepted baseline must be an object with 'packs'",
            )
        )
        return None, tuple(errors)

    baseline_map: dict[str, object] = {}
    for key, value in raw_baseline.items():
        if not isinstance(key, str):
            errors.append(
                PackValidationError(
                    "baseline",
                    "invalid_baseline",
                    "accepted baseline keys must be strings",
                )
            )
            return None, tuple(errors)
        baseline_map[key] = value

    _validate_keys(
        baseline_map,
        BASELINE_REQUIRED_KEYS,
        BASELINE_ALLOWED_KEYS,
        "baseline",
        errors,
        reject_nested_choices=False,
    )

    approved_origins: dict[str, str] = {}
    if "approved_origins" in baseline_map:
        raw_origins = baseline_map["approved_origins"]
        if not isinstance(raw_origins, Mapping):
            errors.append(
                PackValidationError(
                    "baseline.approved_origins",
                    "invalid_baseline",
                    "'approved_origins' must map pack IDs to HTTPS repository URLs",
                )
            )
        else:
            for raw_pack_id, raw_repo in sorted(raw_origins.items(), key=lambda pair: str(pair[0])):
                valid_id = _validate_slug(
                    raw_pack_id,
                    "approved_origins",
                    "baseline.approved_origins",
                    errors,
                )
                valid_repo = _validate_repository_url(
                    raw_repo,
                    "baseline.approved_origins",
                    errors,
                    field_name=str(raw_pack_id),
                )
                if valid_id is not None and valid_repo is not None:
                    approved_origins[valid_id] = valid_repo

    parsed_packs: list[FlatPackDefault] = []
    seen_releases: set[tuple[str, str]] = set()
    origin_by_pack_id: dict[str, str] = dict(approved_origins)

    raw_packs = baseline_map.get("packs")
    if "packs" in baseline_map:
        if not isinstance(raw_packs, list):
            errors.append(
                PackValidationError(
                    "baseline.packs",
                    "invalid_baseline",
                    "'packs' must be an array",
                )
            )
        else:
            for index, raw_pack in enumerate(raw_packs):
                pack = _parse_flat_pack(raw_pack, f"baseline.packs[{index}]", errors)
                if pack is None:
                    continue
                release_key = (pack.pack_id, pack.version)
                if release_key in seen_releases:
                    errors.append(
                        PackValidationError(
                            f"baseline.packs[{index}]",
                            "duplicate_pack_release",
                            f"baseline contains duplicate pack release '{pack.pack_id}@{pack.version}'",
                        )
                    )
                    continue
                expected_repo = origin_by_pack_id.get(pack.pack_id)
                if expected_repo is not None and expected_repo != pack.reviewed_origin.repository:
                    errors.append(
                        PackValidationError(
                            f"baseline.packs[{index}]",
                            "competing_origin",
                            f"baseline pack '{pack.pack_id}' has conflicting origin repositories: {expected_repo!r} vs {pack.reviewed_origin.repository!r}",
                            field="repository",
                        )
                    )
                    continue
                origin_by_pack_id[pack.pack_id] = pack.reviewed_origin.repository
                seen_releases.add(release_key)
                parsed_packs.append(pack)

    if errors:
        return None, tuple(errors)

    sorted_packs = tuple(
        sorted(parsed_packs, key=lambda pack: (pack.pack_id, _version_sort_key(pack.version)))
    )
    sorted_origins = tuple(sorted(origin_by_pack_id.items()))
    return AcceptedPackBaseline(packs=sorted_packs, approved_origins=sorted_origins), ()


def _compare_pack_against_baseline(
    candidate: FlatPackDefault,
    accepted: FlatPackDefault,
    path: str,
    errors: list[PackValidationError],
) -> None:
    if candidate.reviewed_origin.repository != accepted.reviewed_origin.repository:
        errors.append(
            PackValidationError(
                path,
                "competing_origin",
                f"accepted pack '{accepted.pack_id}@{accepted.version}' belongs to reviewed repository "
                f"{accepted.reviewed_origin.repository!r}, cannot replace with {candidate.reviewed_origin.repository!r}",
                field="reviewed_origin.repository",
            )
        )
    if candidate.reviewed_origin.commit != accepted.reviewed_origin.commit:
        errors.append(
            PackValidationError(
                path,
                "baseline_pack_origin_changed",
                f"accepted pack '{accepted.pack_id}@{accepted.version}' origin commit changed "
                f"from {accepted.reviewed_origin.commit!r} to {candidate.reviewed_origin.commit!r}",
                field="reviewed_origin.commit",
            )
        )
    if candidate.reviewed_origin.subdir != accepted.reviewed_origin.subdir:
        errors.append(
            PackValidationError(
                path,
                "baseline_pack_origin_changed",
                f"accepted pack '{accepted.pack_id}@{accepted.version}' origin subdir changed "
                f"from {accepted.reviewed_origin.subdir!r} to {candidate.reviewed_origin.subdir!r}",
                field="reviewed_origin.subdir",
            )
        )

    accepted_ids = [member.member_id for member in accepted.members]
    candidate_ids = [member.member_id for member in candidate.members]
    accepted_set = set(accepted_ids)
    candidate_set = set(candidate_ids)

    if accepted_set != candidate_set:
        added = sorted(candidate_set - accepted_set)
        removed = sorted(accepted_set - candidate_set)
        parts: list[str] = []
        if added:
            parts.append(f"added={added}")
        if removed:
            parts.append(f"removed={removed}")
        errors.append(
            PackValidationError(
                path,
                "baseline_member_set_changed",
                f"accepted pack '{accepted.pack_id}@{accepted.version}' member set changed ({', '.join(parts)})",
                field="members",
            )
        )
    elif accepted_ids != candidate_ids:
        errors.append(
            PackValidationError(
                path,
                "baseline_member_order_changed",
                f"accepted pack '{accepted.pack_id}@{accepted.version}' member order changed "
                f"from {accepted_ids} to {candidate_ids}",
                field="members",
            )
        )

    accepted_by_id = {member.member_id: member for member in accepted.members}
    candidate_by_id = {member.member_id: member for member in candidate.members}
    for member_id in accepted_ids:
        if member_id not in candidate_by_id:
            continue
        baseline_member = accepted_by_id[member_id]
        candidate_member = candidate_by_id[member_id]
        if candidate_member.version != baseline_member.version:
            errors.append(
                PackValidationError(
                    path,
                    "baseline_member_version_changed",
                    f"accepted pack '{accepted.pack_id}@{accepted.version}' member '{member_id}' version changed "
                    f"from {baseline_member.version!r} to {candidate_member.version!r}",
                    field=f"members.{member_id}.version",
                )
            )
        if candidate_member.reviewed_origin.repository != baseline_member.reviewed_origin.repository:
            errors.append(
                PackValidationError(
                    path,
                    "competing_origin",
                    f"accepted pack '{accepted.pack_id}@{accepted.version}' member '{member_id}' repository redirected "
                    f"from {baseline_member.reviewed_origin.repository!r} to {candidate_member.reviewed_origin.repository!r}",
                    field=f"members.{member_id}.reviewed_origin.repository",
                )
            )
            errors.append(
                PackValidationError(
                    path,
                    "baseline_member_origin_changed",
                    f"accepted pack '{accepted.pack_id}@{accepted.version}' member '{member_id}' repository changed "
                    f"from {baseline_member.reviewed_origin.repository!r} to {candidate_member.reviewed_origin.repository!r}",
                    field=f"members.{member_id}.reviewed_origin.repository",
                )
            )
        if candidate_member.reviewed_origin.commit != baseline_member.reviewed_origin.commit:
            errors.append(
                PackValidationError(
                    path,
                    "baseline_member_origin_changed",
                    f"accepted pack '{accepted.pack_id}@{accepted.version}' member '{member_id}' commit changed "
                    f"from {baseline_member.reviewed_origin.commit!r} to {candidate_member.reviewed_origin.commit!r}",
                    field=f"members.{member_id}.reviewed_origin.commit",
                )
            )
        if candidate_member.reviewed_origin.subdir != baseline_member.reviewed_origin.subdir:
            errors.append(
                PackValidationError(
                    path,
                    "baseline_member_origin_changed",
                    f"accepted pack '{accepted.pack_id}@{accepted.version}' member '{member_id}' subdir changed "
                    f"from {baseline_member.reviewed_origin.subdir!r} to {candidate_member.reviewed_origin.subdir!r}",
                    field=f"members.{member_id}.reviewed_origin.subdir",
                )
            )
        if candidate_member.sha256 != baseline_member.sha256:
            errors.append(
                PackValidationError(
                    path,
                    "baseline_member_digest_changed",
                    f"accepted pack '{accepted.pack_id}@{accepted.version}' member '{member_id}' sha256 changed "
                    f"from {baseline_member.sha256!r} to {candidate_member.sha256!r}",
                    field=f"members.{member_id}.sha256",
                )
            )

    accepted_presets = accepted.presets_dict()
    candidate_presets = candidate.presets_dict()
    for preset_key in sorted(set(accepted_presets) | set(candidate_presets)):
        if preset_key not in accepted_presets:
            errors.append(
                PackValidationError(
                    path,
                    "baseline_preset_changed",
                    f"accepted pack '{accepted.pack_id}@{accepted.version}' preset '{preset_key}' added "
                    f"with value {candidate_presets[preset_key]!r}",
                    field=f"presets.{preset_key}",
                )
            )
            continue
        if preset_key not in candidate_presets:
            errors.append(
                PackValidationError(
                    path,
                    "baseline_preset_changed",
                    f"accepted pack '{accepted.pack_id}@{accepted.version}' preset '{preset_key}' removed "
                    f"(was {accepted_presets[preset_key]!r})",
                    field=f"presets.{preset_key}",
                )
            )
            continue
        baseline_value = accepted_presets[preset_key]
        candidate_value = candidate_presets[preset_key]
        if (type(baseline_value), baseline_value) != (type(candidate_value), candidate_value):
            errors.append(
                PackValidationError(
                    path,
                    "baseline_preset_changed",
                    f"accepted pack '{accepted.pack_id}@{accepted.version}' preset '{preset_key}' changed "
                    f"from {baseline_value!r} ({type(baseline_value).__name__}) to {candidate_value!r} ({type(candidate_value).__name__})",
                    field=f"presets.{preset_key}",
                )
            )


def _detect_pack_member_cycle(
    pinned_releases: Mapping[str, ReviewedModRelease],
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


def _validate_pack_member_closure(
    pack: FlatPackDefault,
    path: str,
    pinned_releases: Mapping[str, ReviewedModRelease],
    errors: list[PackValidationError],
) -> None:
    for member in pack.members:
        release = pinned_releases.get(member.member_id)
        if release is None:
            continue
        ranged_map = dict(release.ranged_requires)
        for dependency_id in release.required_mod_ids:
            pinned_dependency = pinned_releases.get(dependency_id)
            if pinned_dependency is None:
                errors.append(
                    PackValidationError(
                        path,
                        "incompatible_pack_members",
                        f"pack '{pack.pack_id}@{pack.version}' pins '{member.member_id}@{member.version}' "
                        f"which requires '{dependency_id}', but '{dependency_id}' is not pinned in the pack",
                        field="members",
                    )
                )
                continue
            raw_range = ranged_map.get(dependency_id)
            if raw_range is None:
                continue
            parsed_range = parse_release_version_range(raw_range)
            dep_version = parse_canonical_version(pinned_dependency.version)
            if (
                not isinstance(parsed_range, ReleaseVersionRange)
                or dep_version is None
                or not parsed_range.contains(dep_version)
            ):
                errors.append(
                    PackValidationError(
                        path,
                        "incompatible_member_range",
                        f"pack '{pack.pack_id}@{pack.version}' pins '{member.member_id}@{member.version}' "
                        f"which requires '{dependency_id}' matching {raw_range!r}, "
                        f"but pack pins '{dependency_id}@{pinned_dependency.version}'",
                        field="members",
                    )
                )

    cycle = _detect_pack_member_cycle(pinned_releases)
    if cycle is not None:
        errors.append(
            PackValidationError(
                path,
                "pack_member_dependency_cycle",
                f"pack '{pack.pack_id}@{pack.version}' pins a cyclic dependency closure: {' -> '.join(cycle)}",
                field="members",
            )
        )


def _validate_pack_members_against_mods(
    pack: FlatPackDefault,
    path: str,
    known_pack_ids: frozenset[str],
    mods_by_id: Mapping[str, list[ReviewedModRelease]],
    mods_by_id_version: Mapping[tuple[str, str], ReviewedModRelease],
    mod_origin_by_id: Mapping[str, str],
    errors: list[PackValidationError],
) -> None:
    pinned_releases: dict[str, ReviewedModRelease] = {}
    for index, member in enumerate(pack.members):
        member_path = f"{path}.members[{index}]"
        if member.member_id in known_pack_ids:
            errors.append(
                PackValidationError(
                    member_path,
                    "nested_pack_forbidden",
                    f"member '{member.member_id}' refers to a pack; nested packs are forbidden",
                    field="id",
                )
            )
            continue
        if member.member_id not in mods_by_id:
            errors.append(
                PackValidationError(
                    member_path,
                    "unknown_member",
                    f"member '{member.member_id}' does not match any reviewed mod",
                    field="id",
                )
            )
            continue

        reviewed_repo = mod_origin_by_id[member.member_id]
        if member.reviewed_origin.repository != reviewed_repo:
            errors.append(
                PackValidationError(
                    member_path,
                    "competing_origin",
                    f"member '{member.member_id}' cannot be redirected from reviewed repository "
                    f"{reviewed_repo!r} to {member.reviewed_origin.repository!r}",
                    field="reviewed_origin.repository",
                )
            )
            continue

        reviewed_release = mods_by_id_version.get((member.member_id, member.version))
        if reviewed_release is None:
            errors.append(
                PackValidationError(
                    member_path,
                    "unknown_member_version",
                    f"member '{member.member_id}@{member.version}' does not match any reviewed mod release",
                    field="version",
                )
            )
            continue

        if member.reviewed_origin.commit != reviewed_release.reviewed_origin.commit:
            errors.append(
                PackValidationError(
                    member_path,
                    "member_origin_mismatch",
                    f"member '{member.member_id}@{member.version}' commit {member.reviewed_origin.commit!r} "
                    f"does not match reviewed commit {reviewed_release.reviewed_origin.commit!r}",
                    field="reviewed_origin.commit",
                )
            )
        if member.reviewed_origin.subdir != reviewed_release.reviewed_origin.subdir:
            errors.append(
                PackValidationError(
                    member_path,
                    "member_origin_mismatch",
                    f"member '{member.member_id}@{member.version}' subdir {member.reviewed_origin.subdir!r} "
                    f"does not match reviewed subdir {reviewed_release.reviewed_origin.subdir!r}",
                    field="reviewed_origin.subdir",
                )
            )
        if member.sha256 != reviewed_release.sha256:
            errors.append(
                PackValidationError(
                    member_path,
                    "member_digest_mismatch",
                    f"member '{member.member_id}@{member.version}' sha256 {member.sha256!r} "
                    f"does not match reviewed digest {reviewed_release.sha256!r}",
                    field="sha256",
                )
            )
        pinned_releases[member.member_id] = reviewed_release

    if pinned_releases:
        _validate_pack_member_closure(pack, path, pinned_releases, errors)


def check_pack_defaults(
    reviewed_mods: Sequence[ReviewedModRelease | Mapping[str, object]],
    candidate_packs: Sequence[object],
    accepted_baseline: AcceptedPackBaseline | None = None,
    reviewed_pack_origins: Mapping[str, str] | None = None,
) -> PackCheckResult:
    errors: list[PackValidationError] = []

    mods_by_id: dict[str, list[ReviewedModRelease]] = {}
    mods_by_id_version: dict[tuple[str, str], ReviewedModRelease] = {}
    mod_origin_by_id: dict[str, str] = {}

    for index, raw_mod in enumerate(reviewed_mods):
        mod = _parse_reviewed_mod(raw_mod, f"mods[{index}]", errors)
        if mod is None:
            continue
        release_key = (mod.mod_id, mod.version)
        if release_key in mods_by_id_version:
            errors.append(
                PackValidationError(
                    f"mods[{index}]",
                    "duplicate_mod_release",
                    f"duplicate reviewed mod release '{mod.mod_id}@{mod.version}'",
                )
            )
            continue
        existing_repo = mod_origin_by_id.get(mod.mod_id)
        if existing_repo is not None and existing_repo != mod.reviewed_origin.repository:
            errors.append(
                PackValidationError(
                    f"mods[{index}]",
                    "competing_origin",
                    f"reviewed mod '{mod.mod_id}' has competing origin repositories: {existing_repo!r} vs {mod.reviewed_origin.repository!r}",
                    field="reviewed_origin.repository",
                )
            )
            continue
        mod_origin_by_id[mod.mod_id] = mod.reviewed_origin.repository
        mods_by_id_version[release_key] = mod
        mods_by_id.setdefault(mod.mod_id, []).append(mod)

    baseline_by_release: dict[tuple[str, str], FlatPackDefault] = {}
    approved_origin_by_pack_id: dict[str, str] = {}

    if accepted_baseline is not None:
        for raw_pack_id, raw_repo in sorted(
            accepted_baseline.approved_origins,
            key=lambda pair: str(pair[0]),
        ):
            valid_id = _validate_slug(
                raw_pack_id,
                "approved_origins",
                "baseline.approved_origins",
                errors,
            )
            valid_repo = _validate_repository_url(
                raw_repo,
                "baseline.approved_origins",
                errors,
                field_name=str(raw_pack_id),
            )
            if valid_id is not None and valid_repo is not None:
                approved_origin_by_pack_id[valid_id] = valid_repo
        for baseline_pack in accepted_baseline.packs:
            baseline_path = f"baseline.{baseline_pack.pack_id}@{baseline_pack.version}"
            valid_pack_repo = _validate_repository_url(
                baseline_pack.reviewed_origin.repository,
                f"{baseline_path}.reviewed_origin",
                errors,
            )
            for member_index, baseline_member in enumerate(baseline_pack.members):
                _validate_repository_url(
                    baseline_member.reviewed_origin.repository,
                    f"{baseline_path}.members[{member_index}].reviewed_origin",
                    errors,
                )
            _validate_flat_pack_presets(baseline_pack.presets, baseline_path, errors)
            if valid_pack_repo is not None:
                approved_origin_by_pack_id.setdefault(baseline_pack.pack_id, valid_pack_repo)
            if baseline_pack.pack_id in mods_by_id:
                errors.append(
                    PackValidationError(
                        baseline_path,
                        "identity_collision",
                        f"baseline pack id '{baseline_pack.pack_id}' collides with reviewed mod id",
                        field="id",
                    )
                )
            baseline_by_release[(baseline_pack.pack_id, baseline_pack.version)] = baseline_pack

    allowlist_enforced = reviewed_pack_origins is not None
    if reviewed_pack_origins is not None:
        for raw_pack_id, raw_repo in sorted(reviewed_pack_origins.items()):
            valid_id = _validate_slug(raw_pack_id, "reviewed_pack_origins", "reviewed_pack_origins", errors)
            valid_repo = _validate_repository_url(
                raw_repo,
                "reviewed_pack_origins",
                errors,
                field_name=raw_pack_id,
            )
            if valid_id is None or valid_repo is None:
                continue
            existing_origin = approved_origin_by_pack_id.get(valid_id)
            if existing_origin is not None and existing_origin != valid_repo:
                errors.append(
                    PackValidationError(
                        "reviewed_pack_origins",
                        "competing_origin",
                        f"reviewed origin for '{valid_id}' ({valid_repo!r}) conflicts with accepted baseline origin ({existing_origin!r})",
                        field=valid_id,
                    )
                )
                continue
            approved_origin_by_pack_id[valid_id] = valid_repo

    parsed_candidates: list[tuple[str, FlatPackDefault]] = []
    for index, raw_pack in enumerate(candidate_packs):
        pack_path = f"packs[{index}]"
        pack = _parse_flat_pack(raw_pack, pack_path, errors)
        if pack is not None:
            parsed_candidates.append((pack_path, pack))

    known_pack_ids = frozenset(
        {pack.pack_id for _, pack in parsed_candidates}
        | {pack.pack_id for pack in baseline_by_release.values()}
    )

    candidate_by_release: dict[tuple[str, str], FlatPackDefault] = {}
    candidate_origin_by_pack_id: dict[str, str] = {}

    for pack_path, pack in parsed_candidates:
        if pack.pack_id in mods_by_id:
            errors.append(
                PackValidationError(
                    pack_path,
                    "identity_collision",
                    f"pack id '{pack.pack_id}' collides with reviewed mod id; share display 'name' instead of 'id'",
                    field="id",
                )
            )

        release_key = (pack.pack_id, pack.version)
        if release_key in candidate_by_release:
            errors.append(
                PackValidationError(
                    pack_path,
                    "duplicate_pack_release",
                    f"duplicate candidate pack release '{pack.pack_id}@{pack.version}'",
                )
            )
            if (
                candidate_by_release[release_key].reviewed_origin.repository
                != pack.reviewed_origin.repository
            ):
                errors.append(
                    PackValidationError(
                        pack_path,
                        "competing_origin",
                        f"competing candidate origins for '{pack.pack_id}@{pack.version}'",
                        field="reviewed_origin.repository",
                    )
                )
            continue

        previous_candidate_repo = candidate_origin_by_pack_id.get(pack.pack_id)
        if (
            previous_candidate_repo is not None
            and previous_candidate_repo != pack.reviewed_origin.repository
        ):
            errors.append(
                PackValidationError(
                    pack_path,
                    "competing_origin",
                    f"pack '{pack.pack_id}' has competing candidate repositories: "
                    f"{previous_candidate_repo!r} vs {pack.reviewed_origin.repository!r}",
                    field="reviewed_origin.repository",
                )
            )
        else:
            candidate_origin_by_pack_id[pack.pack_id] = pack.reviewed_origin.repository

        approved_repo = approved_origin_by_pack_id.get(pack.pack_id)
        baseline_pack = baseline_by_release.get(release_key)
        if approved_repo is not None and pack.reviewed_origin.repository != approved_repo:
            if baseline_pack is None:
                errors.append(
                    PackValidationError(
                        pack_path,
                        "competing_origin",
                        f"pack '{pack.pack_id}' belongs to approved repository {approved_repo!r}, "
                        f"cannot accept candidate from unrelated repository {pack.reviewed_origin.repository!r}",
                        field="reviewed_origin.repository",
                    )
                )
        elif allowlist_enforced and approved_repo is None:
            errors.append(
                PackValidationError(
                    pack_path,
                    "unreviewed_origin",
                    f"pack '{pack.pack_id}' is not present in the external reviewed pack origins allowlist",
                    field="reviewed_origin.repository",
                )
            )

        if baseline_pack is not None:
            _compare_pack_against_baseline(pack, baseline_pack, pack_path, errors)

        _validate_pack_members_against_mods(
            pack,
            pack_path,
            known_pack_ids,
            mods_by_id,
            mods_by_id_version,
            mod_origin_by_id,
            errors,
        )

        candidate_by_release[release_key] = pack

    for release_key, baseline_pack in sorted(baseline_by_release.items()):
        if release_key in candidate_by_release:
            continue
        _validate_pack_members_against_mods(
            baseline_pack,
            f"baseline.{baseline_pack.pack_id}@{baseline_pack.version}",
            known_pack_ids,
            mods_by_id,
            mods_by_id_version,
            mod_origin_by_id,
            errors,
        )

    merged_packs: dict[tuple[str, str], FlatPackDefault] = dict(baseline_by_release)
    merged_packs.update(candidate_by_release)

    # Omit v2-only releases from advisory.mods[] rather than flattening ranged requires or dropping required_features;
    # flat_pack_selection.cpp validates pinned v2 pack members directly against the v2 catalog.
    flat_advisory_mods = tuple(
        sorted(
            (
                mod
                for mod in mods_by_id_version.values()
                if mod.is_flat_advisory_representable
            ),
            key=lambda mod: (mod.mod_id, _version_sort_key(mod.version)),
        )
    )
    if len(flat_advisory_mods) > MAX_MODS:
        errors.append(
            PackValidationError(
                "mods",
                "too_many_mods",
                f"advisory catalog may contain at most {MAX_MODS} mod entries",
                field="mods",
            )
        )
    if len(merged_packs) > MAX_PACKS:
        errors.append(
            PackValidationError(
                "packs",
                "too_many_packs",
                f"advisory catalog may contain at most {MAX_PACKS} pack entries",
                field="packs",
            )
        )

    if errors:
        return PackCheckResult(errors=tuple(errors), advisory_catalog=None)

    sorted_packs = tuple(
        sorted(
            merged_packs.values(),
            key=lambda pack: (pack.pack_id, _version_sort_key(pack.version)),
        )
    )
    return PackCheckResult(
        errors=(),
        advisory_catalog=AdvisoryCatalogSnapshot(mods=flat_advisory_mods, packs=sorted_packs),
    )


def verify_legacy_v1_catalog_unchanged(
    repo_root: Path,
    expected_index_bytes: bytes,
    mods_dir: Path | None = None,
) -> LegacyV1ComparisonResult:
    expected_sha256 = hashlib.sha256(expected_index_bytes).hexdigest()
    errors: list[PackValidationError] = []

    first_validation = validate_repository(repo_root, mods_dir)
    if not first_validation.is_valid:
        for validation_error in first_validation.errors:
            errors.append(
                PackValidationError(
                    validation_error.path,
                    f"legacy_{validation_error.code}",
                    validation_error.message,
                )
            )
        return LegacyV1ComparisonResult(
            matches=False,
            actual_size=0,
            expected_size=len(expected_index_bytes),
            actual_sha256="",
            expected_sha256=expected_sha256,
            errors=tuple(errors),
        )

    second_validation = validate_repository(repo_root, mods_dir)
    first_bytes = render_index_json(first_validation.manifests).encode("utf-8")
    second_bytes = render_index_json(second_validation.manifests).encode("utf-8")
    actual_sha256 = hashlib.sha256(first_bytes).hexdigest()

    if first_bytes != second_bytes:
        errors.append(
            PackValidationError(
                "dist/index.json",
                "legacy_nondeterministic",
                "repeated legacy v1 catalog renders diverged",
            )
        )

    if first_bytes != expected_index_bytes:
        errors.append(
            PackValidationError(
                "dist/index.json",
                "legacy_catalog_changed",
                f"rendered legacy v1 catalog ({len(first_bytes)} bytes, sha256={actual_sha256}) "
                f"differs from expected baseline ({len(expected_index_bytes)} bytes, sha256={expected_sha256})",
            )
        )

    parsed_payload = json.loads(first_bytes.decode("utf-8"))
    if isinstance(parsed_payload, dict) and isinstance(parsed_payload.get("mods"), list):
        for entry in parsed_payload["mods"]:
            if isinstance(entry, dict) and entry.get("kind") == ENTITY_KIND_PACK:
                errors.append(
                    PackValidationError(
                        "dist/index.json",
                        "disguised_pack_in_legacy_catalog",
                        f"legacy v1 catalog must not contain pack entry {entry.get('id')!r}",
                    )
                )

    return LegacyV1ComparisonResult(
        matches=len(errors) == 0,
        actual_size=len(first_bytes),
        expected_size=len(expected_index_bytes),
        actual_sha256=actual_sha256,
        expected_sha256=expected_sha256,
        errors=tuple(errors),
    )


def _load_json_file(file_path: Path) -> object:
    return load_strict_json_file(file_path)


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Advisory offline checker for flat pack default identity and immutability."
    )
    parser.add_argument(
        "--mods",
        type=Path,
        required=True,
        help="Path to JSON array of reviewed mod release objects.",
    )
    parser.add_argument(
        "--packs",
        type=Path,
        required=True,
        help="Path to JSON array of candidate advisory pack objects.",
    )
    parser.add_argument(
        "--baseline",
        type=Path,
        default=None,
        help="Optional path to external immutable accepted pack baseline JSON object.",
    )
    parser.add_argument(
        "--origins",
        type=Path,
        default=None,
        help="Optional path to external reviewed pack origins JSON object ({pack_id: repository}).",
    )
    parser.add_argument(
        "--verify-legacy-repo",
        type=Path,
        default=None,
        help="Optional hub repository root to verify unchanged legacy v1 index rendering.",
    )
    parser.add_argument(
        "--expected-legacy-index",
        type=Path,
        default=None,
        help="Expected legacy dist/index.json byte baseline paired with --verify-legacy-repo.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)

    try:
        raw_mods = _load_json_file(args.mods)
        raw_packs = _load_json_file(args.packs)
    except (OSError, ValueError) as error:
        print(f"Failed to load advisory input: {error}", file=sys.stderr)
        return 1

    if not isinstance(raw_mods, list) or not isinstance(raw_packs, list):
        print("Advisory '--mods' and '--packs' inputs must be JSON arrays.", file=sys.stderr)
        return 1

    baseline: AcceptedPackBaseline | None = None
    if args.baseline is not None:
        try:
            raw_baseline = _load_json_file(args.baseline)
        except (OSError, ValueError) as error:
            print(f"Failed to load external baseline: {error}", file=sys.stderr)
            return 1
        baseline, baseline_errors = parse_accepted_baseline(raw_baseline)
        if baseline_errors:
            for error in baseline_errors:
                print(error.format_line(), file=sys.stderr)
            return 1

    reviewed_origins: dict[str, str] | None = None
    if args.origins is not None:
        try:
            raw_origins = _load_json_file(args.origins)
        except (OSError, ValueError) as error:
            print(f"Failed to load reviewed pack origins: {error}", file=sys.stderr)
            return 1
        if not isinstance(raw_origins, dict) or not all(
            isinstance(key, str) and isinstance(value, str) for key, value in raw_origins.items()
        ):
            print("'--origins' must be a JSON object mapping pack IDs to HTTPS URLs.", file=sys.stderr)
            return 1
        reviewed_origins = raw_origins

    result = check_pack_defaults(
        reviewed_mods=raw_mods,
        candidate_packs=raw_packs,
        accepted_baseline=baseline,
        reviewed_pack_origins=reviewed_origins,
    )
    if not result.is_valid:
        for error in result.errors:
            print(error.format_line(), file=sys.stderr)
        return 1

    if args.verify_legacy_repo is not None:
        expected_path = args.expected_legacy_index or (
            args.verify_legacy_repo.resolve() / "dist" / "index.json"
        )
        try:
            expected_bytes = expected_path.read_bytes()
        except OSError as error:
            print(f"Failed to read expected legacy index: {error}", file=sys.stderr)
            return 1
        legacy_check = verify_legacy_v1_catalog_unchanged(args.verify_legacy_repo, expected_bytes)
        if not legacy_check.matches:
            for error in legacy_check.errors:
                print(error.format_line(), file=sys.stderr)
            return 1

    assert result.advisory_catalog is not None
    print(
        f"Advisory pack check passed: {len(result.advisory_catalog.mods)} mod(s), "
        f"{len(result.advisory_catalog.packs)} pack release(s), 0 errors."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
