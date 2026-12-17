from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import sys
from types import MappingProxyType
from typing import Literal
from urllib.parse import urlparse

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.check_pack_default import (
    ENTITY_KIND_MOD,
    ENTITY_KIND_PACK,
    MAX_EFFECTIVE_PROFILE_CUSTOM_SETTINGS,
    MAX_PACK_MEMBERS,
    MAX_PRESET_KEY_LENGTH,
    MAX_PRESET_VALUE_LENGTH,
    MAX_PRESETS,
    OFFICIAL_PROFILE_RESERVED_PROVENANCE_SETTINGS,
    PRESET_KEY_PATTERN,
    PROFILE_LOCK_MAX_CUSTOM_SETTINGS,
    PROFILE_LOCK_MAX_SETTING_KEY_BYTES,
    PROFILE_LOCK_MAX_SETTING_VALUE_BYTES,
    PROFILE_LOCK_SETTING_KEY_PATTERN,
    RESERVED_PROFILE_SETTING_PREFIX,
    SELF_CLAIM_KEYS,
    PackMemberPin,
    PresetValue,
    ReviewedModRelease,
    ReviewedOrigin,
    check_pack_defaults,
    parse_accepted_baseline,
    parse_strict_stable_version,
    verify_legacy_v1_catalog_unchanged,
)
from scripts.release_history import (
    V2_FORMAT_VERSION,
    HubManifest,
    NormalizedCatalog,
    ReleaseVersionRange,
    ValidationError,
    check_external_baseline_path,
    parse_canonical_version,
    parse_release_version_range,
)
from scripts.release_origins import ApprovedOrigin, validate_release_origins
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
    MAX_SUBDIR_LENGTH,
    RESERVED_MOD_IDS,
    SHA256_PATTERN,
    SLUG_PATTERN,
    SUBDIR_SEGMENT_PATTERN,
    SUPPORTED_REQUIRED_FEATURES,
    SUPPORTED_SOURCE_KIND,
    WITHDRAWN_FORBIDDEN_LOCATOR_KEYS,
    load_strict_json_file,
)


ADVISORY_CHOICES_FORMAT = "gen3-mod-hub-advisory-pack-choices"
ADVISORY_CHOICES_FORMAT_VERSION = 1

DEFAULT_IMPLICIT_CHOICE_ID = "default"
MAX_ADVISORY_BYTES = 4 * 1024 * 1024
MAX_ADVISORY_MODS = 1024
MAX_ADVISORY_PACKS = 1024
MAX_CHOICES_PER_PACK = 16
MAX_EXPANSION_DEPTH = 8
MAX_RESOLVED_MEMBERS = MAX_PACK_MEMBERS
MAX_NESTED_PINS = 64
MAX_NESTED_SETTINGS_GROUPS = 64
MAX_EXPANSION_VISITS = 256
MAX_EXCLUSIONS = 32
MAX_MUTUALLY_EXCLUSIVE_GROUPS = 16
MAX_MUTUALLY_EXCLUSIVE_GROUP_SIZE = 16
MAX_CHOICE_LABEL_LENGTH = 120
MAX_ALLOWED_SETTINGS = 64
MIN_REPOSITORY_LENGTH = 12
MAX_REPOSITORY_LENGTH = 256
HTTPS_DEFAULT_PORT = 443
MIN_INT64 = -(1 << 63)
MAX_INT64 = (1 << 63) - 1

HOST_LABEL_PATTERN = re.compile(r"\A[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\Z")
REPO_PATH_SEGMENT_PATTERN = re.compile(r"\A[A-Za-z0-9._~-]+\Z")
FORBIDDEN_REPOSITORY_CHARS = frozenset({"?", "#", ";", "\\", "%", "@", "'", '"'})

DYNAMIC_CHOICE_KEYS = frozenset(
    {
        "any_of",
        "branches",
        "combinations",
        "conditional",
        "dynamic",
        "expression",
        "expressions",
        "groups",
        "matrix",
        "one_of",
        "optional",
        "optional_matrix",
        "optional_members",
        "options",
        "profiles",
        "range",
        "ranges",
        "rules",
        "select",
        "selectable",
        "variants",
        "version_range",
        "when",
        "wildcards",
    }
)

ORIGIN_REQUIRED_KEYS = frozenset({"repository", "commit"})
ORIGIN_ALLOWED_KEYS = ORIGIN_REQUIRED_KEYS | frozenset({"subdir"})

MOD_REQUIRED_KEYS = frozenset({"id", "version", "name", "reviewed_origin", "sha256"})
MOD_ALLOWED_KEYS = MOD_REQUIRED_KEYS | frozenset({"kind", "requires", "required_features"})

MOD_PIN_REQUIRED_KEYS = frozenset({"id", "version", "reviewed_origin", "sha256"})
MOD_PIN_ALLOWED_KEYS = MOD_PIN_REQUIRED_KEYS | frozenset({"kind"})

NESTED_PACK_PIN_REQUIRED_KEYS = frozenset({"kind", "id", "version", "reviewed_origin"})
NESTED_PACK_PIN_ALLOWED_KEYS = NESTED_PACK_PIN_REQUIRED_KEYS | frozenset({"choice"})

CHOICE_REQUIRED_KEYS = frozenset({"id"})
CHOICE_ALLOWED_KEYS = CHOICE_REQUIRED_KEYS | frozenset(
    {"label", "members", "settings", "excludes"}
)

PACK_REQUIRED_KEYS = frozenset(
    {"kind", "id", "version", "name", "reviewed_origin", "members", "presets"}
)
PACK_ALLOWED_KEYS = PACK_REQUIRED_KEYS | frozenset(
    {
        "description",
        "authors",
        "default_choice",
        "choices",
        "excludes",
        "mutually_exclusive",
        "allowed_settings",
    }
)

HISTORY_ROOT_REQUIRED_KEYS = frozenset({"packs"})
HISTORY_ROOT_ALLOWED_KEYS = HISTORY_ROOT_REQUIRED_KEYS | frozenset(
    {"format", "format_version", "provisional", "approved_origins", "mods"}
)

HISTORY_PACK_REQUIRED_KEYS = frozenset(
    {"kind", "id", "version", "name", "reviewed_origin", "default_choice", "choices"}
)
HISTORY_PACK_ALLOWED_KEYS = HISTORY_PACK_REQUIRED_KEYS | frozenset(
    {"description", "authors"}
)

HISTORY_CHOICE_REQUIRED_KEYS = frozenset({"id", "members", "settings"})
HISTORY_CHOICE_ALLOWED_KEYS = HISTORY_CHOICE_REQUIRED_KEYS | frozenset(
    {"label", "nested_pins", "nested_settings"}
)

HISTORY_NESTED_PIN_REQUIRED_KEYS = frozenset({"id", "version", "reviewed_origin", "choice"})
HISTORY_NESTED_PIN_ALLOWED_KEYS = HISTORY_NESTED_PIN_REQUIRED_KEYS | frozenset({"kind"})

SHADOW_MOD_KEYS = frozenset({"mods", "reviewed_mods", "catalog"})
CANDIDATE_AUTHORITY_KEYS = SELF_CLAIM_KEYS | frozenset({"approved_origins"})

V2_REQUIREMENT_OBJECT_REQUIRED_KEYS = frozenset({"id", "range"})
V2_REQUIREMENT_OBJECT_ALLOWED_KEYS = V2_REQUIREMENT_OBJECT_REQUIRED_KEYS

V2_ACTIVE_RELEASE_KNOWN_KEYS = frozenset(
    {
        "version",
        "status",
        "repository",
        "commit",
        "subdir",
        "requires",
        "requires_mods",
        "required_features",
        "engine_min",
        "sha256",
        "source_kind",
    }
)


@dataclass(frozen=True, slots=True)
class PackChoiceValidationError:
    path: str
    code: str
    message: str
    field: str | None = None
    combination: str | None = None
    blocking_refs: tuple[str, ...] = ()

    def format_line(self) -> str:
        parts = [self.path]
        if self.combination is not None:
            parts.append(f"combination={self.combination}")
        if self.field is not None:
            parts.append(f"field={self.field}")
        if self.blocking_refs:
            parts.append(f"blocking={','.join(self.blocking_refs)}")
        header = " ".join(parts)
        return f"{header} [{self.code}]: {self.message}"


@dataclass(frozen=True, slots=True)
class NestedPackPin:
    pack_id: str
    version: str
    reviewed_origin: ReviewedOrigin
    choice_id: str | None = None

    def format_ref(self) -> str:
        choice_suffix = f"#{self.choice_id}" if self.choice_id is not None else ""
        return f"pack:{self.pack_id}@{self.version}{choice_suffix}"


@dataclass(frozen=True, slots=True)
class ResolvedNestedPin:
    pack_id: str
    version: str
    reviewed_origin: ReviewedOrigin
    choice_id: str

    def format_ref(self) -> str:
        return f"pack:{self.pack_id}@{self.version}#{self.choice_id}"

    def to_advisory_dict(self) -> dict[str, object]:
        return {
            "kind": ENTITY_KIND_PACK,
            "id": self.pack_id,
            "version": self.version,
            "reviewed_origin": self.reviewed_origin.to_dict(),
            "choice": self.choice_id,
        }


PackMemberEntry = PackMemberPin | NestedPackPin


@dataclass(frozen=True, slots=True)
class PackChoiceDefinition:
    choice_id: str
    label: str | None = None
    members: tuple[PackMemberEntry, ...] = ()
    settings: tuple[tuple[str, PresetValue], ...] = ()
    excludes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class NestedPackDefinition:
    pack_id: str
    version: str
    name: str
    reviewed_origin: ReviewedOrigin
    members: tuple[PackMemberEntry, ...]
    presets: tuple[tuple[str, PresetValue], ...]
    default_choice: str
    choices: tuple[PackChoiceDefinition, ...]
    excludes: tuple[str, ...] = ()
    mutually_exclusive: tuple[tuple[str, ...], ...] = ()
    allowed_settings: tuple[str, ...] | None = None
    description: str | None = None
    authors: tuple[str, ...] = ()
    kind: Literal["pack"] = ENTITY_KIND_PACK

    def presets_dict(self) -> dict[str, PresetValue]:
        return dict(self.presets)

    def choice_by_id(self, choice_id: str) -> PackChoiceDefinition | None:
        for choice in self.choices:
            if choice.choice_id == choice_id:
                return choice
        return None


@dataclass(frozen=True, slots=True)
class ResolvedChoiceSelection:
    choice_id: str
    members: tuple[PackMemberPin, ...]
    settings: tuple[tuple[str, PresetValue], ...]
    nested_pins: tuple[ResolvedNestedPin, ...] = ()
    nested_settings: tuple[tuple[str, tuple[tuple[str, PresetValue], ...]], ...] = ()
    label: str | None = None

    def settings_dict(self) -> dict[str, PresetValue]:
        return dict(self.settings)

    def nested_settings_dict(self) -> dict[str, dict[str, PresetValue]]:
        return {pack_id: dict(items) for pack_id, items in self.nested_settings}

    def to_advisory_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "id": self.choice_id,
            "members": [member.to_advisory_dict() for member in self.members],
            "nested_pins": [pin.to_advisory_dict() for pin in self.nested_pins],
            "settings": {key: value for key, value in self.settings},
            "nested_settings": {
                pack_id: {key: value for key, value in items}
                for pack_id, items in self.nested_settings
            },
        }
        if self.label is not None:
            payload["label"] = self.label
        return payload


@dataclass(frozen=True, slots=True)
class ResolvedPackChoices:
    pack_id: str
    version: str
    name: str
    reviewed_origin: ReviewedOrigin
    default_choice: str
    choices: tuple[ResolvedChoiceSelection, ...]
    description: str | None = None
    authors: tuple[str, ...] = ()
    kind: Literal["pack"] = ENTITY_KIND_PACK

    def choice_map(self) -> dict[str, ResolvedChoiceSelection]:
        return {choice.choice_id: choice for choice in self.choices}

    def default_selection(self) -> ResolvedChoiceSelection:
        for choice in self.choices:
            if choice.choice_id == self.default_choice:
                return choice
        raise ValueError(
            f"resolved pack '{self.pack_id}@{self.version}' is missing default choice {self.default_choice!r}"
        )

    def to_flat_default_dict(self) -> dict[str, object]:
        default_choice = self.default_selection()
        payload: dict[str, object] = {
            "kind": self.kind,
            "id": self.pack_id,
            "version": self.version,
            "name": self.name,
            "reviewed_origin": self.reviewed_origin.to_dict(),
            "members": [member.to_advisory_dict() for member in default_choice.members],
            "presets": {key: value for key, value in default_choice.settings},
        }
        if self.description is not None:
            payload["description"] = self.description
        if self.authors:
            payload["authors"] = list(self.authors)
        return payload

    def to_advisory_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "kind": self.kind,
            "id": self.pack_id,
            "version": self.version,
            "name": self.name,
            "reviewed_origin": self.reviewed_origin.to_dict(),
            "default_choice": self.default_choice,
            "choices": [choice.to_advisory_dict() for choice in self.choices],
        }
        if self.description is not None:
            payload["description"] = self.description
        if self.authors:
            payload["authors"] = list(self.authors)
        return payload


@dataclass(frozen=True, slots=True)
class AcceptedPackChoicesHistory:
    packs: tuple[ResolvedPackChoices, ...]
    approved_origins: tuple[tuple[str, str], ...] = ()

    def origin_map(self) -> dict[str, str]:
        origins = dict(self.approved_origins)
        for pack in self.packs:
            origins.setdefault(pack.pack_id, pack.reviewed_origin.repository)
        return origins


@dataclass(frozen=True, slots=True)
class AdvisoryPackChoicesCatalog:
    mods: tuple[ReviewedModRelease, ...]
    packs: tuple[ResolvedPackChoices, ...]
    format: str = ADVISORY_CHOICES_FORMAT
    format_version: int = ADVISORY_CHOICES_FORMAT_VERSION

    def to_dict(self) -> dict[str, object]:
        return {
            "format": self.format,
            "format_version": self.format_version,
            "provisional": True,
            "mods": [
                mod.to_advisory_dict()
                for mod in self.mods
                if mod.is_flat_advisory_representable
            ],
            "packs": [pack.to_advisory_dict() for pack in self.packs],
        }

    def to_accepted_history_dict(self) -> dict[str, object]:
        origins = sorted(
            {pack.pack_id: pack.reviewed_origin.repository for pack in self.packs}.items()
        )
        return {
            "format": self.format,
            "format_version": self.format_version,
            "provisional": True,
            "approved_origins": dict(origins),
            "packs": [pack.to_advisory_dict() for pack in self.packs],
        }

    def render_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, ensure_ascii=True) + "\n"

    def render_accepted_history_json(self) -> str:
        return json.dumps(self.to_accepted_history_dict(), indent=2, ensure_ascii=True) + "\n"


@dataclass(frozen=True, slots=True)
class PackChoicesCheckResult:
    errors: tuple[PackChoiceValidationError, ...]
    advisory_catalog: AdvisoryPackChoicesCatalog | None

    @property
    def is_valid(self) -> bool:
        return len(self.errors) == 0


@dataclass(frozen=True, slots=True)
class _HistoryModExtraction:
    active_mods: tuple[ReviewedModRelease, ...]
    withdrawn_releases: frozenset[tuple[str, str]]
    errors: tuple[PackChoiceValidationError, ...]
    ranged_requires: Mapping[tuple[str, str], tuple[tuple[str, str], ...]] = field(
        default_factory=lambda: MappingProxyType({})
    )
    all_mod_ids: frozenset[str] = frozenset()
    unrepresentable_releases: frozenset[tuple[str, str]] = frozenset()


@dataclass(slots=True)
class _ExpansionState:
    combination: str
    visits: int
    resolved_members: list[PackMemberPin]
    resolved_by_id: dict[str, PackMemberPin]
    resolved_source_ref: dict[str, str]
    nested_pins: list[ResolvedNestedPin]
    expanded_packs: dict[str, ResolvedNestedPin]
    nested_settings: dict[str, tuple[tuple[str, PresetValue], ...]]
    exclusions: list[tuple[str, str]]
    mutually_exclusive_groups: list[tuple[str, tuple[str, ...]]]
    active_pack_ids: set[str]
    active_chain: list[str]
    errors: list[PackChoiceValidationError]


def _version_sort_key(version_text: str) -> tuple[int, int, int]:
    parsed = parse_strict_stable_version(version_text)
    if parsed is None:
        return (0, 0, 0)
    return parsed.as_tuple


def _is_strict_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _format_mod_pin_ref(pin: PackMemberPin) -> str:
    subdir_part = f"#{pin.reviewed_origin.subdir}" if pin.reviewed_origin.subdir else ""
    return (
        f"mod:{pin.member_id}@{pin.version}"
        f"({pin.reviewed_origin.repository}@{pin.reviewed_origin.commit[:12]}{subdir_part},"
        f"sha256={pin.sha256[:12]})"
    )


def _validate_slug(
    value: object,
    field_name: str,
    path: str,
    errors: list[PackChoiceValidationError],
    *,
    combination: str | None = None,
) -> str | None:
    if not isinstance(value, str) or len(value) == 0 or len(value) > MAX_ID_LENGTH:
        errors.append(
            PackChoiceValidationError(
                path,
                "invalid_id",
                f"'{field_name}' must be a non-empty slug of at most {MAX_ID_LENGTH} characters",
                field=field_name,
                combination=combination,
            )
        )
        return None
    if SLUG_PATTERN.fullmatch(value) is None:
        errors.append(
            PackChoiceValidationError(
                path,
                "invalid_id",
                f"'{field_name}' value {value!r} must match lowercase slug pattern",
                field=field_name,
                combination=combination,
            )
        )
        return None
    if value in RESERVED_MOD_IDS:
        errors.append(
            PackChoiceValidationError(
                path,
                "reserved_id",
                f"'{field_name}' value {value!r} is reserved",
                field=field_name,
                combination=combination,
            )
        )
        return None
    return value


def _contains_ascii_control(text: str) -> bool:
    return any(ord(character) < 0x20 or ord(character) == 0x7F for character in text)


def _utf8_byte_length(text: str) -> int:
    return len(text.encode("utf-8"))


def _settings_tuples_equal(
    left: tuple[tuple[str, PresetValue], ...],
    right: tuple[tuple[str, PresetValue], ...],
) -> bool:
    if len(left) != len(right):
        return False
    return all(
        left_key == right_key
        and type(left_val) is type(right_val)
        and left_val == right_val
        for (left_key, left_val), (right_key, right_val) in zip(left, right)
    )


def _validate_non_empty_text(
    value: object,
    field_name: str,
    max_length: int,
    path: str,
    errors: list[PackChoiceValidationError],
) -> str | None:
    if not isinstance(value, str):
        errors.append(
            PackChoiceValidationError(
                path,
                "invalid_type",
                f"'{field_name}' must be a string",
                field=field_name,
            )
        )
        return None
    if _contains_ascii_control(value):
        errors.append(
            PackChoiceValidationError(
                path,
                "invalid_text",
                f"'{field_name}' must not contain ASCII control characters",
                field=field_name,
            )
        )
        return None
    if len(value.strip()) == 0:
        errors.append(
            PackChoiceValidationError(
                path,
                "empty_value",
                f"'{field_name}' must not be empty",
                field=field_name,
            )
        )
        return None
    if _utf8_byte_length(value) > max_length:
        errors.append(
            PackChoiceValidationError(
                path,
                "value_too_long",
                f"'{field_name}' exceeds maximum length of {max_length} bytes",
                field=field_name,
            )
        )
        return None
    return value


def _is_canonical_https_repository(value: str) -> bool:
    if not (MIN_REPOSITORY_LENGTH <= len(value) <= MAX_REPOSITORY_LENGTH):
        return False
    if not value.startswith("https://"):
        return False
    if any(
        ord(character) < 0x21
        or ord(character) > 0x7E
        or character in FORBIDDEN_REPOSITORY_CHARS
        for character in value
    ):
        return False

    parsed = urlparse(value)
    if (
        parsed.scheme != "https"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.params
        or parsed.query
        or parsed.fragment
    ):
        return False

    try:
        port = parsed.port
    except ValueError:
        return False

    hostname = parsed.hostname
    if (
        hostname is None
        or len(hostname) == 0
        or hostname.startswith(".")
        or hostname.endswith(".")
        or not all(HOST_LABEL_PATTERN.fullmatch(label) is not None for label in hostname.split("."))
    ):
        return False

    if port is not None and (port == 0 or port == HTTPS_DEFAULT_PORT or port > 65535):
        return False
    expected_netloc = hostname if port is None else f"{hostname}:{port}"
    if parsed.netloc != expected_netloc:
        return False

    repo_path = parsed.path
    if not repo_path.startswith("/") or repo_path.endswith("/") or len(repo_path) <= 1:
        return False
    for segment in repo_path[1:].split("/"):
        if segment in ("", ".", "..") or REPO_PATH_SEGMENT_PATTERN.fullmatch(segment) is None:
            return False
    return True


def _validate_repository_url(
    value: object,
    path: str,
    errors: list[PackChoiceValidationError],
    field_name: str = "repository",
) -> str | None:
    if not isinstance(value, str) or len(value) == 0:
        errors.append(
            PackChoiceValidationError(
                path,
                "invalid_repository",
                f"'{field_name}' must be a non-empty HTTPS URL",
                field=field_name,
            )
        )
        return None
    if any(character.isspace() for character in value):
        errors.append(
            PackChoiceValidationError(
                path,
                "invalid_repository",
                f"'{field_name}' must not contain whitespace",
                field=field_name,
            )
        )
        return None
    if not _is_canonical_https_repository(value):
        errors.append(
            PackChoiceValidationError(
                path,
                "invalid_repository",
                f"'{field_name}' must be a canonical HTTPS Git URL without credentials, query, fragment, default port, or trailing slash",
                field=field_name,
            )
        )
        return None
    return value


def _validate_subdir(
    value: object,
    path: str,
    errors: list[PackChoiceValidationError],
) -> tuple[bool, str | None]:
    if not isinstance(value, str) or len(value) == 0:
        errors.append(
            PackChoiceValidationError(
                path,
                "invalid_subdir",
                "'subdir' must be a non-empty relative POSIX path",
                field="subdir",
            )
        )
        return False, None
    if len(value) > MAX_SUBDIR_LENGTH:
        errors.append(
            PackChoiceValidationError(
                path,
                "invalid_subdir",
                f"'subdir' exceeds maximum length of {MAX_SUBDIR_LENGTH}",
                field="subdir",
            )
        )
        return False, None
    if value == ".":
        return True, None
    if "\\" in value or ":" in value or value.startswith("/") or value.endswith("/"):
        errors.append(
            PackChoiceValidationError(
                path,
                "invalid_subdir",
                "'subdir' must be a relative POSIX path without drive letters or edge slashes",
                field="subdir",
            )
        )
        return False, None
    for segment in value.split("/"):
        if segment in ("", ".", "..") or SUBDIR_SEGMENT_PATTERN.fullmatch(segment) is None:
            errors.append(
                PackChoiceValidationError(
                    path,
                    "invalid_subdir",
                    f"'subdir' contains disallowed path segment {segment!r}",
                    field="subdir",
                )
            )
            return False, None
    return True, value


def _validate_version_field(
    value: object,
    path: str,
    errors: list[PackChoiceValidationError],
    field_name: str = "version",
) -> str | None:
    parsed = parse_strict_stable_version(value)
    if parsed is None:
        errors.append(
            PackChoiceValidationError(
                path,
                "invalid_version",
                f"'{field_name}' must be canonical MAJOR.MINOR.PATCH without ranges, prerelease, or build metadata",
                field=field_name,
            )
        )
        return None
    return parsed.raw


def _validate_sha256(
    value: object,
    path: str,
    errors: list[PackChoiceValidationError],
) -> str | None:
    if not isinstance(value, str) or SHA256_PATTERN.fullmatch(value) is None:
        errors.append(
            PackChoiceValidationError(
                path,
                "invalid_sha256",
                "'sha256' must be a 64-character lowercase hex digest",
                field="sha256",
            )
        )
        return None
    return value


