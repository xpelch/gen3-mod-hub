from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
import re
from urllib.parse import urlparse

from scripts.validate_hub import (
    COMMIT_SHA_PATTERN,
    MAX_ID_LENGTH,
    MAX_SUBDIR_LENGTH,
    RESERVED_MOD_IDS,
    SHA256_PATTERN,
    SLUG_PATTERN,
    SUBDIR_SEGMENT_PATTERN,
)

HISTORY_FORMAT_VERSION = 2
DEFAULT_SOURCE_KIND = "git"
SUPPORTED_SOURCE_KINDS: frozenset[str] = frozenset({DEFAULT_SOURCE_KIND})
VALID_RELEASE_STATUSES: frozenset[str] = frozenset({"active", "withdrawn"})
APPROVED_ORIGIN_ALLOWED_KEYS: frozenset[str] = frozenset({"source_kind", "repository", "subdir"})
TOMBSTONE_LIVE_LOCATOR_KEYS: tuple[str, ...] = ("repository", "commit", "subdir")

MIN_REPOSITORY_LENGTH = 12
MAX_REPOSITORY_LENGTH = 256
HTTPS_DEFAULT_PORT = 443
MAX_VERSION_LENGTH = 32
UINT64_MAX = (1 << 64) - 1
FORBIDDEN_REPOSITORY_CHARS: frozenset[str] = frozenset("?#;\\%@'\"")

CANONICAL_VERSION_PATTERN = re.compile(r"\A(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\Z")
HOST_LABEL_PATTERN = re.compile(r"\A[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\Z")
REPO_PATH_SEGMENT_PATTERN = re.compile(r"\A[A-Za-z0-9._~-]+\Z")


@dataclass(frozen=True, slots=True)
class ApprovedOrigin:
    source_kind: str
    repository: str
    subdir: str | None = None

    @property
    def canonical_subdir(self) -> str | None:
        return None if self.subdir in (None, ".") else self.subdir

    def format_display(self) -> str:
        normalized_subdir = self.canonical_subdir
        if normalized_subdir is None:
            return f"{self.source_kind}:{self.repository}"
        return f"{self.source_kind}:{self.repository}#{normalized_subdir}"


def _is_strict_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _format_error(subject: str, code: str, message: str) -> str:
    return f"{subject} [{code}]: {message}"


def _is_valid_mod_id(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) <= MAX_ID_LENGTH
        and SLUG_PATTERN.fullmatch(value) is not None
        and value not in RESERVED_MOD_IDS
    )


def _is_valid_canonical_version(value: object) -> bool:
    if not isinstance(value, str) or not value.isascii() or len(value) > MAX_VERSION_LENGTH:
        return False

    match = CANONICAL_VERSION_PATTERN.fullmatch(value)
    if match is None:
        return False

    return all(int(component) <= UINT64_MAX for component in match.groups())


def _is_canonical_hostname(hostname: str) -> bool:
    if len(hostname) == 0 or hostname.startswith(".") or hostname.endswith("."):
        return False

    return all(HOST_LABEL_PATTERN.fullmatch(label) is not None for label in hostname.split("."))