def _validate_mapping_keys(
    raw_mapping: Mapping[str, object],
    required_keys: frozenset[str],
    allowed_keys: frozenset[str],
    path: str,
    errors: list[PackChoiceValidationError],
    *,
    reject_self_claims: bool = True,
    reject_dynamic_choices: bool = True,
) -> bool:
    start_count = len(errors)
    for key in sorted(raw_mapping):
        if reject_self_claims and (
            key in SELF_CLAIM_KEYS
            or (key == "approved_origins" and key not in allowed_keys)
        ):
            errors.append(
                PackChoiceValidationError(
                    path,
                    "self_claimed_authority",
                    f"self-claimed authority or embedded history key '{key}' is forbidden; authority comes only from external reviewed state",
                    field=key,
                )
            )
            continue
        if key in SHADOW_MOD_KEYS and key not in allowed_keys:
            errors.append(
                PackChoiceValidationError(
                    path,
                    "shadow_mods_forbidden",
                    f"shadow mod list key '{key}' is forbidden on pack entries",
                    field=key,
                )
            )
            continue
        if reject_dynamic_choices and key in DYNAMIC_CHOICE_KEYS:
            errors.append(
                PackChoiceValidationError(
                    path,
                    "dynamic_choice_forbidden",
                    f"dynamic or unenumerated selection key '{key}' is forbidden; declare explicit bounded choices instead",
                    field=key,
                )
            )
            continue
        if key not in allowed_keys:
            errors.append(
                PackChoiceValidationError(
                    path,
                    "unknown_key",
                    f"unexpected key '{key}'",
                    field=key,
                )
            )

    for key in sorted(required_keys):
        if key not in raw_mapping:
            errors.append(
                PackChoiceValidationError(
                    path,
                    "missing_key",
                    f"missing required key '{key}'",
                    field=key,
                )
            )
    return len(errors) == start_count


def _extract_string_mapping(
    raw_object: object,
    path: str,
    errors: list[PackChoiceValidationError],
    label: str,
) -> dict[str, object] | None:
    if not isinstance(raw_object, Mapping):
        errors.append(
            PackChoiceValidationError(
                path,
                "invalid_type",
                f"{label} must be a JSON object",
            )
        )
        return None
    mapped: dict[str, object] = {}
    for key, value in raw_object.items():
        if not isinstance(key, str):
            errors.append(
                PackChoiceValidationError(
                    path,
                    "invalid_type",
                    f"{label} keys must be strings",
                )
            )
            return None
        mapped[key] = value
    return mapped


def _parse_origin(
    raw_origin: object,
    path: str,
    errors: list[PackChoiceValidationError],
) -> ReviewedOrigin | None:
    origin_map = _extract_string_mapping(
        raw_origin, f"{path}.reviewed_origin", errors, "'reviewed_origin'"
    )
    if origin_map is None:
        return None
    if not _validate_mapping_keys(
        origin_map,
        ORIGIN_REQUIRED_KEYS,
        ORIGIN_ALLOWED_KEYS,
        f"{path}.reviewed_origin",
        errors,
    ):
        return None

    repository = _validate_repository_url(
        origin_map["repository"], f"{path}.reviewed_origin", errors
    )
    commit_value = origin_map["commit"]
    commit: str | None = None
    if not isinstance(commit_value, str) or COMMIT_SHA_PATTERN.fullmatch(commit_value) is None:
        errors.append(
            PackChoiceValidationError(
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
        subdir_valid, subdir = _validate_subdir(
            origin_map["subdir"], f"{path}.reviewed_origin", errors
        )
        if not subdir_valid:
            return None

    if repository is None or commit is None:
        return None
    return ReviewedOrigin(repository=repository, commit=commit, subdir=subdir)


def _parse_flat_settings(
    raw_settings: object,
    field_name: str,
    path: str,
    errors: list[PackChoiceValidationError],
) -> tuple[tuple[str, PresetValue], ...] | None:
    if not isinstance(raw_settings, Mapping):
        code = (
            "dynamic_choice_forbidden"
            if isinstance(raw_settings, list)
            else "invalid_settings"
        )
        errors.append(
            PackChoiceValidationError(
                path,
                code,
                f"'{field_name}' must be a flat object mapping setting keys to scalar values",
                field=field_name,
            )
        )
        return None

    if len(raw_settings) > MAX_PRESETS:
        errors.append(
            PackChoiceValidationError(
                path,
                "too_many_settings",
                f"'{field_name}' may contain at most {MAX_PRESETS} entries",
                field=field_name,
            )
        )
        return None

    start_count = len(errors)
    parsed_items: list[tuple[str, PresetValue]] = []
    settings_path = f"{path}.{field_name}"

    for raw_key, raw_value in sorted(raw_settings.items(), key=lambda pair: str(pair[0])):
        if not isinstance(raw_key, str):
            errors.append(
                PackChoiceValidationError(
                    settings_path,
                    "invalid_setting_key",
                    "setting keys must be strings",
                    field=field_name,
                )
            )
            continue
        if raw_key in CANDIDATE_AUTHORITY_KEYS:
            errors.append(
                PackChoiceValidationError(
                    settings_path,
                    "self_claimed_authority",
                    f"setting key '{raw_key}' cannot self-claim authority",
                    field=raw_key,
                )
            )
            continue
        if raw_key in DYNAMIC_CHOICE_KEYS:
            errors.append(
                PackChoiceValidationError(
                    settings_path,
                    "dynamic_choice_forbidden",
                    f"setting key '{raw_key}' cannot encode dynamic choices",
                    field=raw_key,
                )
            )
            continue
        if (
            len(raw_key) > MAX_PRESET_KEY_LENGTH
            or PRESET_KEY_PATTERN.fullmatch(raw_key) is None
        ):
            errors.append(
                PackChoiceValidationError(
                    settings_path,
                    "invalid_setting_key",
                    f"setting key {raw_key!r} is not a valid flat setting identifier",
                    field=raw_key,
                )
            )
            continue

        if isinstance(raw_value, (Mapping, list, tuple, set)):
            errors.append(
                PackChoiceValidationError(
                    settings_path,
                    "nested_setting_forbidden",
                    f"setting '{raw_key}' must be a flat scalar value, not a nested container",
                    field=raw_key,
                )
            )
            continue

        if isinstance(raw_value, bool):
            parsed_items.append((raw_key, raw_value))
            continue
        if _is_strict_int(raw_value):
            assert isinstance(raw_value, int)
            if raw_value < MIN_INT64 or raw_value > MAX_INT64:
                errors.append(
                    PackChoiceValidationError(
                        settings_path,
                        "invalid_setting_value",
                        f"setting '{raw_key}' integer value must fit in signed 64-bit range",
                        field=raw_key,
                    )
                )
                continue
            parsed_items.append((raw_key, raw_value))
            continue
        if isinstance(raw_value, str):
            if (
                _contains_ascii_control(raw_value)
                or len(raw_value.strip()) == 0
                or _utf8_byte_length(raw_value) > MAX_PRESET_VALUE_LENGTH
            ):
                errors.append(
                    PackChoiceValidationError(
                        settings_path,
                        "invalid_setting_value",
                        f"setting '{raw_key}' string value must be non-empty, control-free, and <= {MAX_PRESET_VALUE_LENGTH} bytes",
                        field=raw_key,
                    )
                )
                continue
            parsed_items.append((raw_key, raw_value))
            continue

        errors.append(
            PackChoiceValidationError(
                settings_path,
                "invalid_setting_value",
                f"setting '{raw_key}' must be a boolean, integer, or string",
                field=raw_key,
            )
        )

    if len(errors) != start_count:
        return None
    return tuple(parsed_items)


def _parse_authors(
    raw_authors: object,
    path: str,
    errors: list[PackChoiceValidationError],
) -> tuple[str, ...] | None:
    if not isinstance(raw_authors, list) or len(raw_authors) == 0:
        errors.append(
            PackChoiceValidationError(
                path,
                "invalid_authors",
                "'authors' must be a non-empty array of strings",
                field="authors",
            )
        )
        return None
    if len(raw_authors) > MAX_AUTHORS:
        errors.append(
            PackChoiceValidationError(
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
            or _contains_ascii_control(item)
            or len(item.strip()) == 0
            or _utf8_byte_length(item) > MAX_AUTHOR_LENGTH
        ):
            errors.append(
                PackChoiceValidationError(
                    path,
                    "invalid_authors",
                    f"'authors' entry {item!r} must be a non-empty control-free string (<= {MAX_AUTHOR_LENGTH} bytes)",
                    field="authors",
                )
            )
            continue
        if item in seen:
            errors.append(
                PackChoiceValidationError(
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


def _parse_slug_list(
    raw_list: object,
    field_name: str,
    max_items: int,
    path: str,
    errors: list[PackChoiceValidationError],
) -> tuple[str, ...] | None:
    if not isinstance(raw_list, list):
        errors.append(
            PackChoiceValidationError(
                path,
                "invalid_type",
                f"'{field_name}' must be an array of slugs",
                field=field_name,
            )
        )
        return None
    if len(raw_list) > max_items:
        errors.append(
            PackChoiceValidationError(
                path,
                "too_many_items",
                f"'{field_name}' may contain at most {max_items} entries",
                field=field_name,
            )
        )
        return None

    seen: set[str] = set()
    items: list[str] = []
    start_count = len(errors)
    for raw_item in raw_list:
        slug = _validate_slug(raw_item, field_name, path, errors)
        if slug is None:
            continue
        if slug in seen:
            errors.append(
                PackChoiceValidationError(
                    path,
                    "duplicate_entry",
                    f"'{field_name}' contains duplicate entry {slug!r}",
                    field=field_name,
                )
            )
            continue
        seen.add(slug)
        items.append(slug)
    if len(errors) != start_count:
        return None
    return tuple(items)


def _format_profile_setting_value(value: PresetValue) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    return value


def _validate_projected_setting_entry(
    projected_key: object,
    value: object,
    *,
    field_path: str,
    scope_label: str,
    path: str,
    combination: str | None,
    root_ref: str | None,
    seen_projected_keys: dict[str, str],
    errors: list[PackChoiceValidationError],
) -> int:
    key_label = projected_key if isinstance(projected_key, str) else repr(projected_key)
    key_refs = (
        (root_ref, f"setting:{key_label}")
        if root_ref is not None
        else (f"setting:{key_label}",)
    )

    if (
        not isinstance(projected_key, str)
        or len(projected_key) == 0
        or PROFILE_LOCK_SETTING_KEY_PATTERN.fullmatch(projected_key) is None
    ):
        errors.append(
            PackChoiceValidationError(
                path,
                "invalid_setting_key",
                f"projected profile setting key {projected_key!r} must be non-empty ASCII [A-Za-z0-9._:-]",
                field=field_path,
                combination=combination,
                blocking_refs=key_refs,
            )
        )
    else:
        if projected_key.startswith(RESERVED_PROFILE_SETTING_PREFIX):
            errors.append(
                PackChoiceValidationError(
                    path,
                    "reserved_setting_key",
                    f"projected profile setting key '{projected_key}' collides with reserved "
                    f"'{RESERVED_PROFILE_SETTING_PREFIX}*' profile provenance keys",
                    field=field_path,
                    combination=combination,
                    blocking_refs=key_refs,
                )
            )
        key_bytes = _utf8_byte_length(projected_key)
        if key_bytes > PROFILE_LOCK_MAX_SETTING_KEY_BYTES:
            errors.append(
                PackChoiceValidationError(
                    path,
                    "projected_setting_key_too_long",
                    f"projected {scope_label} '{projected_key}' ({key_bytes} bytes) exceeds "
                    f"profile lock limit of {PROFILE_LOCK_MAX_SETTING_KEY_BYTES} bytes",
                    field=field_path,
                    combination=combination,
                    blocking_refs=key_refs,
                )
            )

    if isinstance(value, bool):
        formatted_value: str | None = _format_profile_setting_value(value)
    elif _is_strict_int(value):
        assert isinstance(value, int)
        if value < MIN_INT64 or value > MAX_INT64:
            errors.append(
                PackChoiceValidationError(
                    path,
                    "invalid_setting_value",
                    f"projected profile setting '{key_label}' integer value must fit in signed 64-bit range",
                    field=field_path,
                    combination=combination,
                    blocking_refs=key_refs,
                )
            )
            formatted_value = None
        else:
            formatted_value = _format_profile_setting_value(value)
    elif isinstance(value, str):
        formatted_value = value
    else:
        errors.append(
            PackChoiceValidationError(
                path,
                "invalid_setting_value",
                f"projected profile setting '{key_label}' must be a boolean, integer, or string",
                field=field_path,
                combination=combination,
                blocking_refs=key_refs,
            )
        )
        formatted_value = None

    if formatted_value is not None and (
        _contains_ascii_control(formatted_value)
        or _utf8_byte_length(formatted_value) > PROFILE_LOCK_MAX_SETTING_VALUE_BYTES
    ):
        errors.append(
            PackChoiceValidationError(
                path,
                "invalid_setting_value",
                f"projected profile setting '{key_label}' value exceeds "
                f"{PROFILE_LOCK_MAX_SETTING_VALUE_BYTES} bytes or contains ASCII control characters",
                field=field_path,
                combination=combination,
                blocking_refs=key_refs,
            )
        )

    if isinstance(projected_key, str):
        existing_source = seen_projected_keys.get(projected_key)
        if existing_source is not None:
            errors.append(
                PackChoiceValidationError(
                    path,
                    "conflicting_projected_setting",
                    f"projected profile setting key '{projected_key}' at '{field_path}' "
                    f"collides with '{existing_source}'",
                    field=field_path,
                    combination=combination,
                    blocking_refs=key_refs,
                )
            )
            return 0
        seen_projected_keys[projected_key] = field_path
    return 1


def _validate_projected_profile_settings(
    top_level_settings: Sequence[tuple[str, PresetValue]],
    nested_settings: Sequence[tuple[str, Sequence[tuple[str, PresetValue]]]],
    *,
    path: str,
    combination: str | None,
    root_ref: str | None,
    errors: list[PackChoiceValidationError],
) -> None:
    """Enforce per-selection profile lock custom_settings projection limits.

    Mirrors flat_pack_selection.cpp (pack_id + ':' + key), installed_profile_lock.hpp
    (64-byte key, 256-byte value, 128 total custom settings), and launcher
    profile_pack_prelaunch.cpp (reserved profile.* namespace + 1 profile.kind=official entry,
    leaving 127 effective pack settings per selection). Empty nested groups emit 0 entries.
    """
    seen_projected_keys: dict[str, str] = {}
    projected_count = 0

    for setting_key, setting_value in top_level_settings:
        projected_count += _validate_projected_setting_entry(
            setting_key,
            setting_value,
            field_path=f"settings.{setting_key}",
            scope_label="profile setting key",
            path=path,
            combination=combination,
            root_ref=root_ref,
            seen_projected_keys=seen_projected_keys,
            errors=errors,
        )

    seen_nested_groups: set[str] = set()
    for sub_pack_id, sub_settings in nested_settings:
        if isinstance(sub_pack_id, str):
            if sub_pack_id in seen_nested_groups:
                group_refs = (
                    (root_ref, f"nested_settings:{sub_pack_id}")
                    if root_ref is not None
                    else (f"nested_settings:{sub_pack_id}",)
                )
                errors.append(
                    PackChoiceValidationError(
                        path,
                        "conflicting_projected_setting",
                        f"duplicate nested_settings group for '{sub_pack_id}'",
                        field=f"nested_settings.{sub_pack_id}",
                        combination=combination,
                        blocking_refs=group_refs,
                    )
                )
            seen_nested_groups.add(sub_pack_id)

        for setting_key, setting_value in sub_settings:
            field_path = f"nested_settings.{sub_pack_id}.{setting_key}"
            if (
                not isinstance(sub_pack_id, str)
                or len(sub_pack_id) == 0
                or not isinstance(setting_key, str)
                or len(setting_key) == 0
            ):
                bad_refs = (
                    (root_ref, f"nested_settings:{sub_pack_id}")
                    if root_ref is not None
                    else (f"nested_settings:{sub_pack_id}",)
                )
                errors.append(
                    PackChoiceValidationError(
                        path,
                        "invalid_setting_key",
                        f"nested profile setting in group {sub_pack_id!r} requires non-empty pack_id and setting key",
                        field=field_path,
                        combination=combination,
                        blocking_refs=bad_refs,
                    )
                )
                continue

            qualified_key = f"{sub_pack_id}:{setting_key}"
            projected_count += _validate_projected_setting_entry(
                qualified_key,
                setting_value,
                field_path=field_path,
                scope_label="nested profile setting key",
                path=path,
                combination=combination,
                root_ref=root_ref,
                seen_projected_keys=seen_projected_keys,
                errors=errors,
            )

    if projected_count > MAX_EFFECTIVE_PROFILE_CUSTOM_SETTINGS:
        errors.append(
            PackChoiceValidationError(
                path,
                "too_many_projected_settings",
                f"projected profile custom settings count ({projected_count}, plus "
                f"{OFFICIAL_PROFILE_RESERVED_PROVENANCE_SETTINGS} reserved 'profile.kind' entry = "
                f"{projected_count + OFFICIAL_PROFILE_RESERVED_PROVENANCE_SETTINGS}) exceeds "
                f"profile lock limit of {PROFILE_LOCK_MAX_CUSTOM_SETTINGS} "
                f"(at most {MAX_EFFECTIVE_PROFILE_CUSTOM_SETTINGS} pack settings per selection)",
                field="settings",
                combination=combination,
                blocking_refs=(root_ref,) if root_ref is not None else (),
            )
        )


def _merge_effective_choice_settings(
    pack_presets: Sequence[tuple[str, PresetValue]],
    choice_settings: Sequence[tuple[str, PresetValue]],
    *,
    pack_path: str,
    combination: str,
    root_ref: str,
    errors: list[PackChoiceValidationError],
) -> tuple[tuple[str, PresetValue], ...]:
    merged: dict[str, PresetValue] = {}
    seen_preset_keys: set[str] = set()
    for preset_key, preset_value in pack_presets:
        if preset_key in seen_preset_keys:
            errors.append(
                PackChoiceValidationError(
                    pack_path,
                    "conflicting_projected_setting",
                    f"duplicate top-level preset setting key '{preset_key}'",
                    field=f"settings.{preset_key}",
                    combination=combination,
                    blocking_refs=(root_ref, f"setting:{preset_key}"),
                )
            )
            continue
        seen_preset_keys.add(preset_key)
        merged[preset_key] = preset_value

    seen_choice_keys: set[str] = set()
    for setting_key, setting_value in choice_settings:
        if setting_key in seen_choice_keys:
            errors.append(
                PackChoiceValidationError(
                    pack_path,
                    "conflicting_projected_setting",
                    f"duplicate choice setting key '{setting_key}'",
                    field=f"settings.{setting_key}",
                    combination=combination,
                    blocking_refs=(root_ref, f"setting:{setting_key}"),
                )
            )
            continue
        seen_choice_keys.add(setting_key)
        merged[setting_key] = setting_value

    return tuple(sorted(merged.items()))


def _parse_allowed_settings(
    raw_allowed: object,
    path: str,
    errors: list[PackChoiceValidationError],
) -> tuple[str, ...] | None:
    if not isinstance(raw_allowed, list):
        errors.append(
            PackChoiceValidationError(
                path,
                "invalid_type",
                "'allowed_settings' must be an array of setting keys",
                field="allowed_settings",
            )
        )
        return None
    if len(raw_allowed) > MAX_ALLOWED_SETTINGS:
        errors.append(
            PackChoiceValidationError(
                path,
                "too_many_settings",
                f"'allowed_settings' may contain at most {MAX_ALLOWED_SETTINGS} keys",
                field="allowed_settings",
            )
        )
        return None

    seen: set[str] = set()
    keys: list[str] = []
    start_count = len(errors)
    for raw_key in raw_allowed:
        if isinstance(raw_key, str) and raw_key in CANDIDATE_AUTHORITY_KEYS:
            errors.append(
                PackChoiceValidationError(
                    path,
                    "self_claimed_authority",
                    f"'allowed_settings' key '{raw_key}' cannot self-claim authority",
                    field="allowed_settings",
                )
            )
            continue
        if isinstance(raw_key, str) and raw_key in DYNAMIC_CHOICE_KEYS:
            errors.append(
                PackChoiceValidationError(
                    path,
                    "dynamic_choice_forbidden",
                    f"'allowed_settings' key '{raw_key}' cannot encode dynamic choices",
                    field="allowed_settings",
                )
            )
            continue
        if isinstance(raw_key, str) and raw_key.startswith(RESERVED_PROFILE_SETTING_PREFIX):
            errors.append(
                PackChoiceValidationError(
                    path,
                    "reserved_setting_key",
                    f"'allowed_settings' key '{raw_key}' collides with reserved "
                    f"'{RESERVED_PROFILE_SETTING_PREFIX}*' profile provenance keys",
                    field="allowed_settings",
                )
            )
            continue
        if (
            not isinstance(raw_key, str)
            or len(raw_key) > MAX_PRESET_KEY_LENGTH
            or PRESET_KEY_PATTERN.fullmatch(raw_key) is None
        ):
            errors.append(
                PackChoiceValidationError(
                    path,
                    "invalid_setting_key",
                    f"'allowed_settings' key {raw_key!r} is not a valid setting identifier",
                    field="allowed_settings",
                )
            )
            continue
        if raw_key in seen:
            errors.append(
                PackChoiceValidationError(
                    path,
                    "duplicate_entry",
                    f"'allowed_settings' contains duplicate key {raw_key!r}",
                    field="allowed_settings",
                )
            )
            continue
        seen.add(raw_key)
        keys.append(raw_key)
    if len(errors) != start_count:
        return None
    return tuple(sorted(keys))


def _parse_mutually_exclusive_groups(
    raw_groups: object,
    path: str,
    errors: list[PackChoiceValidationError],
) -> tuple[tuple[str, ...], ...] | None:
    if not isinstance(raw_groups, list):
        errors.append(
            PackChoiceValidationError(
                path,
                "invalid_type",
                "'mutually_exclusive' must be an array of ID groups",
                field="mutually_exclusive",
            )
        )
        return None
    if len(raw_groups) > MAX_MUTUALLY_EXCLUSIVE_GROUPS:
        errors.append(
            PackChoiceValidationError(
                path,
                "too_many_items",
                f"'mutually_exclusive' may contain at most {MAX_MUTUALLY_EXCLUSIVE_GROUPS} groups",
                field="mutually_exclusive",
            )
        )
        return None

    groups: list[tuple[str, ...]] = []
    start_count = len(errors)
    for index, raw_group in enumerate(raw_groups):
        group_path = f"{path}.mutually_exclusive[{index}]"
        parsed_group = _parse_slug_list(
            raw_group,
            "mutually_exclusive",
            MAX_MUTUALLY_EXCLUSIVE_GROUP_SIZE,
            group_path,
            errors,
        )
        if parsed_group is None:
            continue
        if len(parsed_group) < 2:
            errors.append(
                PackChoiceValidationError(
                    group_path,
                    "invalid_mutually_exclusive",
                    "each 'mutually_exclusive' group must list at least 2 distinct IDs",
                    field="mutually_exclusive",
                )
            )
            continue
        groups.append(parsed_group)
    if len(errors) != start_count:
        return None
    return tuple(groups)


def _parse_member_entry(
    raw_member: object,
    path: str,
    errors: list[PackChoiceValidationError],
) -> PackMemberEntry | None:
    if isinstance(raw_member, list):
        errors.append(
            PackChoiceValidationError(
                path,
                "dynamic_choice_forbidden",
                "member entry cannot be an inline choice list; declare explicit top-level 'choices'",
                field="members",
            )
        )
        return None
    member_map = _extract_string_mapping(raw_member, path, errors, "pack member entry")
    if member_map is None:
        return None

    member_kind = member_map.get("kind", ENTITY_KIND_MOD)
    if member_kind == ENTITY_KIND_PACK:
        return _parse_nested_pack_pin(member_map, path, errors)
    if member_kind != ENTITY_KIND_MOD:
        errors.append(
            PackChoiceValidationError(
                path,
                "invalid_kind",
                f"member 'kind' must be {ENTITY_KIND_MOD!r} or {ENTITY_KIND_PACK!r}",
                field="kind",
            )
        )
        return None
    return _parse_mod_pin(member_map, path, errors)


def _parse_mod_pin(
    member_map: Mapping[str, object],
    path: str,
    errors: list[PackChoiceValidationError],
) -> PackMemberPin | None:
    start_count = len(errors)
    _validate_mapping_keys(
        member_map, MOD_PIN_REQUIRED_KEYS, MOD_PIN_ALLOWED_KEYS, path, errors
    )
    member_id = (
        _validate_slug(member_map.get("id"), "id", path, errors)
        if "id" in member_map
        else None
    )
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
    if (
        len(errors) != start_count
        or member_id is None
        or version is None
        or origin is None
        or sha256 is None
    ):
        return None
    return PackMemberPin(
        member_id=member_id,
        version=version,
        reviewed_origin=origin,
        sha256=sha256,
    )


def _parse_nested_pack_pin(
    member_map: Mapping[str, object],
    path: str,
    errors: list[PackChoiceValidationError],
) -> NestedPackPin | None:
    start_count = len(errors)
    _validate_mapping_keys(
        member_map,
        NESTED_PACK_PIN_REQUIRED_KEYS,
        NESTED_PACK_PIN_ALLOWED_KEYS,
        path,
        errors,
    )
    nested_id = (
        _validate_slug(member_map.get("id"), "id", path, errors)
        if "id" in member_map
        else None
    )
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
    choice_id: str | None = None
    if "choice" in member_map:
        choice_id = _validate_slug(member_map["choice"], "choice", path, errors)

    if (
        len(errors) != start_count
        or nested_id is None
        or version is None
        or origin is None
    ):
        return None
    return NestedPackPin(
        pack_id=nested_id,
        version=version,
        reviewed_origin=origin,
        choice_id=choice_id,
    )


def _parse_member_list(
    raw_members: object,
    path: str,
    errors: list[PackChoiceValidationError],
    *,
    allow_empty: bool,
) -> tuple[PackMemberEntry, ...] | None:
    if not isinstance(raw_members, list):
        errors.append(
            PackChoiceValidationError(
                path,
                "invalid_members",
                "'members' must be an ordered array of pinned mod or nested pack references",
                field="members",
            )
        )
        return None
    if not allow_empty and len(raw_members) == 0:
        errors.append(
            PackChoiceValidationError(
                path,
                "invalid_members",
                "'members' must be a non-empty ordered array",
                field="members",
            )
        )
        return None
    if len(raw_members) > MAX_PACK_MEMBERS:
        errors.append(
            PackChoiceValidationError(
                path,
                "too_many_members",
                f"'members' may contain at most {MAX_PACK_MEMBERS} pins",
                field="members",
            )
        )
        return None

    parsed: list[PackMemberEntry] = []
    start_count = len(errors)
    for index, raw_member in enumerate(raw_members):
        entry = _parse_member_entry(raw_member, f"{path}.members[{index}]", errors)
        if entry is not None:
            parsed.append(entry)
    if len(errors) != start_count:
        return None
    return tuple(parsed)


def _parse_choice_definition(
    raw_choice: object,
    path: str,
    errors: list[PackChoiceValidationError],
) -> PackChoiceDefinition | None:
    choice_map = _extract_string_mapping(raw_choice, path, errors, "choice entry")
    if choice_map is None:
        return None

    start_count = len(errors)
    _validate_mapping_keys(
        choice_map, CHOICE_REQUIRED_KEYS, CHOICE_ALLOWED_KEYS, path, errors
    )

    choice_id = (
        _validate_slug(choice_map.get("id"), "id", path, errors)
        if "id" in choice_map
        else None
    )
    label: str | None = None
    if "label" in choice_map:
        label = _validate_non_empty_text(
            choice_map["label"], "label", MAX_CHOICE_LABEL_LENGTH, path, errors
        )

    members: tuple[PackMemberEntry, ...] = ()
    if "members" in choice_map:
        parsed_members = _parse_member_list(
            choice_map["members"], path, errors, allow_empty=True
        )
        if parsed_members is not None:
            members = parsed_members

    settings: tuple[tuple[str, PresetValue], ...] = ()
    if "settings" in choice_map:
        parsed_settings = _parse_flat_settings(
            choice_map["settings"], "settings", path, errors
        )
        if parsed_settings is not None:
            settings = parsed_settings

    excludes: tuple[str, ...] = ()
    if "excludes" in choice_map:
        parsed_excludes = _parse_slug_list(
            choice_map["excludes"], "excludes", MAX_EXCLUSIONS, path, errors
        )
        if parsed_excludes is not None:
            excludes = parsed_excludes

    if len(errors) != start_count or choice_id is None:
        return None
    return PackChoiceDefinition(
        choice_id=choice_id,
        label=label,
        members=members,
        settings=settings,
        excludes=excludes,
    )


def _parse_nested_pack(
    raw_pack: object,
    path: str,
    errors: list[PackChoiceValidationError],
) -> NestedPackDefinition | None:
    if isinstance(raw_pack, NestedPackDefinition):
        return raw_pack

    pack_map = _extract_string_mapping(raw_pack, path, errors, "pack entry")
    if pack_map is None:
        return None

    start_count = len(errors)
    _validate_mapping_keys(
        pack_map, PACK_REQUIRED_KEYS, PACK_ALLOWED_KEYS, path, errors
    )

    if "kind" in pack_map and pack_map["kind"] != ENTITY_KIND_PACK:
        errors.append(
            PackChoiceValidationError(
                path,
                "invalid_kind",
                f"pack 'kind' must be {ENTITY_KIND_PACK!r}",
                field="kind",
            )
        )

    pack_id = (
        _validate_slug(pack_map.get("id"), "id", path, errors)
        if "id" in pack_map
        else None
    )
    version = (
        _validate_version_field(pack_map.get("version"), path, errors)
        if "version" in pack_map
        else None
    )
    name = (
        _validate_non_empty_text(
            pack_map.get("name"), "name", MAX_NAME_LENGTH, path, errors
        )
        if "name" in pack_map
        else None
    )
    origin = (
        _parse_origin(pack_map.get("reviewed_origin"), path, errors)
        if "reviewed_origin" in pack_map
        else None
    )
    presets = (
        _parse_flat_settings(pack_map.get("presets"), "presets", path, errors)
        if "presets" in pack_map
        else None
    )

    has_explicit_choices = "choices" in pack_map
    members = (
        _parse_member_list(
            pack_map.get("members"),
            path,
            errors,
            allow_empty=has_explicit_choices,
        )
        if "members" in pack_map
        else None
    )

    description: str | None = None
    if "description" in pack_map:
        description = _validate_non_empty_text(
            pack_map["description"], "description", MAX_DESCRIPTION_LENGTH, path, errors
        )

    authors: tuple[str, ...] = ()
    if "authors" in pack_map:
        parsed_authors = _parse_authors(pack_map["authors"], path, errors)
        if parsed_authors is not None:
            authors = parsed_authors

    excludes: tuple[str, ...] = ()
    if "excludes" in pack_map:
        parsed_excludes = _parse_slug_list(
            pack_map["excludes"], "excludes", MAX_EXCLUSIONS, path, errors
        )
        if parsed_excludes is not None:
            excludes = parsed_excludes

    mutually_exclusive: tuple[tuple[str, ...], ...] = ()
    if "mutually_exclusive" in pack_map:
        parsed_groups = _parse_mutually_exclusive_groups(
            pack_map["mutually_exclusive"], path, errors
        )
        if parsed_groups is not None:
            mutually_exclusive = parsed_groups

    allowed_settings: tuple[str, ...] | None = None
    if "allowed_settings" in pack_map:
        allowed_settings = _parse_allowed_settings(
            pack_map["allowed_settings"], path, errors
        )

    default_choice: str | None = None
    if "default_choice" in pack_map:
        default_choice = _validate_slug(
            pack_map["default_choice"], "default_choice", path, errors
        )

    choices: list[PackChoiceDefinition] = []
    if has_explicit_choices:
        raw_choices = pack_map["choices"]
        if not isinstance(raw_choices, list) or len(raw_choices) == 0:
            errors.append(
                PackChoiceValidationError(
                    path,
                    "invalid_choices",
                    "'choices' must be a non-empty array of explicit choice definitions",
                    field="choices",
                )
            )
        elif len(raw_choices) > MAX_CHOICES_PER_PACK:
            errors.append(
                PackChoiceValidationError(
                    path,
                    "too_many_choices",
                    f"'choices' may declare at most {MAX_CHOICES_PER_PACK} combinations",
                    field="choices",
                )
            )
        else:
            seen_choice_ids: set[str] = set()
            for index, raw_choice in enumerate(raw_choices):
                choice_def = _parse_choice_definition(
                    raw_choice, f"{path}.choices[{index}]", errors
                )
                if choice_def is None:
                    continue
                if choice_def.choice_id in seen_choice_ids:
                    errors.append(
                        PackChoiceValidationError(
                            f"{path}.choices[{index}]",
                            "duplicate_choice",
                            f"duplicate choice '{choice_def.choice_id}' in pack",
                            field="id",
                        )
                    )
                    continue
                seen_choice_ids.add(choice_def.choice_id)
                choices.append(choice_def)

        if "default_choice" not in pack_map:
            errors.append(
                PackChoiceValidationError(
                    path,
                    "invalid_default_choice",
                    "'default_choice' is required whenever 'choices' is declared",
                    field="default_choice",
                )
            )
        elif default_choice is not None and not any(
            choice.choice_id == default_choice for choice in choices
        ):
            combination = (
                f"{pack_id}@{version}#{default_choice}"
                if pack_id is not None and version is not None
                else None
            )
            errors.append(
                PackChoiceValidationError(
                    path,
                    "invalid_default_choice",
                    f"default_choice {default_choice!r} does not match any advertised choice",
                    field="default_choice",
                    combination=combination,
                    blocking_refs=(default_choice,),
                )
            )
    else:
        if default_choice is None:
            default_choice = DEFAULT_IMPLICIT_CHOICE_ID
        elif default_choice != DEFAULT_IMPLICIT_CHOICE_ID:
            errors.append(
                PackChoiceValidationError(
                    path,
                    "invalid_default_choice",
                    f"default_choice {default_choice!r} requires explicit 'choices' declaration",
                    field="default_choice",
                    blocking_refs=(default_choice,),
                )
            )
        choices.append(PackChoiceDefinition(choice_id=DEFAULT_IMPLICIT_CHOICE_ID))

    if presets is not None and allowed_settings is not None:
        allowed_set = set(allowed_settings)
        for setting_key, _ in presets:
            if setting_key not in allowed_set:
                errors.append(
                    PackChoiceValidationError(
                        f"{path}.presets",
                        "unknown_setting",
                        f"preset setting '{setting_key}' is not declared in 'allowed_settings'",
                        field=setting_key,
                        blocking_refs=(setting_key,),
                    )
                )

    if presets is not None:
        preset_map = dict(presets)
        allowed_keys_set = (
            set(allowed_settings) if allowed_settings is not None else set(preset_map)
        )
        for choice_def in choices:
            combination = (
                f"{pack_id}@{version}#{choice_def.choice_id}"
                if pack_id is not None and version is not None
                else None
            )
            for setting_key, setting_value in choice_def.settings:
                if setting_key not in preset_map or setting_key not in allowed_keys_set:
                    errors.append(
                        PackChoiceValidationError(
                            f"{path}.choices.{choice_def.choice_id}.settings",
                            "unknown_setting",
                            f"choice '{choice_def.choice_id}' sets undeclared setting '{setting_key}'",
                            field=setting_key,
                            combination=combination,
                            blocking_refs=(setting_key,),
                        )
                    )
                    continue
                default_value = preset_map[setting_key]
                if type(setting_value) is not type(default_value):
                    errors.append(
                        PackChoiceValidationError(
                            f"{path}.choices.{choice_def.choice_id}.settings",
                            "invalid_setting_value",
                            f"choice '{choice_def.choice_id}' setting '{setting_key}' type {type(setting_value).__name__} "
                            f"does not match declared preset type {type(default_value).__name__}",
                            field=setting_key,
                            combination=combination,
                            blocking_refs=(setting_key,),
                        )
                    )

    if (
        len(errors) != start_count
        or pack_id is None
        or version is None
        or name is None
        or origin is None
        or members is None
        or presets is None
        or default_choice is None
    ):
        return None

    sorted_choices = tuple(sorted(choices, key=lambda choice: choice.choice_id))
    return NestedPackDefinition(
        pack_id=pack_id,
        version=version,
        name=name,
        reviewed_origin=origin,
        members=members,
        presets=presets,
        default_choice=default_choice,
        choices=sorted_choices,
        excludes=excludes,
        mutually_exclusive=mutually_exclusive,
        allowed_settings=allowed_settings,
        description=description,
        authors=authors,
    )


def _validate_reviewed_mod_instance(
    mod: ReviewedModRelease,
    path: str,
    errors: list[PackChoiceValidationError],
) -> ReviewedModRelease | None:
    start_count = len(errors)
    mod_id = _validate_slug(mod.mod_id, "id", path, errors)
    version = _validate_version_field(mod.version, path, errors)
    name = _validate_non_empty_text(mod.name, "name", MAX_NAME_LENGTH, path, errors)
    repository = _validate_repository_url(
        mod.reviewed_origin.repository, f"{path}.reviewed_origin", errors
    )
    if (
        not isinstance(mod.reviewed_origin.commit, str)
        or COMMIT_SHA_PATTERN.fullmatch(mod.reviewed_origin.commit) is None
    ):
        errors.append(
            PackChoiceValidationError(
                f"{path}.reviewed_origin",
                "invalid_commit",
                "'commit' must be a pinned 40-character lowercase hex Git SHA",
                field="commit",
            )
        )
    subdir: str | None = None
    if mod.reviewed_origin.subdir is not None:
        subdir_valid, subdir = _validate_subdir(
            mod.reviewed_origin.subdir, f"{path}.reviewed_origin", errors
        )
        if not subdir_valid:
            subdir = None
    sha256 = _validate_sha256(mod.sha256, path, errors)

    combined_raw_requires: list[object] = list(mod.requires)
    for target_id, raw_range in mod.ranged_requires:
        combined_raw_requires.append({"id": target_id, "range": raw_range})
    parsed_requires = _parse_v2_release_requires(combined_raw_requires, mod_id, path, errors)
    validated_features, features_invalid = _validate_v2_required_features(
        list(mod.required_features), path, errors
    )

    if (
        len(errors) != start_count
        or mod_id is None
        or version is None
        or name is None
        or repository is None
        or sha256 is None
        or parsed_requires is None
        or validated_features is None
        or features_invalid
    ):
        return None
    bare_requires, ranged_requires = parsed_requires
    if (
        subdir != mod.reviewed_origin.subdir
        or bare_requires != mod.requires
        or ranged_requires != mod.ranged_requires
        or validated_features != mod.required_features
    ):
        return ReviewedModRelease(
            mod_id=mod_id,
            version=version,
            name=name,
            reviewed_origin=ReviewedOrigin(
                repository=repository,
                commit=mod.reviewed_origin.commit,
                subdir=subdir,
            ),
            sha256=sha256,
            requires=bare_requires,
            ranged_requires=ranged_requires,
            required_features=validated_features,
        )
    return mod


def _parse_reviewed_mod(
    raw_mod: ReviewedModRelease | HubManifest | Mapping[str, object],
    path: str,
    errors: list[PackChoiceValidationError],
) -> ReviewedModRelease | None:
    if isinstance(raw_mod, HubManifest):
        try:
            converted = ReviewedModRelease.from_hub_manifest(raw_mod)
        except ValueError as error:
            errors.append(
                PackChoiceValidationError(
                    path, "invalid_version", str(error), field="version"
                )
            )
            return None
        return _validate_reviewed_mod_instance(converted, path, errors)

    if isinstance(raw_mod, ReviewedModRelease):
        return _validate_reviewed_mod_instance(raw_mod, path, errors)

    mod_map = _extract_string_mapping(raw_mod, path, errors, "reviewed mod entry")
    if mod_map is None:
        return None

    start_count = len(errors)
    _validate_mapping_keys(mod_map, MOD_REQUIRED_KEYS, MOD_ALLOWED_KEYS, path, errors)

    if "kind" in mod_map and mod_map["kind"] != ENTITY_KIND_MOD:
        errors.append(
            PackChoiceValidationError(
                path,
                "invalid_kind",
                f"reviewed mod 'kind' must be {ENTITY_KIND_MOD!r}",
                field="kind",
            )
        )

    mod_id = (
        _validate_slug(mod_map.get("id"), "id", path, errors)
        if "id" in mod_map
        else None
    )
    version = (
        _validate_version_field(mod_map.get("version"), path, errors)
        if "version" in mod_map
        else None
    )
    name = (
        _validate_non_empty_text(
            mod_map.get("name"), "name", MAX_NAME_LENGTH, path, errors
        )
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

    requires: tuple[str, ...] = ()
    ranged_requires: tuple[tuple[str, str], ...] = ()
    if "requires" in mod_map:
        parsed_requires = _parse_v2_release_requires(
            mod_map["requires"], mod_id, path, errors
        )
        if parsed_requires is not None:
            requires, ranged_requires = parsed_requires

    required_features: tuple[str, ...] = ()
    if "required_features" in mod_map:
        parsed_features, features_invalid = _validate_v2_required_features(
            mod_map["required_features"], path, errors
        )
        if parsed_features is not None and not features_invalid:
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
        requires=requires,
        ranged_requires=ranged_requires,
        required_features=required_features,
    )


def _parse_v2_release_requires(
    raw_requires: object,
    mod_id: str | None,
    path: str,
    errors: list[PackChoiceValidationError],
) -> tuple[tuple[str, ...], tuple[tuple[str, str], ...]] | None:
    if not isinstance(raw_requires, list):
        errors.append(
            PackChoiceValidationError(
                path,
                "invalid_type",
                "'requires' must be an array of mod slugs or {id, range} objects",
                field="requires",
            )
        )
        return None
    if len(raw_requires) > MAX_PACK_MEMBERS:
        errors.append(
            PackChoiceValidationError(
                path,
                "too_many_items",
                f"'requires' may contain at most {MAX_PACK_MEMBERS} entries",
                field="requires",
            )
        )
        return None

    seen_ids: set[str] = set()
    bare_ids: list[str] = []
    ranged_entries: list[tuple[str, str]] = []
    start_count = len(errors)

    for index, raw_item in enumerate(raw_requires):
        if isinstance(raw_item, str):
            target_id = _validate_slug(raw_item, "requires", path, errors)
            if target_id is None:
                continue
            if mod_id is not None and target_id == mod_id:
                errors.append(
                    PackChoiceValidationError(
                        path,
                        "self_dependency",
                        f"mod '{mod_id}' cannot require itself",
                        field="requires",
                    )
                )
                continue
            if target_id in seen_ids:
                errors.append(
                    PackChoiceValidationError(
                        path,
                        "duplicate_entry",
                        f"'requires' contains duplicate entry {target_id!r}",
                        field="requires",
                    )
                )
                continue
            seen_ids.add(target_id)
            bare_ids.append(target_id)
            continue

        if isinstance(raw_item, Mapping):
            item_path = f"{path}.requires[{index}]"
            item_map = _extract_string_mapping(raw_item, item_path, errors, "requirement entry")
            if item_map is None:
                continue
            item_start_errors = len(errors)
            _validate_mapping_keys(
                item_map,
                V2_REQUIREMENT_OBJECT_REQUIRED_KEYS,
                V2_REQUIREMENT_OBJECT_ALLOWED_KEYS,
                item_path,
                errors,
                reject_dynamic_choices=False,
            )
            target_id = (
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
                        PackChoiceValidationError(
                            item_path,
                            "invalid_range",
                            parsed_range,
                            field="range",
                        )
                    )
            if target_id is not None and mod_id is not None and target_id == mod_id:
                errors.append(
                    PackChoiceValidationError(
                        item_path,
                        "self_dependency",
                        f"mod '{mod_id}' cannot require itself",
                        field="id",
                    )
                )
            if target_id is not None:
                if target_id in seen_ids:
                    errors.append(
                        PackChoiceValidationError(
                            item_path,
                            "duplicate_entry",
                            f"'requires' contains duplicate entry {target_id!r}",
                            field="id",
                        )
                    )
                else:
                    seen_ids.add(target_id)
            if (
                len(errors) != item_start_errors
                or target_id is None
                or not isinstance(raw_range, str)
                or not isinstance(parsed_range, ReleaseVersionRange)
            ):
                continue
            ranged_entries.append((target_id, raw_range))
            continue

        errors.append(
            PackChoiceValidationError(
                path,
                "invalid_requires",
                f"'requires[{index}]' must be a lowercase mod slug or an {{id, range}} object",
                field="requires",
            )
        )

    if len(errors) != start_count:
        return None
    return tuple(bare_ids), tuple(ranged_entries)


def _validate_v2_required_features(
    raw_required_features: object,
    rel_path: str,
    errors: list[PackChoiceValidationError],
) -> tuple[tuple[str, ...] | None, bool]:
    """Validate v2 required_features fail-closed against supported Engine features."""
    if not isinstance(raw_required_features, list):
        errors.append(
            PackChoiceValidationError(
                rel_path,
                "invalid_required_feature",
                "'required_features' must be an array of feature identifiers",
                field="required_features",
            )
        )
        return None, True
    if len(raw_required_features) > MAX_REQUIRED_FEATURES:
        errors.append(
            PackChoiceValidationError(
                rel_path,
                "invalid_required_feature",
                f"'required_features' may contain at most {MAX_REQUIRED_FEATURES} entries",
                field="required_features",
            )
        )
        return None, True

    seen_features: set[str] = set()
    validated: list[str] = []
    has_unsupported = False
    for feature in raw_required_features:
        if (
            not isinstance(feature, str)
            or len(feature) == 0
            or not all(0x21 <= ord(character) <= 0x7E for character in feature)
            or _utf8_byte_length(feature) > MAX_FEATURE_LENGTH
            or FEATURE_PATTERN.fullmatch(feature) is None
        ):
            errors.append(
                PackChoiceValidationError(
                    rel_path,
                    "invalid_required_feature",
                    f"'required_features' entry {feature!r} must be a valid feature identifier (<= {MAX_FEATURE_LENGTH} bytes)",
                    field="required_features",
                )
            )
            has_unsupported = True
            continue
        if feature in seen_features:
            errors.append(
                PackChoiceValidationError(
                    rel_path,
                    "duplicate_entry",
                    f"'required_features' contains duplicate entry {feature!r}",
                    field="required_features",
                )
            )
            has_unsupported = True
            continue
        if feature not in SUPPORTED_REQUIRED_FEATURES:
            errors.append(
                PackChoiceValidationError(
                    rel_path,
                    "unsupported_required_feature",
                    f"unsupported required feature '{feature}'",
                    field="required_features",
                )
            )
            has_unsupported = True
            continue
        seen_features.add(feature)
        validated.append(feature)

    if has_unsupported:
        return None, True
    return tuple(validated), False


def reviewed_mods_from_v2_history(
    v2_history: NormalizedCatalog | Mapping[str, object],
    approved_mod_origins: Mapping[str, ApprovedOrigin | Mapping[str, object]] | None = None,
) -> _HistoryModExtraction:
    errors: list[PackChoiceValidationError] = []
    raw_history: Mapping[str, object] = (
        v2_history.to_v2_dict()
        if isinstance(v2_history, NormalizedCatalog)
        else v2_history
    )

    if approved_mod_origins is not None:
        origin_errors = validate_release_origins(raw_history, approved_mod_origins)
        for origin_error in origin_errors:
            errors.append(
                PackChoiceValidationError(
                    "v2_history",
                    "origin_validation_failed",
                    origin_error,
                )
            )

    format_version = raw_history.get("format_version")
    if not _is_strict_int(format_version) or format_version != V2_FORMAT_VERSION:
        errors.append(
            PackChoiceValidationError(
                "v2_history",
                "invalid_v2_history",
                f"v2 history 'format_version' must be {V2_FORMAT_VERSION}",
                field="format_version",
            )
        )
        return _HistoryModExtraction((), frozenset(), tuple(errors))

    raw_mods = raw_history.get("mods")
    if not isinstance(raw_mods, list):
        errors.append(
            PackChoiceValidationError(
                "v2_history",
                "invalid_v2_history",
                "v2 history 'mods' must be a list",
                field="mods",
            )
        )
        return _HistoryModExtraction((), frozenset(), tuple(errors))

    active_mods: list[ReviewedModRelease] = []
    withdrawn_releases: set[tuple[str, str]] = set()
    unrepresentable_releases: set[tuple[str, str]] = set()
    ranged_requires_map: dict[tuple[str, str], tuple[tuple[str, str], ...]] = {}
    seen_mod_ids: set[str] = set()
    mod_repo_by_id: dict[str, str] = {}

    for mod_index, raw_mod in enumerate(raw_mods):
        mod_path = f"v2_history.mods[{mod_index}]"
        mod_map = _extract_string_mapping(raw_mod, mod_path, errors, "v2 mod entry")
        if mod_map is None:
            continue

        mod_id = _validate_slug(mod_map.get("id"), "id", mod_path, errors)
        mod_name = (
            _validate_non_empty_text(
                mod_map.get("name"), "name", MAX_NAME_LENGTH, mod_path, errors
            )
            if "name" in mod_map
            else mod_id
        )
        if mod_id is not None:
            if mod_id in seen_mod_ids:
                errors.append(
                    PackChoiceValidationError(
                        mod_path,
                        "duplicate_mod_id",
                        f"duplicate mod id '{mod_id}' in v2 history",
                        field="id",
                    )
                )
                continue
            seen_mod_ids.add(mod_id)

        raw_releases = mod_map.get("releases")
        if not isinstance(raw_releases, list) or len(raw_releases) == 0:
            errors.append(
                PackChoiceValidationError(
                    mod_path,
                    "invalid_v2_history",
                    "'releases' must be a non-empty list",
                    field="releases",
                )
            )
            continue

        seen_versions: set[str] = set()
        for rel_index, raw_release in enumerate(raw_releases):
            rel_path = f"{mod_path}.releases[{rel_index}]"
            rel_map = _extract_string_mapping(
                raw_release, rel_path, errors, "v2 release entry"
            )
            if rel_map is None:
                continue

            version = _validate_version_field(rel_map.get("version"), rel_path, errors)
            sha256 = _validate_sha256(rel_map.get("sha256"), rel_path, errors)
            status = rel_map.get("status")
            if version is not None:
                if version in seen_versions:
                    errors.append(
                        PackChoiceValidationError(
                            rel_path,
                            "duplicate_mod_release",
                            f"duplicate release '{mod_id}@{version}' in v2 history",
                            field="version",
                        )
                    )
                    continue
                seen_versions.add(version)

            if status == "withdrawn":
                for locator_key in sorted(WITHDRAWN_FORBIDDEN_LOCATOR_KEYS):
                    if locator_key in rel_map and rel_map[locator_key] is not None:
                        errors.append(
                            PackChoiceValidationError(
                                rel_path,
                                "tombstone_live_locator",
                                f"withdrawn release must not carry live locator '{locator_key}'",
                                field=locator_key,
                            )
                        )
                if mod_id is not None and version is not None:
                    withdrawn_releases.add((mod_id, version))
                continue

            if status != "active":
                errors.append(
                    PackChoiceValidationError(
                        rel_path,
                        "invalid_status",
                        "'status' must be 'active' or 'withdrawn'",
                        field="status",
                    )
                )
                continue

            source_kind = rel_map.get("source_kind", SUPPORTED_SOURCE_KIND)
            if source_kind != SUPPORTED_SOURCE_KIND:
                errors.append(
                    PackChoiceValidationError(
                        rel_path,
                        "unsupported_source_kind",
                        f"unsupported source_kind {source_kind!r}; only {SUPPORTED_SOURCE_KIND!r} is supported",
                        field="source_kind",
                    )
                )
                if mod_id is not None and version is not None:
                    unrepresentable_releases.add((mod_id, version))
                continue

            repository = _validate_repository_url(
                rel_map.get("repository"), rel_path, errors
            )
            if mod_id is not None and repository is not None:
                existing_repo = mod_repo_by_id.get(mod_id)
                if existing_repo is not None and existing_repo != repository:
                    errors.append(
                        PackChoiceValidationError(
                            rel_path,
                            "competing_origin",
                            f"v2 mod '{mod_id}' has competing origin repositories: "
                            f"{existing_repo!r} vs {repository!r}",
                            field="repository",
                        )
                    )
                else:
                    mod_repo_by_id[mod_id] = repository

            commit_raw = rel_map.get("commit")
            commit: str | None = None
            if (
                not isinstance(commit_raw, str)
                or COMMIT_SHA_PATTERN.fullmatch(commit_raw) is None
            ):
                errors.append(
                    PackChoiceValidationError(
                        rel_path,
                        "invalid_commit",
                        "'commit' must be a 40-character lowercase hex Git SHA",
                        field="commit",
                    )
                )
            else:
                commit = commit_raw

            subdir: str | None = None
            if "subdir" in rel_map and rel_map["subdir"] is not None:
                subdir_valid, subdir = _validate_subdir(
                    rel_map["subdir"], rel_path, errors
                )
                if not subdir_valid:
                    continue

            if "engine_min" in rel_map and rel_map["engine_min"] is not None:
                _validate_version_field(
                    rel_map["engine_min"], rel_path, errors, field_name="engine_min"
                )

            has_unrepresentable_semantics = False
            validated_required_features: tuple[str, ...] = ()
            if "required_features" in rel_map:
                parsed_features, features_invalid = _validate_v2_required_features(
                    rel_map["required_features"], rel_path, errors
                )
                if features_invalid or parsed_features is None:
                    has_unrepresentable_semantics = True
                else:
                    validated_required_features = parsed_features

            dual_requires = "requires" in rel_map and "requires_mods" in rel_map
            unknown_technical_keys = set(rel_map) - V2_ACTIVE_RELEASE_KNOWN_KEYS
            if unknown_technical_keys or dual_requires:
                has_unrepresentable_semantics = True

            parsed_requires: tuple[tuple[str, ...], tuple[tuple[str, str], ...]] | None = None
            if not dual_requires:
                raw_requires = (
                    rel_map["requires"]
                    if "requires" in rel_map
                    else rel_map.get("requires_mods", [])
                )
                parsed_requires = _parse_v2_release_requires(
                    raw_requires, mod_id, rel_path, errors
                )
                if parsed_requires is not None:
                    _, ranged_entries = parsed_requires
                    if ranged_entries and mod_id is not None and version is not None:
                        ranged_requires_map[(mod_id, version)] = ranged_entries

            if has_unrepresentable_semantics:
                if mod_id is not None and version is not None:
                    unrepresentable_releases.add((mod_id, version))
                continue

            if (
                mod_id is None
                or mod_name is None
                or version is None
                or sha256 is None
                or repository is None
                or commit is None
                or parsed_requires is None
            ):
                continue

            bare_ids, ranged_entries = parsed_requires
            active_mods.append(
                ReviewedModRelease(
                    mod_id=mod_id,
                    version=version,
                    name=mod_name,
                    reviewed_origin=ReviewedOrigin(
                        repository=repository,
                        commit=commit,
                        subdir=subdir,
                    ),
                    sha256=sha256,
                    requires=bare_ids,
                    ranged_requires=ranged_entries,
                    required_features=validated_required_features,
                )
            )

    return _HistoryModExtraction(
        active_mods=tuple(active_mods),
        withdrawn_releases=frozenset(withdrawn_releases),
        errors=tuple(errors),
        ranged_requires=MappingProxyType(ranged_requires_map),
        all_mod_ids=frozenset(seen_mod_ids),
        unrepresentable_releases=frozenset(unrepresentable_releases),
    )


def _parse_history_nested_pin(
    raw_pin: object,
    path: str,
    errors: list[PackChoiceValidationError],
) -> ResolvedNestedPin | None:
    pin_map = _extract_string_mapping(raw_pin, path, errors, "history nested pin")
    if pin_map is None:
        return None
    start_count = len(errors)
    _validate_mapping_keys(
        pin_map,
        HISTORY_NESTED_PIN_REQUIRED_KEYS,
        HISTORY_NESTED_PIN_ALLOWED_KEYS,
        path,
        errors,
    )
    if "kind" in pin_map and pin_map["kind"] != ENTITY_KIND_PACK:
        errors.append(
            PackChoiceValidationError(
                path, "invalid_kind", f"nested pin 'kind' must be {ENTITY_KIND_PACK!r}", field="kind"
            )
        )
    nested_id = (
        _validate_slug(pin_map.get("id"), "id", path, errors)
        if "id" in pin_map
        else None
    )
    version = (
        _validate_version_field(pin_map.get("version"), path, errors)
        if "version" in pin_map
        else None
    )
    origin = (
        _parse_origin(pin_map.get("reviewed_origin"), path, errors)
        if "reviewed_origin" in pin_map
        else None
    )
    choice_id = (
        _validate_slug(pin_map.get("choice"), "choice", path, errors)
        if "choice" in pin_map
        else None
    )
    if (
        len(errors) != start_count
        or nested_id is None
        or version is None
        or origin is None
        or choice_id is None
    ):
        return None
    return ResolvedNestedPin(
        pack_id=nested_id,
        version=version,
        reviewed_origin=origin,
        choice_id=choice_id,
    )


def _parse_history_choice(
    raw_choice: object,
    path: str,
    errors: list[PackChoiceValidationError],
    *,
    pack_id: str | None = None,
    version: str | None = None,
) -> ResolvedChoiceSelection | None:
    choice_map = _extract_string_mapping(raw_choice, path, errors, "history choice")
    if choice_map is None:
        return None

    start_count = len(errors)
    _validate_mapping_keys(
        choice_map,
        HISTORY_CHOICE_REQUIRED_KEYS,
        HISTORY_CHOICE_ALLOWED_KEYS,
        path,
        errors,
    )

    choice_id = (
        _validate_slug(choice_map.get("id"), "id", path, errors)
        if "id" in choice_map
        else None
    )
    label: str | None = None
    if "label" in choice_map:
        label = _validate_non_empty_text(
            choice_map["label"], "label", MAX_CHOICE_LABEL_LENGTH, path, errors
        )

    members: list[PackMemberPin] = []
    raw_members = choice_map.get("members")
    if not isinstance(raw_members, list) or len(raw_members) == 0:
        errors.append(
            PackChoiceValidationError(
                path,
                "invalid_history",
                "accepted choice 'members' must be a non-empty array",
                field="members",
            )
        )
    elif len(raw_members) > MAX_RESOLVED_MEMBERS:
        errors.append(
            PackChoiceValidationError(
                path,
                "too_many_members",
                f"accepted choice 'members' exceeds maximum resolved session budget ({MAX_RESOLVED_MEMBERS})",
                field="members",
            )
        )
    else:
        seen_member_ids: set[str] = set()
        for index, raw_member in enumerate(raw_members):
            member_map = _extract_string_mapping(
                raw_member, f"{path}.members[{index}]", errors, "history member pin"
            )
            if member_map is None:
                continue
            member_pin = _parse_mod_pin(member_map, f"{path}.members[{index}]", errors)
            if member_pin is None:
                continue
            if member_pin.member_id in seen_member_ids:
                errors.append(
                    PackChoiceValidationError(
                        f"{path}.members[{index}]",
                        "duplicate_member",
                        f"accepted choice contains duplicate member '{member_pin.member_id}'",
                        field="id",
                    )
                )
                continue
            seen_member_ids.add(member_pin.member_id)
            members.append(member_pin)

    settings = (
        _parse_flat_settings(choice_map.get("settings"), "settings", path, errors)
        if "settings" in choice_map
        else None
    )

    nested_pins: list[ResolvedNestedPin] = []
    seen_nested_pins: dict[str, ResolvedNestedPin] = {}
    if "nested_pins" in choice_map:
        raw_nested_pins = choice_map["nested_pins"]
        if not isinstance(raw_nested_pins, list):
            errors.append(
                PackChoiceValidationError(
                    path,
                    "invalid_history",
                    "'nested_pins' must be an array",
                    field="nested_pins",
                )
            )
        elif len(raw_nested_pins) > MAX_NESTED_PINS:
            errors.append(
                PackChoiceValidationError(
                    path,
                    "too_many_nested_pins",
                    f"'nested_pins' may contain at most {MAX_NESTED_PINS} entries",
                    field="nested_pins",
                )
            )
        else:
            for index, raw_pin in enumerate(raw_nested_pins):
                pin_path = f"{path}.nested_pins[{index}]"
                parsed_pin = _parse_history_nested_pin(raw_pin, pin_path, errors)
                if parsed_pin is None:
                    continue
                if pack_id is not None and parsed_pin.pack_id == pack_id:
                    errors.append(
                        PackChoiceValidationError(
                            pin_path,
                            "pack_cycle",
                            f"accepted pack '{pack_id}' cannot recursively reference itself",
                            field="id",
                            blocking_refs=(parsed_pin.format_ref(),),
                        )
                    )
                    continue
                existing_pin = seen_nested_pins.get(parsed_pin.pack_id)
                if existing_pin is not None:
                    error_code = (
                        "duplicate_nested_pin"
                        if existing_pin == parsed_pin
                        else "conflicting_nested_pack"
                    )
                    errors.append(
                        PackChoiceValidationError(
                            pin_path,
                            error_code,
                            f"accepted choice contains duplicate or conflicting nested pin for '{parsed_pin.pack_id}'",
                            field="id",
                            blocking_refs=(existing_pin.format_ref(), parsed_pin.format_ref()),
                        )
                    )
                    continue
                seen_nested_pins[parsed_pin.pack_id] = parsed_pin
                nested_pins.append(parsed_pin)

    nested_settings_items: list[tuple[str, tuple[tuple[str, PresetValue], ...]]] = []
    if "nested_settings" in choice_map:
        raw_nested_settings = _extract_string_mapping(
            choice_map["nested_settings"],
            f"{path}.nested_settings",
            errors,
            "'nested_settings'",
        )
        if raw_nested_settings is not None:
            if len(raw_nested_settings) > MAX_NESTED_SETTINGS_GROUPS:
                errors.append(
                    PackChoiceValidationError(
                        f"{path}.nested_settings",
                        "too_many_settings",
                        f"'nested_settings' may contain at most {MAX_NESTED_SETTINGS_GROUPS} groups",
                        field="nested_settings",
                    )
                )
            else:
                for nested_pack_id, raw_sub_settings in sorted(raw_nested_settings.items()):
                    if nested_pack_id in CANDIDATE_AUTHORITY_KEYS:
                        errors.append(
                            PackChoiceValidationError(
                                f"{path}.nested_settings",
                                "self_claimed_authority",
                                f"'nested_settings' key '{nested_pack_id}' cannot claim authority",
                                field=nested_pack_id,
                            )
                        )
                        continue
                    if nested_pack_id in DYNAMIC_CHOICE_KEYS:
                        errors.append(
                            PackChoiceValidationError(
                                f"{path}.nested_settings",
                                "dynamic_choice_forbidden",
                                f"'nested_settings' key '{nested_pack_id}' cannot encode dynamic choices",
                                field=nested_pack_id,
                            )
                        )
                        continue
                    valid_pack_id = _validate_slug(
                        nested_pack_id,
                        "nested_settings",
                        f"{path}.nested_settings",
                        errors,
                    )
                    parsed_sub = _parse_flat_settings(
                        raw_sub_settings,
                        nested_pack_id,
                        f"{path}.nested_settings",
                        errors,
                    )
                    if valid_pack_id is not None and valid_pack_id not in seen_nested_pins:
                        errors.append(
                            PackChoiceValidationError(
                                f"{path}.nested_settings",
                                "orphan_nested_setting",
                                f"'nested_settings' contains entries for unselected pack '{valid_pack_id}'",
                                field=valid_pack_id,
                                blocking_refs=(f"nested_settings:{valid_pack_id}",),
                            )
                        )
                        continue
                    if valid_pack_id is not None and parsed_sub is not None:
                        nested_settings_items.append((valid_pack_id, parsed_sub))

    if len(errors) != start_count or choice_id is None or settings is None:
        return None

    combination = (
        f"{pack_id}@{version}#{choice_id}"
        if pack_id is not None and version is not None
        else None
    )
    root_ref = f"pack:{combination}" if combination is not None else None
    _validate_projected_profile_settings(
        settings,
        nested_settings_items,
        path=path,
        combination=combination,
        root_ref=root_ref,
        errors=errors,
    )
    if len(errors) != start_count:
        return None

    return ResolvedChoiceSelection(
        choice_id=choice_id,
        members=tuple(members),
        settings=settings,
        nested_pins=tuple(nested_pins),
        nested_settings=tuple(nested_settings_items),
        label=label,
    )


def parse_accepted_choices_history(
    raw_history: object,
) -> tuple[AcceptedPackChoicesHistory | None, tuple[PackChoiceValidationError, ...]]:
    errors: list[PackChoiceValidationError] = []
    history_map = _extract_string_mapping(
        raw_history, "accepted_history", errors, "accepted history"
    )
    if history_map is None:
        return None, tuple(errors)

    _validate_mapping_keys(
        history_map,
        HISTORY_ROOT_REQUIRED_KEYS,
        HISTORY_ROOT_ALLOWED_KEYS,
        "accepted_history",
        errors,
        reject_dynamic_choices=False,
    )

    if "format" in history_map:
        raw_format = history_map["format"]
        if not isinstance(raw_format, str) or raw_format != ADVISORY_CHOICES_FORMAT:
            errors.append(
                PackChoiceValidationError(
                    "accepted_history",
                    "unsupported_format",
                    f"accepted history 'format' must be {ADVISORY_CHOICES_FORMAT!r}",
                    field="format",
                )
            )
    if "format_version" in history_map:
        raw_version = history_map["format_version"]
        if (
            not _is_strict_int(raw_version)
            or raw_version != ADVISORY_CHOICES_FORMAT_VERSION
        ):
            errors.append(
                PackChoiceValidationError(
                    "accepted_history",
                    "unsupported_format",
                    f"accepted history 'format_version' must be {ADVISORY_CHOICES_FORMAT_VERSION}",
                    field="format_version",
                )
            )
    if "provisional" in history_map:
        if history_map["provisional"] is not True:
            errors.append(
                PackChoiceValidationError(
                    "accepted_history",
                    "invalid_history",
                    "accepted history 'provisional' must be boolean true when present",
                    field="provisional",
                )
            )

    approved_origins: dict[str, str] = {}
    if "approved_origins" in history_map:
        raw_origins = _extract_string_mapping(
            history_map["approved_origins"],
            "accepted_history.approved_origins",
            errors,
            "'approved_origins'",
        )
        if raw_origins is not None:
            if len(raw_origins) > MAX_ADVISORY_PACKS:
                errors.append(
                    PackChoiceValidationError(
                        "accepted_history.approved_origins",
                        "too_many_packs",
                        f"accepted history 'approved_origins' exceeds maximum count ({MAX_ADVISORY_PACKS})",
                        field="approved_origins",
                    )
                )
            else:
                for raw_pack_id, raw_repo in sorted(raw_origins.items()):
                    valid_id = _validate_slug(
                        raw_pack_id,
                        "approved_origins",
                        "accepted_history.approved_origins",
                        errors,
                    )
                    valid_repo = _validate_repository_url(
                        raw_repo,
                        "accepted_history.approved_origins",
                        errors,
                        field_name=raw_pack_id,
                    )
                    if valid_id is not None and valid_repo is not None:
                        approved_origins[valid_id] = valid_repo

    if "mods" in history_map:
        raw_history_mods = history_map["mods"]
        if not isinstance(raw_history_mods, list):
            errors.append(
                PackChoiceValidationError(
                    "accepted_history.mods",
                    "invalid_history",
                    "accepted history 'mods' must be an array",
                    field="mods",
                )
            )
        elif len(raw_history_mods) > MAX_ADVISORY_MODS:
            errors.append(
                PackChoiceValidationError(
                    "accepted_history.mods",
                    "too_many_mods",
                    f"accepted history 'mods' exceeds maximum count ({MAX_ADVISORY_MODS})",
                    field="mods",
                )
            )
        else:
            for mod_index, raw_mod in enumerate(raw_history_mods):
                mod_path = f"accepted_history.mods[{mod_index}]"
                parsed_history_mod = _parse_reviewed_mod(raw_mod, mod_path, errors)
                if (
                    parsed_history_mod is not None
                    and not parsed_history_mod.is_flat_advisory_representable
                ):
                    errors.append(
                        PackChoiceValidationError(
                            mod_path,
                            "invalid_history",
                            "accepted history 'mods' entries cannot declare ranged requires or required_features",
                            field="mods",
                        )
                    )

    parsed_packs: list[ResolvedPackChoices] = []
    seen_releases: set[tuple[str, str]] = set()
    origin_by_pack_id: dict[str, str] = dict(approved_origins)

    raw_packs = history_map.get("packs")
    if not isinstance(raw_packs, list):
        errors.append(
            PackChoiceValidationError(
                "accepted_history.packs",
                "invalid_history",
                "'packs' must be an array",
                field="packs",
            )
        )
        return None, tuple(errors)
    if len(raw_packs) > MAX_ADVISORY_PACKS:
        errors.append(
            PackChoiceValidationError(
                "accepted_history.packs",
                "too_many_packs",
                f"accepted history 'packs' exceeds maximum count ({MAX_ADVISORY_PACKS})",
                field="packs",
            )
        )
        return None, tuple(errors)

    for index, raw_pack in enumerate(raw_packs):
        pack_path = f"accepted_history.packs[{index}]"
        pack_map = _extract_string_mapping(raw_pack, pack_path, errors, "accepted pack")
        if pack_map is None:
            continue
        start_count = len(errors)
        _validate_mapping_keys(
            pack_map, HISTORY_PACK_REQUIRED_KEYS, HISTORY_PACK_ALLOWED_KEYS, pack_path, errors
        )
        if "kind" in pack_map and pack_map["kind"] != ENTITY_KIND_PACK:
            errors.append(
                PackChoiceValidationError(
                    pack_path, "invalid_kind", f"pack 'kind' must be {ENTITY_KIND_PACK!r}", field="kind"
                )
            )
        pack_id = (
            _validate_slug(pack_map.get("id"), "id", pack_path, errors)
            if "id" in pack_map
            else None
        )
        version = (
            _validate_version_field(pack_map.get("version"), pack_path, errors)
            if "version" in pack_map
            else None
        )
        name = (
            _validate_non_empty_text(
                pack_map.get("name"), "name", MAX_NAME_LENGTH, pack_path, errors
            )
            if "name" in pack_map
            else None
        )
        origin = (
            _parse_origin(pack_map.get("reviewed_origin"), pack_path, errors)
            if "reviewed_origin" in pack_map
            else None
        )
        default_choice = (
            _validate_slug(
                pack_map.get("default_choice"), "default_choice", pack_path, errors
            )
            if "default_choice" in pack_map
            else None
        )

        description: str | None = None
        if "description" in pack_map:
            description = _validate_non_empty_text(
                pack_map["description"], "description", MAX_DESCRIPTION_LENGTH, pack_path, errors
            )
        authors: tuple[str, ...] = ()
        if "authors" in pack_map:
            parsed_authors = _parse_authors(pack_map["authors"], pack_path, errors)
            if parsed_authors is not None:
                authors = parsed_authors

        choices: list[ResolvedChoiceSelection] = []
        raw_choices = pack_map.get("choices")
        if not isinstance(raw_choices, list) or len(raw_choices) == 0:
            errors.append(
                PackChoiceValidationError(
                    pack_path,
                    "invalid_history",
                    "accepted pack 'choices' must be a non-empty array",
                    field="choices",
                )
            )
        elif len(raw_choices) > MAX_CHOICES_PER_PACK:
            errors.append(
                PackChoiceValidationError(
                    pack_path,
                    "too_many_choices",
                    f"accepted pack 'choices' may declare at most {MAX_CHOICES_PER_PACK} combinations",
                    field="choices",
                )
            )
        else:
            seen_choice_ids: set[str] = set()
            for choice_index, raw_choice in enumerate(raw_choices):
                parsed_choice = _parse_history_choice(
                    raw_choice,
                    f"{pack_path}.choices[{choice_index}]",
                    errors,
                    pack_id=pack_id,
                    version=version,
                )
                if parsed_choice is None:
                    continue
                if parsed_choice.choice_id in seen_choice_ids:
                    errors.append(
                        PackChoiceValidationError(
                            f"{pack_path}.choices[{choice_index}]",
                            "duplicate_choice",
                            f"accepted pack contains duplicate choice '{parsed_choice.choice_id}'",
                            field="id",
                        )
                    )
                    continue
                seen_choice_ids.add(parsed_choice.choice_id)
                choices.append(parsed_choice)

        if default_choice is not None and not any(
            choice.choice_id == default_choice for choice in choices
        ):
            errors.append(
                PackChoiceValidationError(
                    pack_path,
                    "invalid_default_choice",
                    f"accepted pack default_choice {default_choice!r} not found in choices",
                    field="default_choice",
                )
            )

        if (
            len(errors) != start_count
            or pack_id is None
            or version is None
            or name is None
            or origin is None
            or default_choice is None
        ):
            continue

        release_key = (pack_id, version)
        if release_key in seen_releases:
            errors.append(
                PackChoiceValidationError(
                    pack_path,
                    "duplicate_pack_release",
                    f"accepted history contains duplicate pack release '{pack_id}@{version}'",
                )
            )
            continue

        expected_repo = origin_by_pack_id.get(pack_id)
        if expected_repo is not None and expected_repo != origin.repository:
            errors.append(
                PackChoiceValidationError(
                    pack_path,
                    "competing_origin",
                    f"accepted pack '{pack_id}' has conflicting origins: {expected_repo!r} vs {origin.repository!r}",
                    field="reviewed_origin.repository",
                )
            )
            continue

        origin_by_pack_id[pack_id] = origin.repository
        seen_releases.add(release_key)
        parsed_packs.append(
            ResolvedPackChoices(
                pack_id=pack_id,
                version=version,
                name=name,
                reviewed_origin=origin,
                default_choice=default_choice,
                choices=tuple(sorted(choices, key=lambda choice: choice.choice_id)),
                description=description,
                authors=authors,
            )
        )

    if errors:
        return None, tuple(errors)

    sorted_packs = tuple(
        sorted(parsed_packs, key=lambda pack: (pack.pack_id, _version_sort_key(pack.version)))
    )
    sorted_origins = tuple(sorted(origin_by_pack_id.items()))
    return (
        AcceptedPackChoicesHistory(packs=sorted_packs, approved_origins=sorted_origins),
        (),
    )


def load_external_choices_history(
    history_path: Path,
    *,
    forbidden_root: Path | None = None,
) -> tuple[AcceptedPackChoicesHistory | None, tuple[PackChoiceValidationError, ...]]:
    if forbidden_root is not None:
        boundary_error = check_external_baseline_path(history_path, forbidden_root)
        if boundary_error is not None:
            return (
                None,
                (
                    PackChoiceValidationError(
                        boundary_error.path,
                        boundary_error.code,
                        boundary_error.message,
                    ),
                ),
            )
    try:
        if history_path.stat().st_size > MAX_ADVISORY_BYTES:
            return (
                None,
                (
                    PackChoiceValidationError(
                        str(history_path),
                        "history_too_large",
                        f"external accepted history exceeds maximum allowed size of {MAX_ADVISORY_BYTES} bytes",
                    ),
                ),
            )
        raw_payload = load_strict_json_file(history_path)
    except (OSError, json.JSONDecodeError, ValueError) as error:
        return (
            None,
            (
                PackChoiceValidationError(
                    str(history_path),
                    "invalid_history_file",
                    f"failed to load external accepted history: {error}",
                ),
            ),
        )
    return parse_accepted_choices_history(raw_payload)


def _expand_pack_choice(
    pack: NestedPackDefinition,
    choice: PackChoiceDefinition,
    pack_path: str,
    depth: int,
    state: _ExpansionState,
    *,
    packs_by_release: Mapping[tuple[str, str], NestedPackDefinition],
    history_by_release: Mapping[tuple[str, str], ResolvedPackChoices],
    mods_by_id: Mapping[str, list[ReviewedModRelease]],
    mods_by_id_version: Mapping[tuple[str, str], ReviewedModRelease],
    mod_origin_by_id: Mapping[str, str],
    withdrawn_releases: frozenset[tuple[str, str]],
    unrepresentable_releases: frozenset[tuple[str, str]] = frozenset(),
) -> None:
    if depth > MAX_EXPANSION_DEPTH:
        state.errors.append(
            PackChoiceValidationError(
                pack_path,
                "expansion_depth_exceeded",
                f"nested pack expansion exceeded maximum depth of {MAX_EXPANSION_DEPTH}",
                combination=state.combination,
                blocking_refs=tuple(state.active_chain),
            )
        )
        return

    pack_label = f"pack:{pack.pack_id}@{pack.version}#{choice.choice_id}"
    for excluded_id in pack.excludes:
        state.exclusions.append((pack_label, excluded_id))
    for excluded_id in choice.excludes:
        state.exclusions.append((pack_label, excluded_id))
    for group in pack.mutually_exclusive:
        state.mutually_exclusive_groups.append((pack_label, group))

    all_pins: list[tuple[str, PackMemberEntry]] = [
        (f"{pack_path}.members[{index}]", entry)
        for index, entry in enumerate(pack.members)
    ]
    all_pins.extend(
        (f"{pack_path}.choices.{choice.choice_id}.members[{index}]", entry)
        for index, entry in enumerate(choice.members)
    )

    for pin_path, entry in all_pins:
        state.visits += 1
        if state.visits > MAX_EXPANSION_VISITS:
            state.errors.append(
                PackChoiceValidationError(
                    pin_path,
                    "expansion_limit_exceeded",
                    f"combination expansion exceeded maximum pin visits ({MAX_EXPANSION_VISITS})",
                    combination=state.combination,
                    blocking_refs=tuple(state.active_chain),
                )
            )
            return

        if isinstance(entry, PackMemberPin):
            _resolve_mod_pin(
                entry,
                pin_path,
                state,
                mods_by_id=mods_by_id,
                mods_by_id_version=mods_by_id_version,
                mod_origin_by_id=mod_origin_by_id,
                withdrawn_releases=withdrawn_releases,
                unrepresentable_releases=unrepresentable_releases,
            )
            continue

        _resolve_nested_pack_pin(
            entry,
            pin_path,
            depth,
            state,
            packs_by_release=packs_by_release,
            history_by_release=history_by_release,
            mods_by_id=mods_by_id,
            mods_by_id_version=mods_by_id_version,
            mod_origin_by_id=mod_origin_by_id,
            withdrawn_releases=withdrawn_releases,
            unrepresentable_releases=unrepresentable_releases,
        )


def _resolve_mod_pin(
    pin: PackMemberPin,
    pin_path: str,
    state: _ExpansionState,
    *,
    mods_by_id: Mapping[str, list[ReviewedModRelease]],
    mods_by_id_version: Mapping[tuple[str, str], ReviewedModRelease],
    mod_origin_by_id: Mapping[str, str],
    withdrawn_releases: frozenset[tuple[str, str]],
    unrepresentable_releases: frozenset[tuple[str, str]] = frozenset(),
) -> None:
    pin_ref = _format_mod_pin_ref(pin)

    if (pin.member_id, pin.version) in withdrawn_releases:
        state.errors.append(
            PackChoiceValidationError(
                pin_path,
                "withdrawn_member_release",
                f"member '{pin.member_id}@{pin.version}' is withdrawn in reviewed release history",
                field="version",
                combination=state.combination,
                blocking_refs=(f"mod:{pin.member_id}@{pin.version}",),
            )
        )
        return

    if (pin.member_id, pin.version) in unrepresentable_releases:
        state.errors.append(
            PackChoiceValidationError(
                pin_path,
                "unrepresentable_pack_member",
                f"member '{pin.member_id}@{pin.version}' carries technical semantics that cannot be represented without guessing",
                field="version",
                combination=state.combination,
                blocking_refs=(f"mod:{pin.member_id}@{pin.version}",),
            )
        )
        return

    if pin.member_id not in mods_by_id:
        state.errors.append(
            PackChoiceValidationError(
                pin_path,
                "unknown_member",
                f"member '{pin.member_id}' does not match any reviewed mod",
                field="id",
                combination=state.combination,
                blocking_refs=(f"mod:{pin.member_id}@{pin.version}",),
            )
        )
        return

    reviewed_repo = mod_origin_by_id[pin.member_id]
    if pin.reviewed_origin.repository != reviewed_repo:
        state.errors.append(
            PackChoiceValidationError(
                pin_path,
                "competing_origin",
                f"member '{pin.member_id}' repository {pin.reviewed_origin.repository!r} "
                f"does not match reviewed repository {reviewed_repo!r}",
                field="reviewed_origin.repository",
                combination=state.combination,
                blocking_refs=(pin_ref, f"reviewed:{pin.member_id}({reviewed_repo})"),
            )
        )
        return

    reviewed_release = mods_by_id_version.get((pin.member_id, pin.version))
    if reviewed_release is None:
        state.errors.append(
            PackChoiceValidationError(
                pin_path,
                "unknown_member_version",
                f"member '{pin.member_id}@{pin.version}' does not match any reviewed mod release",
                field="version",
                combination=state.combination,
                blocking_refs=(f"mod:{pin.member_id}@{pin.version}",),
            )
        )
        return

    mismatch = False
    if pin.reviewed_origin.commit != reviewed_release.reviewed_origin.commit:
        state.errors.append(
            PackChoiceValidationError(
                pin_path,
                "member_origin_mismatch",
                f"member '{pin.member_id}@{pin.version}' commit {pin.reviewed_origin.commit!r} "
                f"does not match reviewed commit {reviewed_release.reviewed_origin.commit!r}",
                field="reviewed_origin.commit",
                combination=state.combination,
                blocking_refs=(pin_ref,),
            )
        )
        mismatch = True
    if pin.reviewed_origin.subdir != reviewed_release.reviewed_origin.subdir:
        state.errors.append(
            PackChoiceValidationError(
                pin_path,
                "member_origin_mismatch",
                f"member '{pin.member_id}@{pin.version}' subdir {pin.reviewed_origin.subdir!r} "
                f"does not match reviewed subdir {reviewed_release.reviewed_origin.subdir!r}",
                field="reviewed_origin.subdir",
                combination=state.combination,
                blocking_refs=(pin_ref,),
            )
        )
        mismatch = True
    if pin.sha256 != reviewed_release.sha256:
        state.errors.append(
            PackChoiceValidationError(
                pin_path,
                "member_digest_mismatch",
                f"member '{pin.member_id}@{pin.version}' sha256 {pin.sha256!r} "
                f"does not match reviewed digest {reviewed_release.sha256!r}",
                field="sha256",
                combination=state.combination,
                blocking_refs=(pin_ref,),
            )
        )
        mismatch = True
    if mismatch:
        return

    existing_pin = state.resolved_by_id.get(pin.member_id)
    if existing_pin is None:
        if len(state.resolved_members) >= MAX_RESOLVED_MEMBERS:
            state.errors.append(
                PackChoiceValidationError(
                    pin_path,
                    "expansion_limit_exceeded",
                    f"combination exceeded maximum resolved members ({MAX_RESOLVED_MEMBERS})",
                    combination=state.combination,
                    blocking_refs=(pin_ref,),
                )
            )
            return
        state.resolved_members.append(pin)
        state.resolved_by_id[pin.member_id] = pin
        state.resolved_source_ref[pin.member_id] = pin_ref
        return

    if existing_pin == pin:
        return

    first_ref = state.resolved_source_ref[pin.member_id]
    conflict_code = (
        "conflicting_source_pin"
        if existing_pin.reviewed_origin != pin.reviewed_origin
        else "shared_member_conflict"
    )
    state.errors.append(
        PackChoiceValidationError(
            pin_path,
            conflict_code,
            f"conflicting pins for shared member '{pin.member_id}' in combination '{state.combination}': "
            f"{first_ref} vs {pin_ref}",
            field="id",
            combination=state.combination,
            blocking_refs=(first_ref, pin_ref),
        )
    )


def _resolve_nested_pack_pin(
    pin: NestedPackPin,
    pin_path: str,
    depth: int,
    state: _ExpansionState,
    *,
    packs_by_release: Mapping[tuple[str, str], NestedPackDefinition],
    history_by_release: Mapping[tuple[str, str], ResolvedPackChoices],
    mods_by_id: Mapping[str, list[ReviewedModRelease]],
    mods_by_id_version: Mapping[tuple[str, str], ReviewedModRelease],
    mod_origin_by_id: Mapping[str, str],
    withdrawn_releases: frozenset[tuple[str, str]],
    unrepresentable_releases: frozenset[tuple[str, str]] = frozenset(),
) -> None:
    if pin.pack_id in state.active_pack_ids:
        cycle_refs = tuple([*state.active_chain, pin.format_ref()])
        state.errors.append(
            PackChoiceValidationError(
                pin_path,
                "pack_cycle",
                f"cyclic nested pack dependency involving '{pin.pack_id}'",
                field="id",
                combination=state.combination,
                blocking_refs=cycle_refs,
            )
        )
        return

    target_pack = packs_by_release.get((pin.pack_id, pin.version))
    if target_pack is None:
        accepted_pack = history_by_release.get((pin.pack_id, pin.version))
        if accepted_pack is None:
            state.errors.append(
                PackChoiceValidationError(
                    pin_path,
                    "unresolved_nested_pack",
                    f"nested pack '{pin.pack_id}@{pin.version}' does not match any known pack release",
                    field="id",
                    combination=state.combination,
                    blocking_refs=(pin.format_ref(),),
                )
            )
            return
        _resolve_accepted_nested_pack_pin(
            pin,
            accepted_pack,
            pin_path,
            depth,
            state,
            mods_by_id=mods_by_id,
            mods_by_id_version=mods_by_id_version,
            mod_origin_by_id=mod_origin_by_id,
            withdrawn_releases=withdrawn_releases,
            unrepresentable_releases=unrepresentable_releases,
        )
        return

    origin_mismatch = False
    if pin.reviewed_origin.repository != target_pack.reviewed_origin.repository:
        state.errors.append(
            PackChoiceValidationError(
                pin_path,
                "competing_origin",
                f"nested pack '{pin.pack_id}@{pin.version}' repository {pin.reviewed_origin.repository!r} "
                f"does not match reviewed repository {target_pack.reviewed_origin.repository!r}",
                field="reviewed_origin.repository",
                combination=state.combination,
                blocking_refs=(pin.format_ref(),),
            )
        )
        origin_mismatch = True
    if (
        pin.reviewed_origin.commit != target_pack.reviewed_origin.commit
        or pin.reviewed_origin.subdir != target_pack.reviewed_origin.subdir
    ):
        state.errors.append(
            PackChoiceValidationError(
                pin_path,
                "nested_pack_origin_mismatch",
                f"nested pack '{pin.pack_id}@{pin.version}' origin pin does not match target pack origin",
                field="reviewed_origin",
                combination=state.combination,
                blocking_refs=(pin.format_ref(),),
            )
        )
        origin_mismatch = True
    if origin_mismatch:
        return

    selected_choice_id = (
        pin.choice_id if pin.choice_id is not None else target_pack.default_choice
    )
    target_choice = target_pack.choice_by_id(selected_choice_id)
    if target_choice is None:
        state.errors.append(
            PackChoiceValidationError(
                pin_path,
                "unknown_nested_choice",
                f"nested pack '{pin.pack_id}@{pin.version}' has no advertised choice {selected_choice_id!r}",
                field="choice",
                combination=state.combination,
                blocking_refs=(f"pack:{pin.pack_id}@{pin.version}#{selected_choice_id}",),
            )
        )
        return

    resolved_nested = ResolvedNestedPin(
        pack_id=target_pack.pack_id,
        version=target_pack.version,
        reviewed_origin=target_pack.reviewed_origin,
        choice_id=selected_choice_id,
    )

    previous_nested = state.expanded_packs.get(target_pack.pack_id)
    if previous_nested is not None:
        if previous_nested != resolved_nested:
            state.errors.append(
                PackChoiceValidationError(
                    pin_path,
                    "conflicting_nested_pack",
                    f"conflicting nested pack pins for '{target_pack.pack_id}': "
                    f"{previous_nested.format_ref()} vs {resolved_nested.format_ref()}",
                    field="id",
                    combination=state.combination,
                    blocking_refs=(previous_nested.format_ref(), resolved_nested.format_ref()),
                )
            )
        return

    if target_pack.pack_id in CANDIDATE_AUTHORITY_KEYS:
        state.errors.append(
            PackChoiceValidationError(
                pin_path,
                "self_claimed_authority",
                f"nested pack id '{target_pack.pack_id}' cannot be used as a nested_settings key",
                field="id",
                combination=state.combination,
                blocking_refs=(resolved_nested.format_ref(),),
            )
        )
        return
    if target_pack.pack_id in DYNAMIC_CHOICE_KEYS:
        state.errors.append(
            PackChoiceValidationError(
                pin_path,
                "dynamic_choice_forbidden",
                f"nested pack id '{target_pack.pack_id}' cannot be used as a nested_settings key",
                field="id",
                combination=state.combination,
                blocking_refs=(resolved_nested.format_ref(),),
            )
        )
        return
    if len(state.nested_pins) >= MAX_NESTED_PINS:
        state.errors.append(
            PackChoiceValidationError(
                pin_path,
                "expansion_limit_exceeded",
                f"combination exceeded maximum nested pack pins ({MAX_NESTED_PINS})",
                combination=state.combination,
                blocking_refs=(resolved_nested.format_ref(),),
            )
        )
        return
    if (
        target_pack.pack_id not in state.nested_settings
        and len(state.nested_settings) >= MAX_NESTED_SETTINGS_GROUPS
    ):
        state.errors.append(
            PackChoiceValidationError(
                pin_path,
                "expansion_limit_exceeded",
                f"combination exceeded maximum nested_settings groups ({MAX_NESTED_SETTINGS_GROUPS})",
                combination=state.combination,
                blocking_refs=(resolved_nested.format_ref(),),
            )
        )
        return

    state.expanded_packs[target_pack.pack_id] = resolved_nested
    state.nested_pins.append(resolved_nested)

    merged_nested_settings = dict(target_pack.presets)
    merged_nested_settings.update(target_choice.settings)
    state.nested_settings[target_pack.pack_id] = tuple(sorted(merged_nested_settings.items()))

    state.active_pack_ids.add(target_pack.pack_id)
    state.active_chain.append(resolved_nested.format_ref())
    try:
        _expand_pack_choice(
            target_pack,
            target_choice,
            f"nested({target_pack.pack_id}@{target_pack.version})",
            depth + 1,
            state,
            packs_by_release=packs_by_release,
            history_by_release=history_by_release,
            mods_by_id=mods_by_id,
            mods_by_id_version=mods_by_id_version,
            mod_origin_by_id=mod_origin_by_id,
            withdrawn_releases=withdrawn_releases,
            unrepresentable_releases=unrepresentable_releases,
        )
    finally:
        state.active_chain.pop()
        state.active_pack_ids.remove(target_pack.pack_id)


def _resolve_accepted_nested_pack_pin(
    pin: NestedPackPin,
    accepted_pack: ResolvedPackChoices,
    pin_path: str,
    depth: int,
    state: _ExpansionState,
    *,
    mods_by_id: Mapping[str, list[ReviewedModRelease]],
    mods_by_id_version: Mapping[tuple[str, str], ReviewedModRelease],
    mod_origin_by_id: Mapping[str, str],
    withdrawn_releases: frozenset[tuple[str, str]],
    unrepresentable_releases: frozenset[tuple[str, str]] = frozenset(),
) -> None:
    if depth + 1 > MAX_EXPANSION_DEPTH:
        state.errors.append(
            PackChoiceValidationError(
                pin_path,
                "expansion_depth_exceeded",
                f"nested pack expansion exceeded maximum depth of {MAX_EXPANSION_DEPTH}",
                combination=state.combination,
                blocking_refs=tuple([*state.active_chain, pin.format_ref()]),
            )
        )
        return

    origin_mismatch = False
    if pin.reviewed_origin.repository != accepted_pack.reviewed_origin.repository:
        state.errors.append(
            PackChoiceValidationError(
                pin_path,
                "competing_origin",
                f"nested pack '{pin.pack_id}@{pin.version}' repository {pin.reviewed_origin.repository!r} "
                f"does not match accepted repository {accepted_pack.reviewed_origin.repository!r}",
                field="reviewed_origin.repository",
                combination=state.combination,
                blocking_refs=(pin.format_ref(),),
            )
        )
        origin_mismatch = True
    if (
        pin.reviewed_origin.commit != accepted_pack.reviewed_origin.commit
        or pin.reviewed_origin.subdir != accepted_pack.reviewed_origin.subdir
    ):
        state.errors.append(
            PackChoiceValidationError(
                pin_path,
                "nested_pack_origin_mismatch",
                f"nested pack '{pin.pack_id}@{pin.version}' origin pin does not match accepted pack origin",
                field="reviewed_origin",
                combination=state.combination,
                blocking_refs=(pin.format_ref(),),
            )
        )
        origin_mismatch = True
    if origin_mismatch:
        return

    selected_choice_id = (
        pin.choice_id if pin.choice_id is not None else accepted_pack.default_choice
    )
    accepted_choice = accepted_pack.choice_map().get(selected_choice_id)
    if accepted_choice is None:
        state.errors.append(
            PackChoiceValidationError(
                pin_path,
                "unknown_nested_choice",
                f"accepted nested pack '{pin.pack_id}@{pin.version}' has no choice {selected_choice_id!r}",
                field="choice",
                combination=state.combination,
                blocking_refs=(f"pack:{pin.pack_id}@{pin.version}#{selected_choice_id}",),
            )
        )
        return

    resolved_nested = ResolvedNestedPin(
        pack_id=accepted_pack.pack_id,
        version=accepted_pack.version,
        reviewed_origin=accepted_pack.reviewed_origin,
        choice_id=selected_choice_id,
    )
    previous_nested = state.expanded_packs.get(accepted_pack.pack_id)
    if previous_nested is not None:
        if previous_nested != resolved_nested:
            state.errors.append(
                PackChoiceValidationError(
                    pin_path,
                    "conflicting_nested_pack",
                    f"conflicting nested pack pins for '{accepted_pack.pack_id}': "
                    f"{previous_nested.format_ref()} vs {resolved_nested.format_ref()}",
                    field="id",
                    combination=state.combination,
                    blocking_refs=(previous_nested.format_ref(), resolved_nested.format_ref()),
                )
            )
        return

    if accepted_pack.pack_id in CANDIDATE_AUTHORITY_KEYS:
        state.errors.append(
            PackChoiceValidationError(
                pin_path,
                "self_claimed_authority",
                f"nested pack id '{accepted_pack.pack_id}' cannot be used as a nested_settings key",
                field="id",
                combination=state.combination,
                blocking_refs=(resolved_nested.format_ref(),),
            )
        )
        return
    if accepted_pack.pack_id in DYNAMIC_CHOICE_KEYS:
        state.errors.append(
            PackChoiceValidationError(
                pin_path,
                "dynamic_choice_forbidden",
                f"nested pack id '{accepted_pack.pack_id}' cannot be used as a nested_settings key",
                field="id",
                combination=state.combination,
                blocking_refs=(resolved_nested.format_ref(),),
            )
        )
        return
    if len(state.nested_pins) >= MAX_NESTED_PINS:
        state.errors.append(
            PackChoiceValidationError(
                pin_path,
                "expansion_limit_exceeded",
                f"combination exceeded maximum nested pack pins ({MAX_NESTED_PINS})",
                combination=state.combination,
                blocking_refs=(resolved_nested.format_ref(),),
            )
        )
        return
    if (
        accepted_pack.pack_id not in state.nested_settings
        and len(state.nested_settings) >= MAX_NESTED_SETTINGS_GROUPS
    ):
        state.errors.append(
            PackChoiceValidationError(
                pin_path,
                "expansion_limit_exceeded",
                f"combination exceeded maximum nested_settings groups ({MAX_NESTED_SETTINGS_GROUPS})",
                combination=state.combination,
                blocking_refs=(resolved_nested.format_ref(),),
            )
        )
        return

    state.expanded_packs[accepted_pack.pack_id] = resolved_nested
    state.nested_pins.append(resolved_nested)
    existing_pack_settings = state.nested_settings.get(accepted_pack.pack_id)
    if existing_pack_settings is not None and not _settings_tuples_equal(
        existing_pack_settings, accepted_choice.settings
    ):
        state.errors.append(
            PackChoiceValidationError(
                pin_path,
                "conflicting_nested_setting",
                f"conflicting nested_settings for '{accepted_pack.pack_id}' in '{state.combination}'",
                field=f"nested_settings.{accepted_pack.pack_id}",
                combination=state.combination,
                blocking_refs=(resolved_nested.format_ref(),),
            )
        )
        return
    state.nested_settings[accepted_pack.pack_id] = accepted_choice.settings

    for nested_pin in accepted_choice.nested_pins:
        if nested_pin.pack_id in state.active_pack_ids:
            cycle_refs = tuple([*state.active_chain, resolved_nested.format_ref(), nested_pin.format_ref()])
            state.errors.append(
                PackChoiceValidationError(
                    pin_path,
                    "pack_cycle",
                    f"cyclic nested pack dependency involving '{nested_pin.pack_id}'",
                    field="id",
                    combination=state.combination,
                    blocking_refs=cycle_refs,
                )
            )
            continue
        if nested_pin.pack_id in CANDIDATE_AUTHORITY_KEYS:
            state.errors.append(
                PackChoiceValidationError(
                    pin_path,
                    "self_claimed_authority",
                    f"nested pack id '{nested_pin.pack_id}' cannot be used as a nested_settings key",
                    field="id",
                    combination=state.combination,
                    blocking_refs=(nested_pin.format_ref(),),
                )
            )
            continue
        if nested_pin.pack_id in DYNAMIC_CHOICE_KEYS:
            state.errors.append(
                PackChoiceValidationError(
                    pin_path,
                    "dynamic_choice_forbidden",
                    f"nested pack id '{nested_pin.pack_id}' cannot be used as a nested_settings key",
                    field="id",
                    combination=state.combination,
                    blocking_refs=(nested_pin.format_ref(),),
                )
            )
            continue
        existing_nested = state.expanded_packs.get(nested_pin.pack_id)
        if existing_nested is not None:
            if existing_nested != nested_pin:
                state.errors.append(
                    PackChoiceValidationError(
                        pin_path,
                        "conflicting_nested_pack",
                        f"conflicting nested pack pins for '{nested_pin.pack_id}': "
                        f"{existing_nested.format_ref()} vs {nested_pin.format_ref()}",
                        field="id",
                        combination=state.combination,
                        blocking_refs=(existing_nested.format_ref(), nested_pin.format_ref()),
                    )
                )
            continue
        if len(state.nested_pins) >= MAX_NESTED_PINS:
            state.errors.append(
                PackChoiceValidationError(
                    pin_path,
                    "expansion_limit_exceeded",
                    f"combination exceeded maximum nested pack pins ({MAX_NESTED_PINS})",
                    combination=state.combination,
                    blocking_refs=(nested_pin.format_ref(),),
                )
            )
            break
        state.expanded_packs[nested_pin.pack_id] = nested_pin
        state.nested_pins.append(nested_pin)

    for sub_pack_id, sub_settings in accepted_choice.nested_settings:
        if sub_pack_id not in state.expanded_packs:
            state.errors.append(
                PackChoiceValidationError(
                    pin_path,
                    "orphan_nested_setting",
                    f"nested_settings contains entries for unselected pack '{sub_pack_id}'",
                    field=f"nested_settings.{sub_pack_id}",
                    combination=state.combination,
                    blocking_refs=(f"nested_settings:{sub_pack_id}",),
                )
            )
            continue
        existing_sub_settings = state.nested_settings.get(sub_pack_id)
        if existing_sub_settings is not None:
            if not _settings_tuples_equal(existing_sub_settings, sub_settings):
                state.errors.append(
                    PackChoiceValidationError(
                        pin_path,
                        "conflicting_nested_setting",
                        f"conflicting nested_settings for '{sub_pack_id}' in '{state.combination}'",
                        field=f"nested_settings.{sub_pack_id}",
                        combination=state.combination,
                        blocking_refs=(sub_pack_id,),
                    )
                )
            continue
        if len(state.nested_settings) >= MAX_NESTED_SETTINGS_GROUPS:
            state.errors.append(
                PackChoiceValidationError(
                    pin_path,
                    "expansion_limit_exceeded",
                    f"combination exceeded maximum nested_settings groups ({MAX_NESTED_SETTINGS_GROUPS})",
                    combination=state.combination,
                    blocking_refs=(sub_pack_id,),
                )
            )
            break
        state.nested_settings[sub_pack_id] = sub_settings

    for index, member_pin in enumerate(accepted_choice.members):
        state.visits += 1
        if state.visits > MAX_EXPANSION_VISITS:
            state.errors.append(
                PackChoiceValidationError(
                    pin_path,
                    "expansion_limit_exceeded",
                    f"combination expansion exceeded maximum pin visits ({MAX_EXPANSION_VISITS})",
                    combination=state.combination,
                    blocking_refs=tuple(state.active_chain),
                )
            )
            return
        _resolve_mod_pin(
            member_pin,
            f"accepted({accepted_pack.pack_id}@{accepted_pack.version}).members[{index}]",
            state,
            mods_by_id=mods_by_id,
            mods_by_id_version=mods_by_id_version,
            mod_origin_by_id=mod_origin_by_id,
            withdrawn_releases=withdrawn_releases,
            unrepresentable_releases=unrepresentable_releases,
        )


def _detect_pinned_member_cycle(
    resolved_members: Sequence[PackMemberPin],
    mods_by_id_version: Mapping[tuple[str, str], ReviewedModRelease],
) -> tuple[str, ...] | None:
    pinned_deps: dict[str, tuple[str, ...]] = {}
    for member in resolved_members:
        reviewed_release = mods_by_id_version.get((member.member_id, member.version))
        if reviewed_release is not None:
            pinned_deps[member.member_id] = reviewed_release.required_mod_ids

    visit_state: dict[str, int] = {}
    traversal_stack: list[str] = []

    def visit(current_id: str) -> tuple[str, ...] | None:
        visit_state[current_id] = 1
        traversal_stack.append(current_id)
        for dependency_id in pinned_deps[current_id]:
            if dependency_id not in pinned_deps:
                continue
            dependency_state = visit_state.get(dependency_id, 0)
            if dependency_state == 1:
                cycle_start = traversal_stack.index(dependency_id)
                return tuple(traversal_stack[cycle_start:] + [dependency_id])
            if dependency_state == 0:
                found_cycle = visit(dependency_id)
                if found_cycle is not None:
                    return found_cycle
        traversal_stack.pop()
        visit_state[current_id] = 2
        return None

    for candidate_id in sorted(pinned_deps):
        if visit_state.get(candidate_id, 0) == 0:
            found_cycle = visit(candidate_id)
            if found_cycle is not None:
                return found_cycle
    return None


def _validate_choice_member_dependencies(
    resolved_members: Sequence[PackMemberPin],
    resolved_by_id: Mapping[str, PackMemberPin],
    pack_path: str,
    combination: str,
    mods_by_id_version: Mapping[tuple[str, str], ReviewedModRelease],
    ranged_requires_by_release: Mapping[tuple[str, str], tuple[tuple[str, str], ...]],
    errors: list[PackChoiceValidationError],
) -> None:
    for member in resolved_members:
        release_key = (member.member_id, member.version)
        reviewed_release = mods_by_id_version.get(release_key)
        if reviewed_release is None:
            continue

        ranged_map = dict(reviewed_release.ranged_requires)
        for ranged_dep_id, raw_range in ranged_requires_by_release.get(release_key, ()):
            ranged_map.setdefault(ranged_dep_id, raw_range)
        checked_deps: set[str] = set()
        declared_dep_ids = list(reviewed_release.required_mod_ids)
        for ranged_dep_id in ranged_map:
            if ranged_dep_id not in declared_dep_ids:
                declared_dep_ids.append(ranged_dep_id)

        for required_mod in declared_dep_ids:
            if required_mod in checked_deps:
                continue
            checked_deps.add(required_mod)

            pinned_dep = resolved_by_id.get(required_mod)
            if pinned_dep is None:
                errors.append(
                    PackChoiceValidationError(
                        pack_path,
                        "unresolved_mod_dependency",
                        f"resolved member '{member.member_id}@{member.version}' requires '{required_mod}', which is absent from '{combination}'",
                        field="members",
                        combination=combination,
                        blocking_refs=(
                            f"mod:{member.member_id}@{member.version}",
                            f"mod:{required_mod}",
                        ),
                    )
                )
                continue

            raw_range = ranged_map.get(required_mod)
            if raw_range is None:
                continue
            parsed_range = parse_release_version_range(raw_range)
            parsed_dep_version = parse_canonical_version(pinned_dep.version)
            if (
                not isinstance(parsed_range, ReleaseVersionRange)
                or parsed_dep_version is None
                or not parsed_range.contains(parsed_dep_version)
            ):
                errors.append(
                    PackChoiceValidationError(
                        pack_path,
                        "incompatible_member_range",
                        f"resolved member '{member.member_id}@{member.version}' requires '{required_mod}' matching "
                        f"{raw_range!r}, but '{combination}' pins '{required_mod}@{pinned_dep.version}'",
                        field="members",
                        combination=combination,
                        blocking_refs=(
                            f"mod:{member.member_id}@{member.version}",
                            f"mod:{required_mod}@{pinned_dep.version}",
                        ),
                    )
                )

    cycle_ids = _detect_pinned_member_cycle(resolved_members, mods_by_id_version)
    if cycle_ids is not None:
        cycle_refs = tuple(
            f"mod:{cycle_mod_id}@{resolved_by_id[cycle_mod_id].version}"
            for cycle_mod_id in cycle_ids
            if cycle_mod_id in resolved_by_id
        )
        errors.append(
            PackChoiceValidationError(
                pack_path,
                "pack_member_dependency_cycle",
                f"combination '{combination}' pins a cyclic mod dependency closure: {' -> '.join(cycle_ids)}",
                field="members",
                combination=combination,
                blocking_refs=cycle_refs,
            )
        )


def _resolve_pack_all_choices(
    pack: NestedPackDefinition,
    pack_path: str,
    *,
    packs_by_release: Mapping[tuple[str, str], NestedPackDefinition],
    history_by_release: Mapping[tuple[str, str], ResolvedPackChoices],
    mods_by_id: Mapping[str, list[ReviewedModRelease]],
    mods_by_id_version: Mapping[tuple[str, str], ReviewedModRelease],
    mod_origin_by_id: Mapping[str, str],
    withdrawn_releases: frozenset[tuple[str, str]],
    unrepresentable_releases: frozenset[tuple[str, str]] = frozenset(),
    ranged_requires_by_release: Mapping[
        tuple[str, str], tuple[tuple[str, str], ...]
    ] = MappingProxyType({}),
    errors: list[PackChoiceValidationError],
) -> ResolvedPackChoices | None:
    resolved_choices: list[ResolvedChoiceSelection] = []
    start_errors = len(errors)

    for choice in pack.choices:
        combination = f"{pack.pack_id}@{pack.version}#{choice.choice_id}"
        root_ref = f"pack:{combination}"
        state = _ExpansionState(
            combination=combination,
            visits=0,
            resolved_members=[],
            resolved_by_id={},
            resolved_source_ref={},
            nested_pins=[],
            expanded_packs={},
            nested_settings={},
            exclusions=[],
            mutually_exclusive_groups=[],
            active_pack_ids={pack.pack_id},
            active_chain=[root_ref],
            errors=[],
        )
        _expand_pack_choice(
            pack,
            choice,
            pack_path,
            0,
            state,
            packs_by_release=packs_by_release,
            history_by_release=history_by_release,
            mods_by_id=mods_by_id,
            mods_by_id_version=mods_by_id_version,
            mod_origin_by_id=mod_origin_by_id,
            withdrawn_releases=withdrawn_releases,
            unrepresentable_releases=unrepresentable_releases,
        )

        if not state.errors and len(state.resolved_members) == 0:
            state.errors.append(
                PackChoiceValidationError(
                    pack_path,
                    "empty_combination",
                    f"choice '{choice.choice_id}' resolves to zero mod releases",
                    field="members",
                    combination=combination,
                    blocking_refs=(root_ref,),
                )
            )

        present_ids = set(state.resolved_by_id) | set(state.expanded_packs) | {pack.pack_id}
        _validate_choice_member_dependencies(
            state.resolved_members,
            state.resolved_by_id,
            pack_path,
            combination,
            mods_by_id_version,
            ranged_requires_by_release,
            state.errors,
        )

        for excluder_ref, excluded_id in state.exclusions:
            if excluded_id in present_ids:
                state.errors.append(
                    PackChoiceValidationError(
                        pack_path,
                        "exclusion_conflict",
                        f"'{excluder_ref}' excludes '{excluded_id}', which is present in '{combination}'",
                        field="excludes",
                        combination=combination,
                        blocking_refs=(excluder_ref, excluded_id),
                    )
                )

        for source_ref, group_ids in state.mutually_exclusive_groups:
            active_in_group = tuple(
                item_id for item_id in group_ids if item_id in present_ids
            )
            if len(active_in_group) >= 2:
                state.errors.append(
                    PackChoiceValidationError(
                        pack_path,
                        "mutually_exclusive_conflict",
                        f"mutually exclusive items {list(active_in_group)} both appear in '{combination}' (declared by {source_ref})",
                        field="mutually_exclusive",
                        combination=combination,
                        blocking_refs=active_in_group,
                    )
                )

        effective_settings = _merge_effective_choice_settings(
            pack.presets,
            choice.settings,
            pack_path=pack_path,
            combination=combination,
            root_ref=root_ref,
            errors=state.errors,
        )
        resolved_nested_settings = tuple(sorted(state.nested_settings.items()))
        _validate_projected_profile_settings(
            effective_settings,
            resolved_nested_settings,
            path=pack_path,
            combination=combination,
            root_ref=root_ref,
            errors=state.errors,
        )

        if state.errors:
            errors.extend(state.errors)
            continue

        resolved_choices.append(
            ResolvedChoiceSelection(
                choice_id=choice.choice_id,
                members=tuple(state.resolved_members),
                settings=effective_settings,
                nested_pins=tuple(state.nested_pins),
                nested_settings=resolved_nested_settings,
                label=choice.label,
            )
        )

    if len(errors) != start_errors:
        return None

    return ResolvedPackChoices(
        pack_id=pack.pack_id,
        version=pack.version,
        name=pack.name,
        reviewed_origin=pack.reviewed_origin,
        default_choice=pack.default_choice,
        choices=tuple(sorted(resolved_choices, key=lambda item: item.choice_id)),
        description=pack.description,
        authors=pack.authors,
    )


def _compare_choice_against_history(
    pack_id: str,
    version: str,
    candidate_choice: ResolvedChoiceSelection,
    accepted_choice: ResolvedChoiceSelection,
    path: str,
    errors: list[PackChoiceValidationError],
) -> None:
    combination = f"{pack_id}@{version}#{accepted_choice.choice_id}"

    accepted_ids = [member.member_id for member in accepted_choice.members]
    candidate_ids = [member.member_id for member in candidate_choice.members]
    if set(accepted_ids) != set(candidate_ids):
        added = sorted(set(candidate_ids) - set(accepted_ids))
        removed = sorted(set(accepted_ids) - set(candidate_ids))
        details: list[str] = []
        if added:
            details.append(f"added={added}")
        if removed:
            details.append(f"removed={removed}")
        errors.append(
            PackChoiceValidationError(
                path,
                "history_member_set_changed",
                f"accepted combination '{combination}' member set changed ({', '.join(details)})",
                field="members",
                combination=combination,
                blocking_refs=tuple(added + removed),
            )
        )
    elif accepted_ids != candidate_ids:
        errors.append(
            PackChoiceValidationError(
                path,
                "history_member_order_changed",
                f"accepted combination '{combination}' member order changed from {accepted_ids} to {candidate_ids}",
                field="members",
                combination=combination,
                blocking_refs=tuple(candidate_ids),
            )
        )

    accepted_by_id = {member.member_id: member for member in accepted_choice.members}
    candidate_by_id = {member.member_id: member for member in candidate_choice.members}
    for member_id in accepted_ids:
        if member_id not in candidate_by_id:
            continue
        baseline_member = accepted_by_id[member_id]
        candidate_member = candidate_by_id[member_id]
        if candidate_member.version != baseline_member.version:
            errors.append(
                PackChoiceValidationError(
                    path,
                    "history_member_version_changed",
                    f"accepted combination '{combination}' member '{member_id}' version changed "
                    f"from {baseline_member.version!r} to {candidate_member.version!r}",
                    field=f"members.{member_id}.version",
                    combination=combination,
                    blocking_refs=(
                        f"mod:{member_id}@{baseline_member.version}",
                        f"mod:{member_id}@{candidate_member.version}",
                    ),
                )
            )
        if candidate_member.reviewed_origin.repository != baseline_member.reviewed_origin.repository:
            errors.append(
                PackChoiceValidationError(
                    path,
                    "competing_origin",
                    f"accepted combination '{combination}' member '{member_id}' repository redirected "
                    f"from {baseline_member.reviewed_origin.repository!r} to {candidate_member.reviewed_origin.repository!r}",
                    field=f"members.{member_id}.reviewed_origin.repository",
                    combination=combination,
                    blocking_refs=(member_id,),
                )
            )
            errors.append(
                PackChoiceValidationError(
                    path,
                    "history_member_origin_changed",
                    f"accepted combination '{combination}' member '{member_id}' repository changed",
                    field=f"members.{member_id}.reviewed_origin.repository",
                    combination=combination,
                    blocking_refs=(member_id,),
                )
            )
        if (
            candidate_member.reviewed_origin.commit != baseline_member.reviewed_origin.commit
            or candidate_member.reviewed_origin.subdir != baseline_member.reviewed_origin.subdir
        ):
            errors.append(
                PackChoiceValidationError(
                    path,
                    "history_member_origin_changed",
                    f"accepted combination '{combination}' member '{member_id}' origin pin changed",
                    field=f"members.{member_id}.reviewed_origin",
                    combination=combination,
                    blocking_refs=(member_id,),
                )
            )
        if candidate_member.sha256 != baseline_member.sha256:
            errors.append(
                PackChoiceValidationError(
                    path,
                    "history_member_digest_changed",
                    f"accepted combination '{combination}' member '{member_id}' sha256 changed "
                    f"from {baseline_member.sha256!r} to {candidate_member.sha256!r}",
                    field=f"members.{member_id}.sha256",
                    combination=combination,
                    blocking_refs=(member_id,),
                )
            )

    if candidate_choice.nested_pins != accepted_choice.nested_pins:
        blocking_nested = tuple(
            pin.format_ref()
            for pin in (
                set(accepted_choice.nested_pins) ^ set(candidate_choice.nested_pins)
            )
        )
        if not blocking_nested:
            blocking_nested = tuple(pin.format_ref() for pin in candidate_choice.nested_pins)
        errors.append(
            PackChoiceValidationError(
                path,
                "history_nested_pin_changed",
                f"accepted combination '{combination}' nested pack pins changed under existing version",
                field="nested_pins",
                combination=combination,
                blocking_refs=tuple(sorted(blocking_nested)),
            )
        )

    _compare_settings_map(
        combination,
        path,
        "settings",
        accepted_choice.settings_dict(),
        candidate_choice.settings_dict(),
        errors,
    )

    accepted_nested_settings = accepted_choice.nested_settings_dict()
    candidate_nested_settings = candidate_choice.nested_settings_dict()
    for nested_pack_id in sorted(
        set(accepted_nested_settings) | set(candidate_nested_settings)
    ):
        if nested_pack_id not in accepted_nested_settings:
            errors.append(
                PackChoiceValidationError(
                    path,
                    "history_setting_changed",
                    f"accepted combination '{combination}' added nested_settings group '{nested_pack_id}'",
                    field=f"nested_settings.{nested_pack_id}",
                    combination=combination,
                    blocking_refs=(nested_pack_id,),
                )
            )
            continue
        if nested_pack_id not in candidate_nested_settings:
            errors.append(
                PackChoiceValidationError(
                    path,
                    "history_setting_changed",
                    f"accepted combination '{combination}' removed nested_settings group '{nested_pack_id}'",
                    field=f"nested_settings.{nested_pack_id}",
                    combination=combination,
                    blocking_refs=(nested_pack_id,),
                )
            )
            continue
        _compare_settings_map(
            combination,
            path,
            f"nested_settings.{nested_pack_id}",
            accepted_nested_settings[nested_pack_id],
            candidate_nested_settings[nested_pack_id],
            errors,
        )


def _compare_settings_map(
    combination: str,
    path: str,
    prefix: str,
    accepted_settings: Mapping[str, PresetValue],
    candidate_settings: Mapping[str, PresetValue],
    errors: list[PackChoiceValidationError],
) -> None:
    for setting_key in sorted(set(accepted_settings) | set(candidate_settings)):
        if setting_key not in accepted_settings:
            errors.append(
                PackChoiceValidationError(
                    path,
                    "history_setting_changed",
                    f"accepted combination '{combination}' added setting '{prefix}.{setting_key}'={candidate_settings[setting_key]!r}",
                    field=f"{prefix}.{setting_key}",
                    combination=combination,
                    blocking_refs=(setting_key,),
                )
            )
            continue
        if setting_key not in candidate_settings:
            errors.append(
                PackChoiceValidationError(
                    path,
                    "history_setting_changed",
                    f"accepted combination '{combination}' removed setting '{prefix}.{setting_key}'",
                    field=f"{prefix}.{setting_key}",
                    combination=combination,
                    blocking_refs=(setting_key,),
                )
            )
            continue
        baseline_val = accepted_settings[setting_key]
        candidate_val = candidate_settings[setting_key]
        if (type(baseline_val), baseline_val) != (type(candidate_val), candidate_val):
            errors.append(
                PackChoiceValidationError(
                    path,
                    "history_setting_changed",
                    f"accepted combination '{combination}' setting '{prefix}.{setting_key}' changed "
                    f"from {baseline_val!r} to {candidate_val!r}",
                    field=f"{prefix}.{setting_key}",
                    combination=combination,
                    blocking_refs=(setting_key,),
                )
            )


def _compare_pack_against_history(
    candidate: ResolvedPackChoices,
    accepted: ResolvedPackChoices,
    path: str,
    errors: list[PackChoiceValidationError],
) -> None:
    if candidate.reviewed_origin.repository != accepted.reviewed_origin.repository:
        errors.append(
            PackChoiceValidationError(
                path,
                "competing_origin",
                f"accepted pack '{accepted.pack_id}@{accepted.version}' belongs to reviewed repository "
                f"{accepted.reviewed_origin.repository!r}, cannot replace with {candidate.reviewed_origin.repository!r}",
                field="reviewed_origin.repository",
                blocking_refs=(f"pack:{accepted.pack_id}@{accepted.version}",),
            )
        )
    if (
        candidate.reviewed_origin.commit != accepted.reviewed_origin.commit
        or candidate.reviewed_origin.subdir != accepted.reviewed_origin.subdir
    ):
        errors.append(
            PackChoiceValidationError(
                path,
                "history_pack_origin_changed",
                f"accepted pack '{accepted.pack_id}@{accepted.version}' origin pin changed",
                field="reviewed_origin",
                blocking_refs=(f"pack:{accepted.pack_id}@{accepted.version}",),
            )
        )
    if candidate.default_choice != accepted.default_choice:
        errors.append(
            PackChoiceValidationError(
                path,
                "history_default_choice_changed",
                f"accepted pack '{accepted.pack_id}@{accepted.version}' default_choice changed "
                f"from {accepted.default_choice!r} to {candidate.default_choice!r}",
                field="default_choice",
                blocking_refs=(accepted.default_choice, candidate.default_choice),
            )
        )

    accepted_choices = accepted.choice_map()
    candidate_choices = candidate.choice_map()
    if set(accepted_choices) != set(candidate_choices):
        added = sorted(set(candidate_choices) - set(accepted_choices))
        removed = sorted(set(accepted_choices) - set(candidate_choices))
        parts: list[str] = []
        if added:
            parts.append(f"added={added}")
        if removed:
            parts.append(f"removed={removed}")
        errors.append(
            PackChoiceValidationError(
                path,
                "history_choice_set_changed",
                f"accepted pack '{accepted.pack_id}@{accepted.version}' advertised choices changed ({', '.join(parts)})",
                field="choices",
                blocking_refs=tuple(added + removed),
            )
        )

    for choice_id in sorted(set(accepted_choices) & set(candidate_choices)):
        _compare_choice_against_history(
            accepted.pack_id,
            accepted.version,
            candidate_choices[choice_id],
            accepted_choices[choice_id],
            path,
            errors,
        )


def _cross_check_defaults_with_flat_pack_checker(
    reviewed_mods: Sequence[ReviewedModRelease],
    resolved_packs: Sequence[ResolvedPackChoices],
    accepted_history: AcceptedPackChoicesHistory | None,
    reviewed_pack_origins: Mapping[str, str] | None,
    errors: list[PackChoiceValidationError],
) -> None:
    flat_candidates = [pack.to_flat_default_dict() for pack in resolved_packs]
    flat_baseline = None
    if accepted_history is not None:
        raw_flat_baseline: dict[str, object] = {
            "packs": [pack.to_flat_default_dict() for pack in accepted_history.packs],
            "approved_origins": accepted_history.origin_map(),
        }
        parsed_flat, baseline_errors = parse_accepted_baseline(raw_flat_baseline)
        if baseline_errors:
            for baseline_error in baseline_errors:
                errors.append(
                    PackChoiceValidationError(
                        baseline_error.path,
                        f"flat_default_{baseline_error.code}",
                        baseline_error.message,
                        field=baseline_error.field,
                    )
                )
            return
        flat_baseline = parsed_flat

    flat_result = check_pack_defaults(
        reviewed_mods=reviewed_mods,
        candidate_packs=flat_candidates,
        accepted_baseline=flat_baseline,
        reviewed_pack_origins=reviewed_pack_origins,
    )
    for flat_error in flat_result.errors:
        errors.append(
            PackChoiceValidationError(
                flat_error.path,
                f"flat_default_{flat_error.code}",
                flat_error.message,
                field=flat_error.field,
            )
        )


def _validate_carried_forward_history_packs(
    history_by_release: Mapping[tuple[str, str], ResolvedPackChoices],
    packs_by_release: Mapping[tuple[str, str], NestedPackDefinition],
    *,
    mods_by_id: Mapping[str, list[ReviewedModRelease]],
    mods_by_id_version: Mapping[tuple[str, str], ReviewedModRelease],
    mod_origin_by_id: Mapping[str, str],
    withdrawn_releases: frozenset[tuple[str, str]],
    unrepresentable_releases: frozenset[tuple[str, str]],
    ranged_requires_by_release: Mapping[tuple[str, str], tuple[tuple[str, str], ...]],
    require_catalog_presence: bool,
    errors: list[PackChoiceValidationError],
) -> None:
    for release_key, accepted_pack in sorted(history_by_release.items()):
        if release_key in packs_by_release:
            continue
        accepted_path = f"accepted_history.{accepted_pack.pack_id}@{accepted_pack.version}"
        for choice in accepted_pack.choices:
            combination = f"{accepted_pack.pack_id}@{accepted_pack.version}#{choice.choice_id}"
            for member_index, member in enumerate(choice.members):
                member_path = f"{accepted_path}.choices.{choice.choice_id}.members[{member_index}]"
                member_key = (member.member_id, member.version)
                if member_key in withdrawn_releases:
                    errors.append(
                        PackChoiceValidationError(
                            member_path,
                            "withdrawn_member_release",
                            f"accepted choice member '{member.member_id}@{member.version}' is withdrawn in reviewed release history",
                            field="version",
                            combination=combination,
                            blocking_refs=(f"mod:{member.member_id}@{member.version}",),
                        )
                    )
                    continue
                if member_key in unrepresentable_releases:
                    errors.append(
                        PackChoiceValidationError(
                            member_path,
                            "unrepresentable_pack_member",
                            f"accepted choice member '{member.member_id}@{member.version}' carries technical semantics that cannot be represented without guessing",
                            field="version",
                            combination=combination,
                            blocking_refs=(f"mod:{member.member_id}@{member.version}",),
                        )
                    )
                    continue
                if member.member_id not in mods_by_id:
                    if require_catalog_presence:
                        errors.append(
                            PackChoiceValidationError(
                                member_path,
                                "unknown_member",
                                f"accepted choice member '{member.member_id}' does not match any reviewed mod",
                                field="id",
                                combination=combination,
                                blocking_refs=(f"mod:{member.member_id}@{member.version}",),
                            )
                        )
                    continue
                reviewed_repo = mod_origin_by_id[member.member_id]
                if member.reviewed_origin.repository != reviewed_repo:
                    errors.append(
                        PackChoiceValidationError(
                            member_path,
                            "competing_origin",
                            f"accepted choice member '{member.member_id}' repository {member.reviewed_origin.repository!r} "
                            f"does not match reviewed repository {reviewed_repo!r}",
                            field="reviewed_origin.repository",
                            combination=combination,
                            blocking_refs=(
                                _format_mod_pin_ref(member),
                                f"reviewed:{member.member_id}({reviewed_repo})",
                            ),
                        )
                    )
                    continue
                reviewed_release = mods_by_id_version.get(member_key)
                if reviewed_release is None:
                    if require_catalog_presence:
                        errors.append(
                            PackChoiceValidationError(
                                member_path,
                                "unknown_member_version",
                                f"accepted choice member '{member.member_id}@{member.version}' does not match any reviewed mod release",
                                field="version",
                                combination=combination,
                                blocking_refs=(f"mod:{member.member_id}@{member.version}",),
                            )
                        )
                    continue
                if (
                    member.reviewed_origin.commit != reviewed_release.reviewed_origin.commit
                    or member.reviewed_origin.subdir != reviewed_release.reviewed_origin.subdir
                ):
                    errors.append(
                        PackChoiceValidationError(
                            member_path,
                            "member_origin_mismatch",
                            f"accepted choice member '{member.member_id}@{member.version}' origin pin does not match reviewed history",
                            field="reviewed_origin",
                            combination=combination,
                            blocking_refs=(_format_mod_pin_ref(member),),
                        )
                    )
                if member.sha256 != reviewed_release.sha256:
                    errors.append(
                        PackChoiceValidationError(
                            member_path,
                            "member_digest_mismatch",
                            f"accepted choice member '{member.member_id}@{member.version}' sha256 does not match reviewed digest",
                            field="sha256",
                            combination=combination,
                            blocking_refs=(_format_mod_pin_ref(member),),
                        )
                    )

            resolved_by_id = {member.member_id: member for member in choice.members}
            _validate_choice_member_dependencies(
                choice.members,
                resolved_by_id,
                accepted_path,
                combination,
                mods_by_id_version,
                ranged_requires_by_release,
                errors,
            )
            _validate_projected_profile_settings(
                choice.settings,
                choice.nested_settings,
                path=accepted_path,
                combination=combination,
                root_ref=f"pack:{combination}",
                errors=errors,
            )


def _cross_check_resolved_nested_graphs(
    merged_packs: Mapping[tuple[str, str], ResolvedPackChoices],
    errors: list[PackChoiceValidationError],
) -> None:
    """Mirror Engine pack_selection.cpp cross_check_nested_graph over every resolved choice."""
    pack_repo_by_id: dict[str, str] = {}
    for pack in merged_packs.values():
        pack_repo_by_id.setdefault(pack.pack_id, pack.reviewed_origin.repository)

    ordered_packs = sorted(
        merged_packs.values(),
        key=lambda pack: (pack.pack_id, _version_sort_key(pack.version)),
    )
    for root_pack in ordered_packs:
        pack_path = f"packs.{root_pack.pack_id}@{root_pack.version}"
        for root_choice in root_pack.choices:
            combination = f"{root_pack.pack_id}@{root_pack.version}#{root_choice.choice_id}"
            root_ref = f"pack:{combination}"

            if len(root_choice.members) == 0:
                errors.append(
                    PackChoiceValidationError(
                        pack_path,
                        "empty_combination",
                        f"choice '{root_choice.choice_id}' resolves to zero mod releases",
                        field="members",
                        combination=combination,
                        blocking_refs=(root_ref,),
                    )
                )
                continue
            if len(root_choice.members) > MAX_RESOLVED_MEMBERS:
                errors.append(
                    PackChoiceValidationError(
                        pack_path,
                        "expansion_limit_exceeded",
                        f"combination exceeded maximum resolved session members ({MAX_RESOLVED_MEMBERS})",
                        field="members",
                        combination=combination,
                        blocking_refs=(root_ref,),
                    )
                )
                continue
            if len(root_choice.nested_pins) > MAX_NESTED_PINS:
                errors.append(
                    PackChoiceValidationError(
                        pack_path,
                        "expansion_limit_exceeded",
                        f"combination exceeded maximum nested pack pins ({MAX_NESTED_PINS})",
                        field="nested_pins",
                        combination=combination,
                        blocking_refs=(root_ref,),
                    )
                )
                continue
            if len(root_choice.nested_settings) > MAX_NESTED_SETTINGS_GROUPS:
                errors.append(
                    PackChoiceValidationError(
                        pack_path,
                        "expansion_limit_exceeded",
                        f"combination exceeded maximum nested_settings groups ({MAX_NESTED_SETTINGS_GROUPS})",
                        field="nested_settings",
                        combination=combination,
                        blocking_refs=(root_ref,),
                    )
                )
                continue

            parent_members_by_id = {
                member.member_id: member for member in root_choice.members
            }
            parent_nested_by_id: dict[str, ResolvedNestedPin] = {}
            choice_valid = True
            for pin in root_choice.nested_pins:
                if pin.pack_id == root_pack.pack_id:
                    errors.append(
                        PackChoiceValidationError(
                            pack_path,
                            "pack_cycle",
                            f"pack '{root_pack.pack_id}' cannot recursively reference itself",
                            field="nested_pins",
                            combination=combination,
                            blocking_refs=(root_ref, pin.format_ref()),
                        )
                    )
                    choice_valid = False
                    break
                existing_pin = parent_nested_by_id.get(pin.pack_id)
                if existing_pin is not None and existing_pin != pin:
                    errors.append(
                        PackChoiceValidationError(
                            pack_path,
                            "conflicting_nested_pack",
                            f"conflicting nested pack pins for '{pin.pack_id}'",
                            field="nested_pins",
                            combination=combination,
                            blocking_refs=(existing_pin.format_ref(), pin.format_ref()),
                        )
                    )
                    choice_valid = False
                    break
                parent_nested_by_id[pin.pack_id] = pin

            parent_nested_settings_by_id: dict[str, tuple[tuple[str, PresetValue], ...]] = {}
            for sub_pack_id, sub_settings in root_choice.nested_settings:
                if sub_pack_id in CANDIDATE_AUTHORITY_KEYS:
                    errors.append(
                        PackChoiceValidationError(
                            pack_path,
                            "self_claimed_authority",
                            f"nested_settings key '{sub_pack_id}' cannot claim authority",
                            field=f"nested_settings.{sub_pack_id}",
                            combination=combination,
                            blocking_refs=(sub_pack_id,),
                        )
                    )
                    choice_valid = False
                    continue
                if sub_pack_id in DYNAMIC_CHOICE_KEYS:
                    errors.append(
                        PackChoiceValidationError(
                            pack_path,
                            "dynamic_choice_forbidden",
                            f"nested_settings key '{sub_pack_id}' cannot encode dynamic choices",
                            field=f"nested_settings.{sub_pack_id}",
                            combination=combination,
                            blocking_refs=(sub_pack_id,),
                        )
                    )
                    choice_valid = False
                    continue
                if sub_pack_id not in parent_nested_by_id:
                    errors.append(
                        PackChoiceValidationError(
                            pack_path,
                            "orphan_nested_setting",
                            f"nested_settings contains entries for unselected pack '{sub_pack_id}'",
                            field=f"nested_settings.{sub_pack_id}",
                            combination=combination,
                            blocking_refs=(root_ref, f"nested_settings:{sub_pack_id}"),
                        )
                    )
                    choice_valid = False
                    continue
                parent_nested_settings_by_id[sub_pack_id] = sub_settings

            if not choice_valid:
                continue

            active_pack_ids: set[str] = {root_pack.pack_id}
            active_chain: list[str] = [root_ref]
            visits = 0

            def walk(
                current_choice: ResolvedChoiceSelection,
                depth: int,
            ) -> bool:
                nonlocal visits
                for pin in current_choice.nested_pins:
                    pin_ref = pin.format_ref()
                    visits += 1
                    if visits > MAX_EXPANSION_VISITS:
                        errors.append(
                            PackChoiceValidationError(
                                pack_path,
                                "expansion_limit_exceeded",
                                f"nested pack cross-check exceeded maximum visit budget ({MAX_EXPANSION_VISITS})",
                                field="nested_pins",
                                combination=combination,
                                blocking_refs=tuple([*active_chain, pin_ref]),
                            )
                        )
                        return False
                    if depth + 1 > MAX_EXPANSION_DEPTH:
                        errors.append(
                            PackChoiceValidationError(
                                pack_path,
                                "expansion_depth_exceeded",
                                f"nested pack hierarchy exceeded maximum depth of {MAX_EXPANSION_DEPTH}",
                                field="nested_pins",
                                combination=combination,
                                blocking_refs=tuple([*active_chain, pin_ref]),
                            )
                        )
                        return False
                    if pin.pack_id in active_pack_ids:
                        errors.append(
                            PackChoiceValidationError(
                                pack_path,
                                "pack_cycle",
                                f"cyclic nested pack dependency involving '{pin.pack_id}'",
                                field="nested_pins",
                                combination=combination,
                                blocking_refs=tuple([*active_chain, pin_ref]),
                            )
                        )
                        return False

                    parent_nested = parent_nested_by_id.get(pin.pack_id)
                    if parent_nested is None:
                        errors.append(
                            PackChoiceValidationError(
                                pack_path,
                                "catalog_mismatch",
                                f"nested pack pin '{pin_ref}' is missing from parent choice nested_pins",
                                field="nested_pins",
                                combination=combination,
                                blocking_refs=tuple([*active_chain, pin_ref]),
                            )
                        )
                        return False
                    if parent_nested != pin:
                        errors.append(
                            PackChoiceValidationError(
                                pack_path,
                                "conflicting_nested_pack",
                                f"conflicting nested pack pin for '{pin.pack_id}'",
                                field="nested_pins",
                                combination=combination,
                                blocking_refs=tuple(
                                    [*active_chain, parent_nested.format_ref(), pin_ref]
                                ),
                            )
                        )
                        return False

                    known_repo = pack_repo_by_id.get(pin.pack_id)
                    if known_repo is not None and known_repo != pin.reviewed_origin.repository:
                        errors.append(
                            PackChoiceValidationError(
                                pack_path,
                                "competing_origin",
                                f"nested pack '{pin.pack_id}' repository conflicts with advisory pack origin",
                                field="nested_pins",
                                combination=combination,
                                blocking_refs=tuple([*active_chain, pin_ref]),
                            )
                        )
                        return False

                    target_pack = merged_packs.get((pin.pack_id, pin.version))
                    if target_pack is None:
                        continue
                    if pin.reviewed_origin != target_pack.reviewed_origin:
                        errors.append(
                            PackChoiceValidationError(
                                pack_path,
                                "nested_pack_origin_mismatch",
                                f"nested pack pin '{pin_ref}' origin does not match target pack release",
                                field="nested_pins",
                                combination=combination,
                                blocking_refs=tuple([*active_chain, pin_ref]),
                            )
                        )
                        return False

                    target_choice = target_pack.choice_map().get(pin.choice_id)
                    if target_choice is None:
                        errors.append(
                            PackChoiceValidationError(
                                pack_path,
                                "unknown_nested_choice",
                                f"nested pack '{pin.pack_id}@{pin.version}' does not advertise choice '{pin.choice_id}'",
                                field="nested_pins",
                                combination=combination,
                                blocking_refs=tuple([*active_chain, pin_ref]),
                            )
                        )
                        return False

                    for target_member in target_choice.members:
                        parent_member = parent_members_by_id.get(target_member.member_id)
                        if parent_member is None:
                            errors.append(
                                PackChoiceValidationError(
                                    pack_path,
                                    "catalog_mismatch",
                                    f"parent choice omits member '{target_member.member_id}@{target_member.version}' required by nested pack '{pin_ref}'",
                                    field="members",
                                    combination=combination,
                                    blocking_refs=tuple(
                                        [
                                            *active_chain,
                                            pin_ref,
                                            f"mod:{target_member.member_id}@{target_member.version}",
                                        ]
                                    ),
                                )
                            )
                            return False
                        if parent_member != target_member:
                            errors.append(
                                PackChoiceValidationError(
                                    pack_path,
                                    "shared_member_conflict",
                                    f"parent choice member '{target_member.member_id}' contradicts nested pack '{pin_ref}'",
                                    field="members",
                                    combination=combination,
                                    blocking_refs=tuple(
                                        [
                                            *active_chain,
                                            pin_ref,
                                            _format_mod_pin_ref(parent_member),
                                            _format_mod_pin_ref(target_member),
                                        ]
                                    ),
                                )
                            )
                            return False

                    parent_group = parent_nested_settings_by_id.get(target_pack.pack_id)
                    if parent_group is not None:
                        if not _settings_tuples_equal(parent_group, target_choice.settings):
                            errors.append(
                                PackChoiceValidationError(
                                    pack_path,
                                    "conflicting_nested_setting",
                                    f"nested_settings for '{target_pack.pack_id}' contradict advertised settings of '{pin_ref}'",
                                    field=f"nested_settings.{target_pack.pack_id}",
                                    combination=combination,
                                    blocking_refs=tuple([*active_chain, pin_ref]),
                                )
                            )
                            return False
                    elif len(target_choice.settings) > 0:
                        errors.append(
                            PackChoiceValidationError(
                                pack_path,
                                "conflicting_nested_setting",
                                f"parent choice omits required nested_settings for '{pin_ref}'",
                                field=f"nested_settings.{target_pack.pack_id}",
                                combination=combination,
                                blocking_refs=tuple([*active_chain, pin_ref]),
                            )
                        )
                        return False

                    active_pack_ids.add(target_pack.pack_id)
                    active_chain.append(pin_ref)
                    try:
                        if not walk(target_choice, depth + 1):
                            return False
                    finally:
                        active_chain.pop()
                        active_pack_ids.remove(target_pack.pack_id)
                return True

            walk(root_choice, 0)


def check_pack_choices(
    reviewed_mods: Sequence[ReviewedModRelease | HubManifest | Mapping[str, object]] = (),
    candidate_packs: Sequence[object] = (),
    *,
    accepted_history: AcceptedPackChoicesHistory | None = None,
    reviewed_pack_origins: Mapping[str, str] | None = None,
    v2_history: NormalizedCatalog | Mapping[str, object] | None = None,
    approved_mod_origins: Mapping[str, ApprovedOrigin | Mapping[str, object]] | None = None,
    cross_check_flat_default: bool = True,
    require_explicit_authority: bool = False,
    prior_pack_origins: Mapping[str, str] | None = None,
) -> PackChoicesCheckResult:
    errors: list[PackChoiceValidationError] = []
    mods_by_id: dict[str, list[ReviewedModRelease]] = {}
    mods_by_id_version: dict[tuple[str, str], ReviewedModRelease] = {}
    mod_origin_by_id: dict[str, str] = {}
    withdrawn_releases: set[tuple[str, str]] = set()
    unrepresentable_releases: set[tuple[str, str]] = set()
    ranged_requires_by_release: dict[tuple[str, str], tuple[tuple[str, str], ...]] = {}
    all_v2_mod_ids: set[str] = set()

    collected_mods: list[tuple[str, ReviewedModRelease]] = []
    if v2_history is not None:
        extracted = reviewed_mods_from_v2_history(v2_history, approved_mod_origins)
        errors.extend(extracted.errors)
        withdrawn_releases.update(extracted.withdrawn_releases)
        unrepresentable_releases.update(extracted.unrepresentable_releases)
        ranged_requires_by_release.update(extracted.ranged_requires)
        all_v2_mod_ids.update(extracted.all_mod_ids)
        for index, extracted_mod in enumerate(extracted.active_mods):
            collected_mods.append((f"v2_history.active[{index}]", extracted_mod))

    for index, raw_mod in enumerate(reviewed_mods):
        parsed_mod = _parse_reviewed_mod(raw_mod, f"mods[{index}]", errors)
        if parsed_mod is not None:
            collected_mods.append((f"mods[{index}]", parsed_mod))

    for mod_path, mod_release in collected_mods:
        release_key = (mod_release.mod_id, mod_release.version)
        if release_key in mods_by_id_version:
            errors.append(
                PackChoiceValidationError(
                    mod_path,
                    "duplicate_mod_release",
                    f"duplicate reviewed mod release '{mod_release.mod_id}@{mod_release.version}'",
                )
            )
            continue
        existing_repo = mod_origin_by_id.get(mod_release.mod_id)
        if existing_repo is not None and existing_repo != mod_release.reviewed_origin.repository:
            errors.append(
                PackChoiceValidationError(
                    mod_path,
                    "competing_origin",
                    f"reviewed mod '{mod_release.mod_id}' has competing origin repositories: "
                    f"{existing_repo!r} vs {mod_release.reviewed_origin.repository!r}",
                    field="reviewed_origin.repository",
                )
            )
            continue
        mod_origin_by_id[mod_release.mod_id] = mod_release.reviewed_origin.repository
        mods_by_id_version[release_key] = mod_release
        mods_by_id.setdefault(mod_release.mod_id, []).append(mod_release)

    if approved_mod_origins is not None and v2_history is None:
        synthetic_mods: list[dict[str, object]] = []
        for mod_id, releases in sorted(mods_by_id.items()):
            synthetic_releases: list[dict[str, object]] = []
            for release in releases:
                release_entry: dict[str, object] = {
                    "version": release.version,
                    "status": "active",
                    "repository": release.reviewed_origin.repository,
                    "commit": release.reviewed_origin.commit,
                    "sha256": release.sha256,
                }
                if release.reviewed_origin.subdir is not None:
                    release_entry["subdir"] = release.reviewed_origin.subdir
                synthetic_releases.append(release_entry)
            synthetic_mods.append({"id": mod_id, "releases": synthetic_releases})
        origin_errors = validate_release_origins(
            {"format_version": V2_FORMAT_VERSION, "mods": synthetic_mods},
            approved_mod_origins,
        )
        for origin_error in origin_errors:
            errors.append(
                PackChoiceValidationError(
                    "reviewed_mods",
                    "origin_validation_failed",
                    origin_error,
                )
            )

    known_mod_ids: frozenset[str] = frozenset(mods_by_id) | frozenset(all_v2_mod_ids)

    validated_prior_origins: dict[str, str] = {}
    if prior_pack_origins is not None:
        for raw_pack_id, raw_repo in sorted(prior_pack_origins.items()):
            valid_id = _validate_slug(
                raw_pack_id, "prior_pack_origins", "prior_pack_origins", errors
            )
            valid_repo = _validate_repository_url(
                raw_repo, "prior_pack_origins", errors, field_name=raw_pack_id
            )
            if valid_id is None or valid_repo is None:
                continue
            validated_prior_origins[valid_id] = valid_repo

    history_by_release: dict[tuple[str, str], ResolvedPackChoices] = {}
    approved_origin_by_pack_id: dict[str, str] = {}
    if accepted_history is not None:
        history_origins = accepted_history.origin_map()
        for history_pack_id, history_repo in sorted(history_origins.items()):
            prior_repo = validated_prior_origins.get(history_pack_id)
            if prior_repo is not None and prior_repo != history_repo:
                errors.append(
                    PackChoiceValidationError(
                        "accepted_history.approved_origins",
                        "competing_origin",
                        f"accepted history origin for '{history_pack_id}' ({history_repo!r}) conflicts with prior pack origin ({prior_repo!r})",
                        field=history_pack_id,
                    )
                )
        approved_origin_by_pack_id.update(history_origins)
        for accepted_pack in accepted_history.packs:
            if accepted_pack.pack_id in known_mod_ids:
                errors.append(
                    PackChoiceValidationError(
                        f"accepted_history.{accepted_pack.pack_id}@{accepted_pack.version}",
                        "identity_collision",
                        f"accepted pack id '{accepted_pack.pack_id}' collides with reviewed mod id",
                        field="id",
                    )
                )
            history_by_release[(accepted_pack.pack_id, accepted_pack.version)] = accepted_pack

    if require_explicit_authority and reviewed_pack_origins is None and accepted_history is None:
        errors.append(
            PackChoiceValidationError(
                "reviewed_pack_origins",
                "missing_pack_origins",
                "explicit external pack authority ('reviewed_pack_origins' or 'accepted_history') is required",
                field="reviewed_pack_origins",
            )
        )

    allowlist_enforced = reviewed_pack_origins is not None or require_explicit_authority
    if reviewed_pack_origins is not None:
        for raw_pack_id, raw_repo in sorted(reviewed_pack_origins.items()):
            valid_id = _validate_slug(
                raw_pack_id, "reviewed_pack_origins", "reviewed_pack_origins", errors
            )
            valid_repo = _validate_repository_url(
                raw_repo, "reviewed_pack_origins", errors, field_name=raw_pack_id
            )
            if valid_id is None or valid_repo is None:
                continue
            prior_repo = validated_prior_origins.get(valid_id)
            if prior_repo is not None and prior_repo != valid_repo:
                errors.append(
                    PackChoiceValidationError(
                        "reviewed_pack_origins",
                        "competing_origin",
                        f"reviewed origin for '{valid_id}' ({valid_repo!r}) conflicts with prior pack origin ({prior_repo!r})",
                        field=valid_id,
                    )
                )
                continue
            existing_origin = approved_origin_by_pack_id.get(valid_id)
            if existing_origin is not None and existing_origin != valid_repo:
                errors.append(
                    PackChoiceValidationError(
                        "reviewed_pack_origins",
                        "competing_origin",
                        f"reviewed origin for '{valid_id}' ({valid_repo!r}) conflicts with accepted history origin ({existing_origin!r})",
                        field=valid_id,
                    )
                )
                continue
            approved_origin_by_pack_id[valid_id] = valid_repo

    parsed_candidates: list[tuple[str, NestedPackDefinition]] = []
    for index, raw_pack in enumerate(candidate_packs):
        pack_path = f"packs[{index}]"
        parsed_pack = _parse_nested_pack(raw_pack, pack_path, errors)
        if parsed_pack is not None:
            parsed_candidates.append((pack_path, parsed_pack))

    packs_by_release: dict[tuple[str, str], NestedPackDefinition] = {}
    candidate_origin_by_pack_id: dict[str, str] = {}
    deduped_candidates: list[tuple[str, NestedPackDefinition]] = []

    for pack_path, pack_def in parsed_candidates:
        if pack_def.pack_id in known_mod_ids:
            errors.append(
                PackChoiceValidationError(
                    pack_path,
                    "identity_collision",
                    f"pack id '{pack_def.pack_id}' collides with reviewed mod id",
                    field="id",
                )
            )

        release_key = (pack_def.pack_id, pack_def.version)
        if release_key in packs_by_release:
            errors.append(
                PackChoiceValidationError(
                    pack_path,
                    "duplicate_pack_release",
                    f"duplicate candidate pack release '{pack_def.pack_id}@{pack_def.version}'",
                )
            )
            if (
                packs_by_release[release_key].reviewed_origin.repository
                != pack_def.reviewed_origin.repository
            ):
                errors.append(
                    PackChoiceValidationError(
                        pack_path,
                        "competing_origin",
                        f"competing candidate origins for '{pack_def.pack_id}@{pack_def.version}'",
                        field="reviewed_origin.repository",
                    )
                )
            continue

        previous_repo = candidate_origin_by_pack_id.get(pack_def.pack_id)
        if previous_repo is not None and previous_repo != pack_def.reviewed_origin.repository:
            errors.append(
                PackChoiceValidationError(
                    pack_path,
                    "competing_origin",
                    f"pack '{pack_def.pack_id}' has competing candidate repositories: "
                    f"{previous_repo!r} vs {pack_def.reviewed_origin.repository!r}",
                    field="reviewed_origin.repository",
                )
            )
        else:
            candidate_origin_by_pack_id[pack_def.pack_id] = pack_def.reviewed_origin.repository

        prior_repo = validated_prior_origins.get(pack_def.pack_id)
        approved_repo = approved_origin_by_pack_id.get(pack_def.pack_id)
        if prior_repo is not None and pack_def.reviewed_origin.repository != prior_repo:
            errors.append(
                PackChoiceValidationError(
                    pack_path,
                    "competing_origin",
                    f"pack '{pack_def.pack_id}' belongs to prior approved repository {prior_repo!r}, "
                    f"cannot accept candidate from {pack_def.reviewed_origin.repository!r}",
                    field="reviewed_origin.repository",
                )
            )

        if approved_repo is not None and pack_def.reviewed_origin.repository != approved_repo:
            if approved_repo != prior_repo:
                errors.append(
                    PackChoiceValidationError(
                        pack_path,
                        "competing_origin",
                        f"pack '{pack_def.pack_id}' belongs to approved repository {approved_repo!r}, "
                        f"cannot accept candidate from {pack_def.reviewed_origin.repository!r}",
                        field="reviewed_origin.repository",
                    )
                )
        elif allowlist_enforced and approved_repo is None:
            errors.append(
                PackChoiceValidationError(
                    pack_path,
                    "unreviewed_origin",
                    f"pack '{pack_def.pack_id}' is not present in the external reviewed pack origins allowlist",
                    field="reviewed_origin.repository",
                )
            )

        packs_by_release[release_key] = pack_def
        deduped_candidates.append((pack_path, pack_def))

    resolved_by_release: dict[tuple[str, str], ResolvedPackChoices] = {}
    ordered_candidates = sorted(
        deduped_candidates,
        key=lambda pair: (pair[1].pack_id, _version_sort_key(pair[1].version)),
    )
    frozen_withdrawn = frozenset(withdrawn_releases)
    frozen_unrepresentable = frozenset(unrepresentable_releases)
    for pack_path, pack_def in ordered_candidates:
        resolved = _resolve_pack_all_choices(
            pack_def,
            pack_path,
            packs_by_release=packs_by_release,
            history_by_release=history_by_release,
            mods_by_id=mods_by_id,
            mods_by_id_version=mods_by_id_version,
            mod_origin_by_id=mod_origin_by_id,
            withdrawn_releases=frozen_withdrawn,
            unrepresentable_releases=frozen_unrepresentable,
            ranged_requires_by_release=ranged_requires_by_release,
            errors=errors,
        )
        if resolved is None:
            continue

        release_key = (resolved.pack_id, resolved.version)
        accepted_pack = history_by_release.get(release_key)
        if accepted_pack is not None:
            _compare_pack_against_history(resolved, accepted_pack, pack_path, errors)

        resolved_by_release[release_key] = resolved

    if history_by_release:
        _validate_carried_forward_history_packs(
            history_by_release,
            packs_by_release,
            mods_by_id=mods_by_id,
            mods_by_id_version=mods_by_id_version,
            mod_origin_by_id=mod_origin_by_id,
            withdrawn_releases=frozen_withdrawn,
            unrepresentable_releases=frozen_unrepresentable,
            ranged_requires_by_release=ranged_requires_by_release,
            require_catalog_presence=v2_history is not None,
            errors=errors,
        )

    if not errors and cross_check_flat_default and (resolved_by_release or history_by_release):
        _cross_check_defaults_with_flat_pack_checker(
            reviewed_mods=tuple(mods_by_id_version.values()),
            resolved_packs=tuple(resolved_by_release.values()),
            accepted_history=accepted_history,
            reviewed_pack_origins=reviewed_pack_origins,
            errors=errors,
        )

    if errors:
        return PackChoicesCheckResult(errors=tuple(errors), advisory_catalog=None)

    merged_packs: dict[tuple[str, str], ResolvedPackChoices] = dict(history_by_release)
    merged_packs.update(resolved_by_release)

    _cross_check_resolved_nested_graphs(merged_packs, errors)

    sorted_mods = tuple(
        sorted(
            (
                mod
                for mod in mods_by_id_version.values()
                if mod.is_flat_advisory_representable
            ),
            key=lambda mod: (mod.mod_id, _version_sort_key(mod.version)),
        )
    )
    sorted_packs = tuple(
        sorted(
            merged_packs.values(),
            key=lambda pack: (pack.pack_id, _version_sort_key(pack.version)),
        )
    )
    if len(sorted_mods) > MAX_ADVISORY_MODS:
        errors.append(
            PackChoiceValidationError(
                "mods",
                "too_many_mods",
                f"advisory catalog contains {len(sorted_mods)} mod releases, exceeding maximum of {MAX_ADVISORY_MODS}",
                field="mods",
            )
        )
    if len(sorted_packs) > MAX_ADVISORY_PACKS:
        errors.append(
            PackChoiceValidationError(
                "packs",
                "too_many_packs",
                f"advisory catalog contains {len(sorted_packs)} pack releases, exceeding maximum of {MAX_ADVISORY_PACKS}",
                field="packs",
            )
        )
    if errors:
        return PackChoicesCheckResult(errors=tuple(errors), advisory_catalog=None)

    advisory_catalog = AdvisoryPackChoicesCatalog(mods=sorted_mods, packs=sorted_packs)
    rendered_bytes = advisory_catalog.render_json().encode("utf-8")
    if len(rendered_bytes) > MAX_ADVISORY_BYTES:
        errors.append(
            PackChoiceValidationError(
                "advisory_catalog",
                "advisory_size_exceeded",
                f"rendered advisory catalog ({len(rendered_bytes)} bytes) exceeds maximum allowed size of {MAX_ADVISORY_BYTES} bytes",
            )
        )
        return PackChoicesCheckResult(errors=tuple(errors), advisory_catalog=None)

    return PackChoicesCheckResult(
        errors=(),
        advisory_catalog=advisory_catalog,
    )


def _choice_error_to_validation_error(
    label_prefix: str,
    error: PackChoiceValidationError,
) -> ValidationError:
    context_parts: list[str] = []
    if error.combination is not None:
        context_parts.append(f"combination={error.combination}")
    if error.field is not None:
        context_parts.append(f"field={error.field}")
    if error.blocking_refs:
        context_parts.append(f"blocking={','.join(error.blocking_refs)}")
    message = (
        f"{error.message} ({' '.join(context_parts)})"
        if context_parts
        else error.message
    )
    return ValidationError(
        path=f"{label_prefix}:{error.path}",
        code=error.code,
        message=message,
    )


def check_external_pack_choices_history_path(
    history_path: Path,
    repo_root: Path,
    mods_dir: Path | None = None,
    pack_choices_path: Path | None = None,
) -> ValidationError | None:
    from scripts.validate_hub import _is_path_inside, _paths_alias

    if _is_path_inside(history_path, repo_root):
        return ValidationError(
            str(history_path),
            "pack_choices_history_inside_candidate",
            "external pack choices history must reside outside the candidate repository",
        )
    if mods_dir is not None and _is_path_inside(history_path, mods_dir):
        return ValidationError(
            str(history_path),
            "pack_choices_history_inside_candidate",
            "external pack choices history must reside outside the candidate mods directory",
        )
    if pack_choices_path is not None and (
        _paths_alias(history_path, pack_choices_path)
        or _is_path_inside(history_path, pack_choices_path)
    ):
        return ValidationError(
            str(history_path),
            "pack_choices_history_aliases_candidate",
            "external pack choices history must not alias the candidate pack choices input",
        )
    return None


def load_pack_choices_candidates_file(
    pack_choices_path: Path,
) -> tuple[list[object] | None, list[ValidationError]]:
    packs_label = str(pack_choices_path)
    try:
        parsed = load_strict_json_file(pack_choices_path)
    except OSError as error:
        return None, [
            ValidationError(
                packs_label,
                "invalid_pack_choices_candidates",
                f"unable to read candidate pack choices: {error}",
            )
        ]
    except UnicodeDecodeError as error:
        return None, [
            ValidationError(
                packs_label,
                "invalid_pack_choices_candidates",
                f"candidate pack choices must be valid UTF-8: {error}",
            )
        ]
    except ValueError as error:
        return None, [
            ValidationError(
                packs_label,
                "invalid_pack_choices_candidates",
                f"invalid candidate pack choices JSON: {error}",
            )
        ]

    if isinstance(parsed, dict):
        root_errors: list[ValidationError] = []
        if any(key in parsed for key in SHADOW_MOD_KEYS):
            root_errors.append(
                ValidationError(
                    packs_label,
                    "shadow_mods_forbidden",
                    "candidate pack choices input must be a JSON array of pack objects and cannot supply a shadow mod list",
                )
            )
        if any(key in parsed for key in CANDIDATE_AUTHORITY_KEYS):
            root_errors.append(
                ValidationError(
                    packs_label,
                    "self_claimed_authority",
                    "candidate pack choices input cannot embed approved origins or self-claimed authority",
                )
            )
        if not root_errors:
            root_errors.append(
                ValidationError(
                    packs_label,
                    "invalid_pack_choices_candidates",
                    "candidate pack choices JSON root must be an array of pack objects",
                )
            )
        return None, root_errors

    if not isinstance(parsed, list):
        return None, [
            ValidationError(
                packs_label,
                "invalid_pack_choices_candidates",
                "candidate pack choices JSON root must be an array of pack objects",
            )
        ]

    item_errors: list[ValidationError] = []
    for index, item in enumerate(parsed):
        if not isinstance(item, dict):
            continue
        item_path = f"{packs_label}:packs[{index}]"
        if any(key in item for key in SHADOW_MOD_KEYS):
            item_errors.append(
                ValidationError(
                    item_path,
                    "shadow_mods_forbidden",
                    "pack choices candidate cannot carry a shadow mod list",
                )
            )
        for claim_key in sorted(
            key for key in item if isinstance(key, str) and key in CANDIDATE_AUTHORITY_KEYS
        ):
            item_errors.append(
                ValidationError(
                    item_path,
                    "self_claimed_authority",
                    f"pack choices candidate key '{claim_key}' cannot self-claim authority or embed approved origins",
                )
            )
    if item_errors:
        return None, item_errors

    return parsed, []


def load_pack_choices_history_file(
    history_path: Path,
) -> tuple[AcceptedPackChoicesHistory | None, list[ValidationError]]:
    history_label = str(history_path)
    try:
        if history_path.stat().st_size > MAX_ADVISORY_BYTES:
            return None, [
                ValidationError(
                    history_label,
                    "history_too_large",
                    f"pack choices history exceeds maximum allowed size of {MAX_ADVISORY_BYTES} bytes",
                )
            ]
        parsed = load_strict_json_file(history_path)
    except OSError as error:
        return None, [
            ValidationError(
                history_label,
                "invalid_pack_choices_history",
                f"unable to read pack choices history: {error}",
            )
        ]
    except UnicodeDecodeError as error:
        return None, [
            ValidationError(
                history_label,
                "invalid_pack_choices_history",
                f"pack choices history must be valid UTF-8: {error}",
            )
        ]
    except ValueError as error:
        return None, [
            ValidationError(
                history_label,
                "invalid_pack_choices_history",
                f"invalid pack choices history JSON: {error}",
            )
        ]

    history, history_errors = parse_accepted_choices_history(parsed)
    if history_errors:
        return None, [
            _choice_error_to_validation_error(history_label, error)
            for error in history_errors
        ]
    return history, []


def validate_pack_choices_binding(
    catalog: NormalizedCatalog,
    candidate_pack_choices: Sequence[object],
    *,
    accepted_choices_history: AcceptedPackChoicesHistory | None,
    resolved_pack_origins: Mapping[str, str] | None,
    approved_mod_origins: Mapping[str, ApprovedOrigin | Mapping[str, object]] | None,
    packs_label: str,
    prior_pack_origins: Mapping[str, str] | None = None,
) -> tuple[AdvisoryPackChoicesCatalog | None, list[ValidationError]]:
    result = check_pack_choices(
        candidate_packs=candidate_pack_choices,
        accepted_history=accepted_choices_history,
        reviewed_pack_origins=resolved_pack_origins,
        v2_history=catalog,
        approved_mod_origins=approved_mod_origins,
        require_explicit_authority=True,
        prior_pack_origins=prior_pack_origins,
    )
    if not result.is_valid or result.advisory_catalog is None:
        return None, [
            _choice_error_to_validation_error(packs_label, error)
            for error in result.errors
        ]
    return result.advisory_catalog, []


def render_pack_choices_advisory_json(
    advisory_catalog: AdvisoryPackChoicesCatalog,
) -> str:
    return advisory_catalog.render_json()


def render_pack_choices_history_json(
    advisory_catalog: AdvisoryPackChoicesCatalog,
) -> str:
    return advisory_catalog.render_accepted_history_json()


def _check_cli_output_path(
    output_path: Path,
    input_paths: tuple[tuple[str, Path | None], ...],
    verify_legacy_repo: Path | None,
) -> str | None:
    from scripts.validate_hub import _is_path_inside, _paths_alias

    if output_path.exists() and output_path.is_dir():
        return f"'--output' path {output_path} points to an existing directory."
    for flag_name, input_path in input_paths:
        if input_path is not None and _paths_alias(output_path, input_path):
            return f"'--output' must not alias '{flag_name}' ({input_path})."
    if verify_legacy_repo is not None:
        resolved_repo = verify_legacy_repo.resolve()
        repo_mods_dir = resolved_repo / "mods"
        if _is_path_inside(output_path, repo_mods_dir):
            return f"'--output' must reside outside {repo_mods_dir}."
        repo_legacy_index = resolved_repo / "dist" / "index.json"
        if _paths_alias(output_path, repo_legacy_index):
            return f"'--output' must not alias legacy index {repo_legacy_index}."
    return None


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Bounded advisory offline validator for nested Juniper pack choices and accepted history."
    )
    parser.add_argument(
        "--mods",
        type=Path,
        default=None,
        help="Path to JSON array of reviewed mod release objects.",
    )
    parser.add_argument(
        "--v2-history",
        type=Path,
        default=None,
        help="Optional path to v2 normalized release history JSON object.",
    )
    parser.add_argument(
        "--mod-origins",
        type=Path,
        default=None,
        help="Optional path to external approved mod origins JSON object (paired with --v2-history).",
    )
    parser.add_argument(
        "--packs",
        type=Path,
        required=True,
        help="Path to JSON array of candidate advisory nested pack objects.",
    )
    parser.add_argument(
        "--history",
        type=Path,
        default=None,
        help="Optional path to external immutable accepted pack choices history JSON object.",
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
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional opt-in path to write validated advisory pack choices JSON.",
    )
    parser.add_argument(
        "--history-output",
        type=Path,
        default=None,
        help="Optional opt-in path to write validated accepted pack choices history JSON.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)

    input_paths: tuple[tuple[str, Path | None], ...] = (
        ("--mods", args.mods),
        ("--v2-history", args.v2_history),
        ("--mod-origins", args.mod_origins),
        ("--packs", args.packs),
        ("--history", args.history),
        ("--origins", args.origins),
        ("--expected-legacy-index", args.expected_legacy_index),
    )

    if args.output is not None:
        output_error = _check_cli_output_path(
            args.output,
            input_paths,
            args.verify_legacy_repo,
        )
        if output_error is not None:
            print(output_error, file=sys.stderr)
            return 1

    if args.history_output is not None:
        history_output_error = _check_cli_output_path(
            args.history_output,
            (*input_paths, ("--output", args.output)),
            args.verify_legacy_repo,
        )
        if history_output_error is not None:
            print(
                history_output_error.replace("'--output'", "'--history-output'", 1),
                file=sys.stderr,
            )
            return 1
        if args.origins is None and args.history is None:
            print(
                "'--history-output' requires external pack authority via '--origins' or '--history'.",
                file=sys.stderr,
            )
            return 1

    if args.mods is None and args.v2_history is None:
        print("Either '--mods' or '--v2-history' must be provided.", file=sys.stderr)
        return 1

    raw_mods: list[object] = []
    if args.mods is not None:
        try:
            loaded_mods = load_strict_json_file(args.mods)
        except (OSError, json.JSONDecodeError, ValueError) as error:
            print(f"Failed to load reviewed mods: {error}", file=sys.stderr)
            return 1
        if not isinstance(loaded_mods, list):
            print("'--mods' must contain a JSON array.", file=sys.stderr)
            return 1
        raw_mods = loaded_mods

    raw_v2_history: Mapping[str, object] | None = None
    if args.v2_history is not None:
        try:
            loaded_v2 = load_strict_json_file(args.v2_history)
        except (OSError, json.JSONDecodeError, ValueError) as error:
            print(f"Failed to load v2 history: {error}", file=sys.stderr)
            return 1
        if not isinstance(loaded_v2, dict):
            print("'--v2-history' must contain a JSON object.", file=sys.stderr)
            return 1
        raw_v2_history = loaded_v2

    approved_mod_origins: dict[str, object] | None = None
    if args.mod_origins is not None:
        try:
            loaded_mod_origins = load_strict_json_file(args.mod_origins)
        except (OSError, json.JSONDecodeError, ValueError) as error:
            print(f"Failed to load approved mod origins: {error}", file=sys.stderr)
            return 1
        if not isinstance(loaded_mod_origins, dict):
            print("'--mod-origins' must contain a JSON object.", file=sys.stderr)
            return 1
        approved_mod_origins = loaded_mod_origins

    try:
        raw_packs = load_strict_json_file(args.packs)
    except (OSError, json.JSONDecodeError, ValueError) as error:
        print(f"Failed to load candidate packs: {error}", file=sys.stderr)
        return 1
    if not isinstance(raw_packs, list):
        print("'--packs' must contain a JSON array.", file=sys.stderr)
        return 1

    accepted_history: AcceptedPackChoicesHistory | None = None
    if args.history is not None:
        loaded_history, history_errors = load_external_choices_history(
            args.history,
            forbidden_root=args.verify_legacy_repo,
        )
        if history_errors:
            for error in history_errors:
                print(error.format_line(), file=sys.stderr)
            return 1
        accepted_history = loaded_history

    reviewed_pack_origins: dict[str, str] | None = None
    if args.origins is not None:
        try:
            loaded_origins = load_strict_json_file(args.origins)
        except (OSError, json.JSONDecodeError, ValueError) as error:
            print(f"Failed to load reviewed pack origins: {error}", file=sys.stderr)
            return 1
        if not isinstance(loaded_origins, dict) or not all(
            isinstance(key, str) and isinstance(value, str)
            for key, value in loaded_origins.items()
        ):
            print(
                "'--origins' must be a JSON object mapping pack IDs to HTTPS URLs.",
                file=sys.stderr,
            )
            return 1
        reviewed_pack_origins = loaded_origins

    result = check_pack_choices(
        reviewed_mods=raw_mods,
        candidate_packs=raw_packs,
        accepted_history=accepted_history,
        reviewed_pack_origins=reviewed_pack_origins,
        v2_history=raw_v2_history,
        approved_mod_origins=approved_mod_origins,
        require_explicit_authority=args.history_output is not None,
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
        legacy_check = verify_legacy_v1_catalog_unchanged(
            args.verify_legacy_repo, expected_bytes
        )
        if not legacy_check.matches:
            for error in legacy_check.errors:
                print(error.format_line(), file=sys.stderr)
            return 1

    assert result.advisory_catalog is not None
    rendered_history: str | None = None
    if args.history_output is not None:
        _, history_check_errors = parse_accepted_choices_history(
            result.advisory_catalog.to_accepted_history_dict()
        )
        if history_check_errors:
            for error in history_check_errors:
                print(error.format_line(), file=sys.stderr)
            return 1
        rendered_history = render_pack_choices_history_json(result.advisory_catalog)
        if len(rendered_history.encode("utf-8")) > MAX_ADVISORY_BYTES:
            print(
                f"Rendered accepted history exceeds maximum allowed size of {MAX_ADVISORY_BYTES} bytes.",
                file=sys.stderr,
            )
            return 1

    if args.output is not None:
        try:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            with args.output.open("w", encoding="utf-8", newline="\n") as handle:
                handle.write(render_pack_choices_advisory_json(result.advisory_catalog))
        except OSError as error:
            print(
                f"Failed to write advisory pack choices output: {error}",
                file=sys.stderr,
            )
            return 1

    if args.history_output is not None and rendered_history is not None:
        try:
            args.history_output.parent.mkdir(parents=True, exist_ok=True)
            with args.history_output.open("w", encoding="utf-8", newline="\n") as handle:
                handle.write(rendered_history)
        except OSError as error:
            print(
                f"Failed to write accepted pack choices history output: {error}",
                file=sys.stderr,
            )
            return 1

    total_choices = sum(len(pack.choices) for pack in result.advisory_catalog.packs)
    print(
        f"Advisory pack choices check passed: {len(result.advisory_catalog.mods)} mod(s), "
        f"{len(result.advisory_catalog.packs)} pack release(s), {total_choices} choice(s), 0 errors."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