def validate_canonical_repository(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    if not (MIN_REPOSITORY_LENGTH <= len(value) <= MAX_REPOSITORY_LENGTH):
        return None
    if not all(0x21 <= ord(character) <= 0x7E for character in value):
        return None
    if any(character in FORBIDDEN_REPOSITORY_CHARS for character in value):
        return None
    if not value.startswith("https://"):
        return None

    parsed = urlparse(value)
    if parsed.scheme != "https" or parsed.username is not None or parsed.password is not None:
        return None
    if parsed.params or parsed.query or parsed.fragment:
        return None

    try:
        port = parsed.port
    except ValueError:
        return None

    hostname = parsed.hostname
    if hostname is None or not _is_canonical_hostname(hostname):
        return None

    expected_netloc = hostname if port is None else f"{hostname}:{port}"
    if port == 0 or port == HTTPS_DEFAULT_PORT or parsed.netloc != expected_netloc:
        return None

    path = parsed.path
    if not path.startswith("/") or path.endswith("/") or "\\" in path:
        return None

    segments = path[1:].split("/")
    for segment in segments:
        if segment in ("", ".", "..") or REPO_PATH_SEGMENT_PATTERN.fullmatch(segment) is None:
            return None

    return value


_validate_canonical_repository = validate_canonical_repository


def validate_canonical_subdir(value: object) -> tuple[bool, str | None]:
    if not isinstance(value, str) or len(value) == 0 or len(value) > MAX_SUBDIR_LENGTH:
        return False, None
    if value == ".":
        return True, None
    if "\\" in value or ":" in value or value.startswith("/") or value.endswith("/"):
        return False, None

    for segment in value.split("/"):
        if segment in ("", ".", "..") or SUBDIR_SEGMENT_PATTERN.fullmatch(segment) is None:
            return False, None

    return True, value


_validate_canonical_subdir = validate_canonical_subdir


def _validate_source_kind(
    raw_container: Mapping[str, object],
    subject: str,
    errors: list[str],
) -> str | None:
    if "source_kind" not in raw_container:
        return DEFAULT_SOURCE_KIND

    raw_kind = raw_container["source_kind"]
    if not isinstance(raw_kind, str) or raw_kind not in SUPPORTED_SOURCE_KINDS:
        errors.append(
            _format_error(
                subject,
                "unsupported_source_kind",
                f"unsupported 'source_kind' {raw_kind!r}; supported kinds: {', '.join(sorted(SUPPORTED_SOURCE_KINDS))}",
            )
        )
        return None

    return raw_kind


def _parse_single_approved_origin(
    mod_id: str,
    raw_origin: object,
    errors: list[str],
) -> ApprovedOrigin | None:
    subject = f"approved_origins '{mod_id}'"
    if isinstance(raw_origin, ApprovedOrigin):
        origin_map: Mapping[str, object] = {
            "source_kind": raw_origin.source_kind,
            "repository": raw_origin.repository,
            **({"subdir": raw_origin.subdir} if raw_origin.subdir is not None else {}),
        }
    elif isinstance(raw_origin, Mapping):
        origin_map = raw_origin
    else:
        errors.append(
            _format_error(
                subject,
                "invalid_approved_origin",
                "approved origin must be an ApprovedOrigin or mapping with repository metadata",
            )
        )
        return None

    unexpected_keys = sorted(
        repr(key)
        for key in origin_map.keys()
        if not isinstance(key, str) or key not in APPROVED_ORIGIN_ALLOWED_KEYS
    )
    for key_display in unexpected_keys:
        errors.append(
            _format_error(
                subject,
                "unexpected_origin_field",
                f"unexpected field {key_display} in approved origin",
            )
        )

    source_kind = _validate_source_kind(origin_map, subject, errors)
    canonical_repository = validate_canonical_repository(origin_map.get("repository"))
    if canonical_repository is None:
        errors.append(
            _format_error(
                subject,
                "invalid_repository",
                "'repository' must be a canonical HTTPS Git repository URL without credentials, query, fragment, or trailing slash",
            )
        )

    subdir_valid = True
    canonical_subdir: str | None = None
    if "subdir" in origin_map and origin_map["subdir"] is not None:
        subdir_valid, canonical_subdir = validate_canonical_subdir(origin_map["subdir"])
        if not subdir_valid:
            errors.append(
                _format_error(
                    subject,
                    "invalid_subdir",
                    "'subdir' must be a valid relative POSIX path or '.'",
                )
            )

    if unexpected_keys or source_kind is None or canonical_repository is None or not subdir_valid:
        return None

    return ApprovedOrigin(
        source_kind=source_kind,
        repository=canonical_repository,
        subdir=canonical_subdir,
    )


def _parse_approved_origins(
    raw_approved_origins: object,
    errors: list[str],
) -> dict[str, ApprovedOrigin]:
    if not isinstance(raw_approved_origins, Mapping):
        errors.append(
            _format_error(
                "approved_origins",
                "invalid_type",
                "'approved_origins' must be a mapping of mod id to approved origin",
            )
        )
        return {}

    parsed_origins: dict[str, ApprovedOrigin] = {}
    for raw_mod_id, raw_origin in raw_approved_origins.items():
        if not _is_valid_mod_id(raw_mod_id):
            errors.append(
                _format_error(
                    f"approved_origins {raw_mod_id!r}",
                    "invalid_mod_id",
                    "approved origin key must be a valid non-reserved lowercase mod slug",
                )
            )
            continue

        assert isinstance(raw_mod_id, str)
        parsed = _parse_single_approved_origin(raw_mod_id, raw_origin, errors)
        if parsed is not None:
            parsed_origins[raw_mod_id] = parsed

    return parsed_origins


def _validate_withdrawn_release(
    release_entry: Mapping[str, object],
    subject: str,
    valid_mod_id: str | None,
    approved_map: Mapping[str, ApprovedOrigin],
    errors: list[str],
) -> None:
    if "source_kind" in release_entry and release_entry["source_kind"] is not None:
        _validate_source_kind(release_entry, subject, errors)

    for locator_key in TOMBSTONE_LIVE_LOCATOR_KEYS:
        if locator_key in release_entry and release_entry[locator_key] is not None:
            errors.append(
                _format_error(
                    subject,
                    "tombstone_live_locator",
                    f"withdrawn release must not carry live locator '{locator_key}'",
                )
            )

    if valid_mod_id is not None and valid_mod_id not in approved_map:
        errors.append(
            _format_error(
                subject,
                "unapproved_origin",
                f"mod '{valid_mod_id}' has no explicit approved origin",
            )
        )


def _validate_active_release(
    release_entry: Mapping[str, object],
    subject: str,
    valid_mod_id: str | None,
    approved_map: Mapping[str, ApprovedOrigin],
    errors: list[str],
) -> None:
    source_kind = _validate_source_kind(release_entry, subject, errors)
    if source_kind is None:
        return

    canonical_repository = validate_canonical_repository(release_entry.get("repository"))
    if canonical_repository is None:
        errors.append(
            _format_error(
                subject,
                "invalid_repository",
                "'repository' must be a canonical HTTPS Git repository URL without credentials, query, fragment, or trailing slash",
            )
        )

    commit_value = release_entry.get("commit")
    if not isinstance(commit_value, str) or COMMIT_SHA_PATTERN.fullmatch(commit_value) is None:
        errors.append(
            _format_error(
                subject,
                "unpinned_commit",
                "'commit' must be a full 40-character lowercase hexadecimal Git SHA",
            )
        )

    subdir_valid = True
    canonical_subdir: str | None = None
    if "subdir" in release_entry:
        subdir_valid, canonical_subdir = validate_canonical_subdir(release_entry["subdir"])
        if not subdir_valid:
            errors.append(
                _format_error(
                    subject,
                    "invalid_subdir",
                    "'subdir' must be a valid relative POSIX path or '.'",
                )
            )

    if valid_mod_id is None or canonical_repository is None or not subdir_valid:
        return

    claimed_origin = ApprovedOrigin(
        source_kind=source_kind,
        repository=canonical_repository,
        subdir=canonical_subdir,
    )
    approved_origin = approved_map.get(valid_mod_id)
    if approved_origin is None:
        errors.append(
            _format_error(
                subject,
                "unapproved_origin",
                f"claimed origin '{claimed_origin.format_display()}' is not approved for mod '{valid_mod_id}'",
            )
        )
        return

    if claimed_origin != approved_origin:
        errors.append(
            _format_error(
                subject,
                "origin_mismatch",
                (
                    f"claimed origin '{claimed_origin.format_display()}' does not match "
                    f"approved origin '{approved_origin.format_display()}'"
                ),
            )
        )


def _validate_release_entry(
    release_entry: object,
    mod_label: str,
    valid_mod_id: str | None,
    approved_map: Mapping[str, ApprovedOrigin],
    version_counts: Counter[tuple[str, str]],
    errors: list[str],
) -> None:
    if not isinstance(release_entry, Mapping):
        errors.append(
            _format_error(
                f"{mod_label} release",
                "invalid_release",
                "release entry must be an object",
            )
        )
        return

    raw_version = release_entry.get("version")
    version_valid = _is_valid_canonical_version(raw_version)
    if version_valid:
        assert isinstance(raw_version, str)
        subject = f"{mod_label} release '{raw_version}'"
        if valid_mod_id is not None:
            version_counts[(valid_mod_id, raw_version)] += 1
    else:
        subject = f"{mod_label} release {raw_version!r}"
        errors.append(
            _format_error(
                subject,
                "invalid_version",
                "'version' must be canonical MAJOR.MINOR.PATCH (<= 32 ASCII bytes, unsigned uint64 components)",
            )
        )

    sha256_value = release_entry.get("sha256")
    if not isinstance(sha256_value, str) or SHA256_PATTERN.fullmatch(sha256_value) is None:
        errors.append(
            _format_error(
                subject,
                "invalid_sha256",
                "'sha256' must be an exact 64-character lowercase hexadecimal digest",
            )
        )

    status_value = release_entry.get("status")
    if not isinstance(status_value, str) or status_value not in VALID_RELEASE_STATUSES:
        errors.append(
            _format_error(
                subject,
                "invalid_status",
                "'status' must be 'active' or 'withdrawn'",
            )
        )
        return

    if status_value == "withdrawn":
        _validate_withdrawn_release(release_entry, subject, valid_mod_id, approved_map, errors)
        return

    _validate_active_release(release_entry, subject, valid_mod_id, approved_map, errors)


def _validate_mod_entry(
    mod_entry: object,
    approved_map: Mapping[str, ApprovedOrigin],
    mod_id_counts: Counter[str],
    version_counts: Counter[tuple[str, str]],
    errors: list[str],
) -> None:
    if not isinstance(mod_entry, Mapping):
        errors.append(
            _format_error(
                "history.mods",
                "invalid_mod_entry",
                "each entry in 'mods' must be an object",
            )
        )
        return

    raw_mod_id = mod_entry.get("id")
    if _is_valid_mod_id(raw_mod_id):
        assert isinstance(raw_mod_id, str)
        valid_mod_id: str | None = raw_mod_id
        mod_label = f"mod '{raw_mod_id}'"
        mod_id_counts[raw_mod_id] += 1
    else:
        valid_mod_id = None
        mod_label = f"mod {raw_mod_id!r}"
        errors.append(
            _format_error(
                mod_label,
                "invalid_mod_id",
                "'id' must be a non-reserved lowercase slug matching ^[a-z][a-z0-9-]*$ (<= 40 chars)",
            )
        )

    releases = mod_entry.get("releases")
    if not isinstance(releases, list):
        errors.append(
            _format_error(
                mod_label,
                "invalid_releases",
                "'releases' must be a list of release objects",
            )
        )
        return

    if len(releases) == 0:
        errors.append(
            _format_error(
                mod_label,
                "empty_releases",
                "'releases' must contain at least one release",
            )
        )
        return

    for release_entry in releases:
        _validate_release_entry(
            release_entry=release_entry,
            mod_label=mod_label,
            valid_mod_id=valid_mod_id,
            approved_map=approved_map,
            version_counts=version_counts,
            errors=errors,
        )


def validate_release_origins(
    history: object,
    approved_origins: object,
) -> list[str]:
    """Validate v2 normalized release history claims against explicit approved origins."""
    errors: list[str] = []
    approved_map = _parse_approved_origins(approved_origins, errors)

    if not isinstance(history, Mapping):
        errors.append(_format_error("history", "invalid_type", "history must be an object"))
        return sorted(errors)

    format_version = history.get("format_version")
    if not _is_strict_int(format_version) or format_version != HISTORY_FORMAT_VERSION:
        errors.append(
            _format_error(
                "history",
                "invalid_format_version",
                f"'format_version' must be integer {HISTORY_FORMAT_VERSION}",
            )
        )

    mods = history.get("mods")
    if not isinstance(mods, list):
        errors.append(_format_error("history", "invalid_mods", "'mods' must be a list"))
        return sorted(errors)

    mod_id_counts: Counter[str] = Counter()
    version_counts: Counter[tuple[str, str]] = Counter()
    for mod_entry in mods:
        _validate_mod_entry(mod_entry, approved_map, mod_id_counts, version_counts, errors)

    for mod_id, count in sorted(mod_id_counts.items()):
        if count > 1:
            errors.append(
                _format_error(
                    f"mod '{mod_id}'",
                    "duplicate_mod_id",
                    f"multiple catalog entries claim mod '{mod_id}'",
                )
            )

    for (mod_id, version), count in sorted(version_counts.items()):
        if count > 1:
            errors.append(
                _format_error(
                    f"mod '{mod_id}' release '{version}'",
                    "duplicate_release_version",
                    f"multiple claims declare release '{version}' for mod '{mod_id}'",
                )
            )

    return sorted(errors)
