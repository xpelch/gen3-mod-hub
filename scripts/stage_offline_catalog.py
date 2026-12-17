from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import shutil
import stat
import sys
from types import MappingProxyType
from typing import Literal

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.check_pack_choices import (
    ADVISORY_CHOICES_FORMAT,
    ADVISORY_CHOICES_FORMAT_VERSION,
    DYNAMIC_CHOICE_KEYS,
    HISTORY_CHOICE_ALLOWED_KEYS,
    HISTORY_CHOICE_REQUIRED_KEYS,
    HISTORY_NESTED_PIN_ALLOWED_KEYS,
    HISTORY_PACK_ALLOWED_KEYS,
    HISTORY_PACK_REQUIRED_KEYS,
    MAX_ADVISORY_MODS,
    MAX_ADVISORY_PACKS,
    MAX_CHOICES_PER_PACK,
    MAX_CHOICE_LABEL_LENGTH,
    MAX_EXPANSION_DEPTH,
    MAX_EXPANSION_VISITS,
    MAX_NESTED_PINS,
    MAX_NESTED_SETTINGS_GROUPS,
    MAX_RESOLVED_MEMBERS,
    MOD_ALLOWED_KEYS,
    MOD_PIN_ALLOWED_KEYS,
    ORIGIN_ALLOWED_KEYS,
    AcceptedPackChoicesHistory,
    PackChoiceValidationError,
    ResolvedChoiceSelection,
    ResolvedNestedPin,
    ResolvedPackChoices,
    _parse_authors,
    _parse_flat_settings,
    _settings_tuples_equal,
    _validate_non_empty_text,
    _validate_projected_profile_settings,
    parse_accepted_choices_history,
)
from scripts.check_pack_default import (
    ADVISORY_FORMAT,
    ADVISORY_FORMAT_VERSION,
    SELF_CLAIM_KEYS,
    PackMemberPin,
    ReviewedOrigin,
)
from scripts.release_origins import (
    ApprovedOrigin,
    validate_canonical_repository,
    validate_canonical_subdir,
)
from scripts.validate_hub import (
    COMMIT_SHA_PATTERN,
    INDEX_FORMAT,
    MAX_DESCRIPTION_LENGTH,
    MAX_ID_LENGTH,
    MAX_NAME_LENGTH,
    MAX_REQUIRES,
    RESERVED_MOD_IDS,
    SHA256_PATTERN,
    SLUG_PATTERN,
    SUPPORTED_SOURCE_KIND,
    V1_FORMAT_VERSION,
    V2_FORMAT_VERSION,
    NormalizedCatalog,
    ReleaseRecord,
    ReleaseRequirement,
    ReleaseVersionRange,
    ValidationError,
    _is_path_inside,
    _paths_alias,
    _reject_nonstandard_number,
    _unique_json_pairs,
    load_baseline_catalog,
    parse_canonical_version,
    parse_release_version_range,
    validate_catalog_origins,
)
from scripts.verify_source import (
    AUTHOR_METADATA_FILENAME,
    CHUNK_SIZE,
    DOCUMENTS,
    MAX_DOCUMENT_BYTES,
    MAX_TREE_BYTES,
    MAX_TREE_DEPTH,
    MAX_TREE_FILES,
    TREE_HEADER,
    _parse_v2_mod_document,
    _v2_required_features_error,
    _validate_payload_blob_path,
)

STAGE_MANIFEST_FORMAT = "gen3-mod-hub-offline-stage"
STAGE_MANIFEST_FORMAT_VERSION = 1
MAX_JSON_BYTES = 4 * 1024 * 1024

ENGINE_OFFLINE_HANDOFF = {
    "retained_layout": "retained/<mod_id>/<delivery_tree_sha256>",
    "supports_offline_profile_reinstall": True,
    "supports_fresh_https_install_offline": False,
    "engine_blocker": (
        "gen3-engine default_materialize_remote_mod (src/modding/mod_hub.cpp) fails closed "
        "for https:// origins under GEN3_TEST_NO_NETWORK=1 without an explicit opt-in "
        "offline retained-store or source-mirror materializer."
    ),
}

AdvisoryKind = Literal["pack_advisory", "pack_choices_advisory", "accepted_history"]
PathEntryKind = Literal[
    "absent",
    "directory",
    "regular_file",
    "symlink_or_reparse",
    "not_a_directory",
    "other",
    "io_error",
]
ADVISORY_CHOICES_ROOT_ALLOWED_KEYS = frozenset(
    {"format", "format_version", "provisional", "mods", "packs"}
)
ADVISORY_CHOICES_MOD_ALLOWED_KEYS = MOD_ALLOWED_KEYS - frozenset({"required_features"})


@dataclass(frozen=True, slots=True)
class OfflineStageConfig:
    catalog_path: Path
    output_dir: Path
    retained_roots: tuple[Path, ...] = ()
    artifact_bindings: Mapping[tuple[str, str], Path] = field(
        default_factory=lambda: MappingProxyType({})
    )
    selected_releases: tuple[tuple[str, str], ...] = ()
    approved_origins_path: Path | None = None
    pack_advisory_path: Path | None = None
    accepted_history_path: Path | None = None


@dataclass(frozen=True, slots=True)
class PreservedRecord:
    kind: str
    record_format: str
    format_version: int | None
    relative_path: str
    sha256: str
    raw_bytes: bytes


@dataclass(frozen=True, slots=True)
class ScannedFileEntry:
    relative_posix: str
    source_path: Path
    size: int


@dataclass(frozen=True, slots=True)
class VerifiedArtifactPlan:
    mod_id: str
    release: ReleaseRecord
    source_dir: Path
    files: tuple[ScannedFileEntry, ...]
    total_bytes: int


@dataclass(frozen=True, slots=True)
class StagedReleaseRecord:
    mod_id: str
    version: str
    source_kind: str
    repository: str
    commit: str
    subdir: str | None
    requires: tuple[object, ...]
    required_features: tuple[str, ...]
    engine_min: str
    sha256: str
    retained_path: str
    file_count: int
    total_bytes: int

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "id": self.mod_id,
            "version": self.version,
            "source_kind": self.source_kind,
            "repository": self.repository,
            "commit": self.commit,
        }
        if self.subdir is not None:
            payload["subdir"] = self.subdir
        payload["requires"] = list(self.requires)
        if self.required_features:
            payload["required_features"] = list(self.required_features)
        payload["engine_min"] = self.engine_min
        payload["sha256"] = self.sha256
        payload["retained_path"] = self.retained_path
        payload["file_count"] = self.file_count
        payload["total_bytes"] = self.total_bytes
        payload["verified"] = True
        return payload


@dataclass(frozen=True, slots=True)
class OfflineStageResult:
    output_dir: Path | None
    manifest_path: Path | None
    staged_releases: tuple[StagedReleaseRecord, ...]
    skipped_withdrawn: tuple[tuple[str, str, str], ...]
    preserved_records: tuple[PreservedRecord, ...]
    errors: tuple[ValidationError, ...]

    @property
    def is_valid(self) -> bool:
        return len(self.errors) == 0


def _is_symlink_or_reparse_point(path: Path) -> bool:
    try:
        entry_stat = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(entry_stat.st_mode):
        return True
    file_attributes = getattr(entry_stat, "st_file_attributes", 0)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
    return bool(file_attributes & reparse_flag)


def _inspect_path_entry(path: Path) -> tuple[PathEntryKind, str | None]:
    if _is_symlink_or_reparse_point(path):
        return ("symlink_or_reparse", None)
    try:
        entry_stat = os.lstat(path)
    except FileNotFoundError:
        return ("absent", None)
    except NotADirectoryError:
        return ("not_a_directory", None)
    except OSError as error:
        return ("io_error", str(error))
    if stat.S_ISLNK(entry_stat.st_mode):
        return ("symlink_or_reparse", None)
    file_attributes = getattr(entry_stat, "st_file_attributes", 0)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
    if bool(file_attributes & reparse_flag):
        return ("symlink_or_reparse", None)
    if stat.S_ISDIR(entry_stat.st_mode):
        return ("directory", None)
    if stat.S_ISREG(entry_stat.st_mode):
        return ("regular_file", None)
    return ("other", None)


def _has_unsafe_raw_segments(raw_path: Path) -> bool:
    raw_text = str(raw_path)
    return not raw_text or "\x00" in raw_text or ".." in raw_path.parts


def _iter_ancestor_prefixes(raw_path: Path) -> list[Path]:
    abs_path = Path(os.path.abspath(raw_path))
    parts = abs_path.parts
    if not parts:
        return []
    current = Path(parts[0])
    prefixes: list[Path] = []
    for part in parts[1:]:
        current = current / part
        prefixes.append(current)
    return prefixes


def _validate_output_dir_path(output_dir: Path, errors: list[ValidationError]) -> bool:
    subject = str(output_dir)
    if _has_unsafe_raw_segments(output_dir):
        errors.append(
            ValidationError(
                subject,
                "unsafe_output_path",
                "output path must not contain '..' traversal segments or NUL bytes",
            )
        )
        return False

    prefixes = _iter_ancestor_prefixes(output_dir)
    if not prefixes:
        errors.append(
            ValidationError(
                subject,
                "unsafe_output_path",
                "output directory must not be a filesystem root",
            )
        )
        return False

    for ancestor in prefixes[:-1]:
        kind, detail = _inspect_path_entry(ancestor)
        if kind == "symlink_or_reparse":
            errors.append(
                ValidationError(
                    subject,
                    "unsafe_output_path",
                    f"output parent ancestor must not be a symlink or reparse point: {ancestor}",
                )
            )
            return False
        if kind == "absent":
            errors.append(
                ValidationError(
                    subject,
                    "missing_output_parent",
                    f"output parent directory must already exist: {output_dir.parent}",
                )
            )
            return False
        if kind == "io_error":
            errors.append(
                ValidationError(
                    subject,
                    "io_error",
                    f"cannot inspect output ancestor {ancestor}: {detail}",
                )
            )
            return False
        if kind != "directory":
            errors.append(
                ValidationError(
                    subject,
                    "unsafe_output_path",
                    f"output ancestor is not a regular directory: {ancestor}",
                )
            )
            return False

    leaf = prefixes[-1]
    kind, detail = _inspect_path_entry(leaf)
    if kind == "absent":
        return True
    if kind == "symlink_or_reparse":
        errors.append(
            ValidationError(
                subject,
                "unsafe_output_path",
                "output directory must not be a symlink or reparse point",
            )
        )
        return False
    if kind == "io_error":
        errors.append(
            ValidationError(subject, "io_error", f"cannot inspect output directory: {detail}")
        )
        return False
    if kind == "directory":
        try:
            has_entries = any(leaf.iterdir())
        except OSError as error:
            errors.append(
                ValidationError(subject, "io_error", f"cannot inspect output directory: {error}")
            )
            return False
        if has_entries:
            errors.append(
                ValidationError(
                    subject,
                    "output_not_empty",
                    "output directory already exists and is not empty; refusing to overwrite",
                )
            )
            return False
        errors.append(
            ValidationError(
                subject,
                "output_exists",
                "output directory already exists; refusing to replace or write into an existing directory",
            )
        )
        return False

    errors.append(
        ValidationError(
            subject,
            "unsafe_output_path",
            "output path already exists and is not a directory",
        )
    )
    return False


def _validate_existing_directory_path(
    dir_path: Path,
    subject: str,
    missing_code: str,
    missing_message: str,
    errors: list[ValidationError],
) -> bool:
    if _has_unsafe_raw_segments(dir_path):
        errors.append(
            ValidationError(
                subject,
                "unsafe_path",
                "directory path must not contain '..' traversal segments or NUL bytes",
            )
        )
        return False

    prefixes = _iter_ancestor_prefixes(dir_path)
    for ancestor in prefixes[:-1]:
        kind, detail = _inspect_path_entry(ancestor)
        if kind == "symlink_or_reparse":
            errors.append(
                ValidationError(
                    subject,
                    "unsafe_path",
                    f"directory ancestor must not be a symlink or reparse point: {ancestor}",
                )
            )
            return False
        if kind == "absent":
            errors.append(ValidationError(subject, missing_code, missing_message))
            return False
        if kind == "io_error":
            errors.append(
                ValidationError(
                    subject, "io_error", f"cannot inspect directory ancestor {ancestor}: {detail}"
                )
            )
            return False
        if kind != "directory":
            errors.append(
                ValidationError(
                    subject,
                    "unsafe_path",
                    f"directory ancestor is not a regular directory: {ancestor}",
                )
            )
            return False

    if prefixes:
        kind, detail = _inspect_path_entry(prefixes[-1])
        if kind == "symlink_or_reparse":
            errors.append(
                ValidationError(
                    subject,
                    "unsafe_path",
                    "directory must not be a symlink or reparse point",
                )
            )
            return False
        if kind == "absent":
            errors.append(ValidationError(subject, missing_code, missing_message))
            return False
        if kind == "io_error":
            errors.append(
                ValidationError(subject, "io_error", f"cannot inspect directory: {detail}")
            )
            return False
        if kind != "directory":
            errors.append(
                ValidationError(subject, "unsafe_path", "path must be a regular directory")
            )
            return False
    return True


def _validate_existing_regular_file_path(
    file_path: Path,
    subject: str,
    errors: list[ValidationError],
) -> bool:
    if _has_unsafe_raw_segments(file_path):
        errors.append(
            ValidationError(
                subject,
                "unsafe_path",
                "input path must not contain '..' traversal segments or NUL bytes",
            )
        )
        return False

    prefixes = _iter_ancestor_prefixes(file_path)
    if not prefixes:
        errors.append(
            ValidationError(subject, "unsafe_path", "input path must be a regular file")
        )
        return False

    for ancestor in prefixes[:-1]:
        kind, detail = _inspect_path_entry(ancestor)
        if kind == "symlink_or_reparse":
            errors.append(
                ValidationError(
                    subject,
                    "unsafe_path",
                    f"input path ancestor must not be a symlink or reparse point: {ancestor}",
                )
            )
            return False
        if kind == "absent":
            errors.append(ValidationError(subject, "missing_file", f"file not found: {file_path}"))
            return False
        if kind == "io_error":
            errors.append(
                ValidationError(
                    subject, "io_error", f"cannot inspect input ancestor {ancestor}: {detail}"
                )
            )
            return False
        if kind != "directory":
            errors.append(
                ValidationError(
                    subject,
                    "unsafe_path",
                    f"input path ancestor is not a regular directory: {ancestor}",
                )
            )
            return False

    kind, detail = _inspect_path_entry(prefixes[-1])
    if kind == "symlink_or_reparse":
        errors.append(
            ValidationError(
                subject,
                "unsafe_path",
                "input file must be a regular file (symlink or reparse point refused)",
            )
        )
        return False
    if kind == "absent":
        errors.append(ValidationError(subject, "missing_file", f"file not found: {file_path}"))
        return False
    if kind == "io_error":
        errors.append(ValidationError(subject, "io_error", f"cannot inspect file: {detail}"))
        return False
    if kind != "regular_file":
        errors.append(ValidationError(subject, "unsafe_path", "input path must be a regular file"))
        return False
    return True


def _validate_relative_parent_dirs(
    root_dir: Path,
    relative_posix: str,
    target: str,
    errors: list[ValidationError],
) -> bool:
    segments = relative_posix.split("/")
    current = root_dir
    for segment in segments[:-1]:
        current = current / segment
        kind, detail = _inspect_path_entry(current)
        if kind == "symlink_or_reparse":
            errors.append(
                ValidationError(
                    target,
                    "unsafe_path",
                    f"directory became symlink or reparse point during staging: {segment!r}",
                )
            )
            return False
        if kind == "io_error":
            errors.append(
                ValidationError(target, "io_error", f"cannot inspect artifact directory: {detail}")
            )
            return False
        if kind != "directory":
            errors.append(
                ValidationError(
                    target,
                    "unsafe_path",
                    f"artifact parent directory changed before copy: {segment!r}",
                )
            )
            return False
    return True


def _open_regular_file_readonly(
    file_path: Path,
    subject: str,
    errors: list[ValidationError],
) -> io.BufferedReader | None:
    if _is_symlink_or_reparse_point(file_path):
        errors.append(
            ValidationError(
                subject,
                "unsafe_path",
                "regular file required (symlink or reparse point refused)",
            )
        )
        return None
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        file_descriptor = os.open(file_path, flags)
    except OSError as error:
        if error.errno == errno.ELOOP:
            errors.append(
                ValidationError(
                    subject,
                    "unsafe_path",
                    "regular file required (symlink refused while opening)",
                )
            )
            return None
        errors.append(ValidationError(subject, "io_error", f"cannot open file: {error}"))
        return None

    try:
        opened_stat = os.fstat(file_descriptor)
    except OSError as error:
        os.close(file_descriptor)
        errors.append(ValidationError(subject, "io_error", f"cannot inspect opened file: {error}"))
        return None

    if not stat.S_ISREG(opened_stat.st_mode):
        os.close(file_descriptor)
        errors.append(
            ValidationError(subject, "unsafe_path", "opened path is not a regular file")
        )
        return None

    try:
        return os.fdopen(file_descriptor, "rb")
    except OSError as error:
        os.close(file_descriptor)
        errors.append(ValidationError(subject, "io_error", f"cannot read opened file: {error}"))
        return None


def _sha256_bytes(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _format_origin(release: ReleaseRecord) -> str:
    repository = release.repository or "<missing>"
    subdir = release.source_directory
    if subdir is None:
        return f"{release.source_kind}:{repository}"
    return f"{release.source_kind}:{repository}#{subdir}"


def _read_bounded_regular_file(
    file_path: Path,
    subject: str,
    max_bytes: int,
    errors: list[ValidationError],
) -> bytes | None:
    if not _validate_existing_regular_file_path(file_path, subject, errors):
        return None

    handle = _open_regular_file_readonly(file_path, subject, errors)
    if handle is None:
        return None

    try:
        with handle:
            file_size = os.fstat(handle.fileno()).st_size
            if file_size > max_bytes:
                errors.append(
                    ValidationError(
                        subject,
                        "file_too_large",
                        f"file exceeds maximum allowed size of {max_bytes} bytes",
                    )
                )
                return None
            content = handle.read(max_bytes + 1)
    except OSError as error:
        errors.append(ValidationError(subject, "io_error", f"cannot read file: {error}"))
        return None

    if len(content) > max_bytes:
        errors.append(
            ValidationError(
                subject,
                "file_too_large",
                f"file exceeds maximum allowed size of {max_bytes} bytes",
            )
        )
        return None
    return content


def _parse_strict_json_bytes(
    raw_bytes: bytes,
    subject: str,
    code: str,
    errors: list[ValidationError],
) -> object | None:
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as error:
        errors.append(ValidationError(subject, code, f"file must be valid UTF-8: {error}"))
        return None
    try:
        return json.loads(
            text,
            object_pairs_hook=_unique_json_pairs,
            parse_constant=_reject_nonstandard_number,
        )
    except ValueError as error:
        errors.append(ValidationError(subject, code, f"invalid JSON: {error}"))
        return None


def parse_release_selector(raw_value: str) -> tuple[str, str] | None:
    if "@" not in raw_value:
        return None
    mod_id, version = raw_value.split("@", 1)
    if (
        len(mod_id) > MAX_ID_LENGTH
        or SLUG_PATTERN.fullmatch(mod_id) is None
        or mod_id in RESERVED_MOD_IDS
        or parse_canonical_version(version) is None
    ):
        return None
    return (mod_id, version)


def _check_output_and_input_paths(config: OfflineStageConfig) -> list[ValidationError]:
    errors: list[ValidationError] = []
    output_dir = config.output_dir
    _validate_output_dir_path(output_dir, errors)

    input_files: list[tuple[str, Path]] = [("catalog", config.catalog_path)]
    if config.approved_origins_path is not None:
        input_files.append(("approved origins", config.approved_origins_path))
    if config.pack_advisory_path is not None:
        input_files.append(("pack advisory", config.pack_advisory_path))
    if config.accepted_history_path is not None:
        input_files.append(("accepted history", config.accepted_history_path))

    for _, input_file in input_files:
        _validate_existing_regular_file_path(input_file, str(input_file), errors)

    input_paths: list[tuple[str, Path]] = list(input_files)
    for index, retained_root in enumerate(config.retained_roots):
        input_paths.append((f"retained root #{index + 1}", retained_root))
    for (mod_id, version), artifact_path in sorted(config.artifact_bindings.items()):
        input_paths.append((f"artifact {mod_id}@{version}", artifact_path))

    if not config.retained_roots and not config.artifact_bindings:
        errors.append(
            ValidationError(
                "--retained-root",
                "missing_artifact_source",
                "staging requires at least one explicit --retained-root or --artifact source",
            )
        )

    for retained_root in config.retained_roots:
        _validate_existing_directory_path(
            retained_root,
            str(retained_root),
            "missing_retained_root",
            f"retained root directory does not exist: {retained_root}",
            errors,
        )

    for (mod_id, version), artifact_path in sorted(config.artifact_bindings.items()):
        target = f"{mod_id}@{version}"
        _validate_existing_directory_path(
            artifact_path,
            target,
            "missing_retained_artifact",
            f"explicit artifact directory does not exist for '{target}': {artifact_path}",
            errors,
        )

    for label, input_path in input_paths:
        try:
            overlaps = (
                _paths_alias(output_dir, input_path)
                or _is_path_inside(output_dir, input_path)
                or _is_path_inside(input_path, output_dir)
            )
        except OSError as error:
            errors.append(
                ValidationError(
                    str(output_dir),
                    "io_error",
                    f"cannot compare output directory against {label}: {error}",
                )
            )
            continue
        if overlaps:
            errors.append(
                ValidationError(
                    str(output_dir),
                    "output_aliases_input",
                    f"output directory must not overlap {label} ({input_path})",
                )
            )

    return errors


def _validate_catalog_origin_continuity(
    catalog: NormalizedCatalog,
    errors: list[ValidationError],
) -> None:
    for mod in catalog.sorted_mods():
        baseline_origin: ApprovedOrigin | None = None
        for release in mod.sorted_releases():
            if not release.is_active:
                continue
            target = f"{mod.mod_id}@{release.version}"
            if release.source_kind != SUPPORTED_SOURCE_KIND:
                errors.append(
                    ValidationError(
                        target,
                        "unsupported_source_kind",
                        f"unsupported source_kind '{release.source_kind}'",
                    )
                )
                continue
            canonical_repo = validate_canonical_repository(release.repository)
            if canonical_repo is None:
                errors.append(
                    ValidationError(
                        target,
                        "invalid_repository",
                        "'repository' must be a canonical HTTPS Git repository URL without local paths, credentials, query, fragment, or trailing slash",
                    )
                )
                continue
            if release.commit is None or COMMIT_SHA_PATTERN.fullmatch(release.commit) is None:
                errors.append(
                    ValidationError(
                        target,
                        "unpinned_commit",
                        "'commit' must be a 40-character lowercase hexadecimal Git SHA",
                    )
                )
                continue
            canonical_subdir: str | None = None
            if release.subdir is not None:
                subdir_ok, canonical_subdir = validate_canonical_subdir(release.subdir)
                if not subdir_ok:
                    errors.append(
                        ValidationError(
                            target,
                            "invalid_subdir",
                            "'subdir' must be a valid relative POSIX path or '.'",
                        )
                    )
                    continue

            current_origin = ApprovedOrigin(
                source_kind=release.source_kind,
                repository=canonical_repo,
                subdir=canonical_subdir,
            )
            if baseline_origin is None:
                baseline_origin = current_origin
            elif current_origin != baseline_origin:
                errors.append(
                    ValidationError(
                        target,
                        "origin_continuity_error",
                        (
                            f"competing origin '{current_origin.format_display()}' conflicts with "
                            f"pinned origin '{baseline_origin.format_display()}'"
                        ),
                    )
                )


def _load_and_validate_catalog(
    catalog_path: Path,
    errors: list[ValidationError],
) -> tuple[NormalizedCatalog | None, int | None, PreservedRecord | None]:
    subject = str(catalog_path)
    raw_bytes = _read_bounded_regular_file(catalog_path, subject, MAX_JSON_BYTES, errors)
    if raw_bytes is None:
        return None, None, None

    parsed = _parse_strict_json_bytes(raw_bytes, subject, "invalid_catalog", errors)
    if parsed is None:
        return None, None, None
    if not isinstance(parsed, dict):
        errors.append(
            ValidationError(subject, "invalid_catalog", "catalog root must be a JSON object")
        )
        return None, None, None

    raw_format = parsed.get("format")
    raw_version = parsed.get("format_version")
    if raw_format != INDEX_FORMAT:
        errors.append(
            ValidationError(
                subject,
                "invalid_catalog",
                f"catalog 'format' must be '{INDEX_FORMAT}'",
            )
        )
        return None, None, None
    if type(raw_version) is not int or raw_version not in (V1_FORMAT_VERSION, V2_FORMAT_VERSION):
        errors.append(
            ValidationError(
                subject,
                "invalid_catalog",
                "catalog 'format_version' must be integer 1 or 2",
            )
        )
        return None, None, None

    catalog, load_errors = load_baseline_catalog(catalog_path)
    if load_errors or catalog is None:
        for error in load_errors:
            errors.append(ValidationError(subject, "invalid_catalog", error.message))
        return None, None, None

    reread_bytes = _read_bounded_regular_file(catalog_path, subject, MAX_JSON_BYTES, errors)
    if reread_bytes is None or reread_bytes != raw_bytes:
        errors.append(
            ValidationError(
                subject,
                "io_error",
                "catalog file changed during validation",
            )
        )
        return None, None, None

    _validate_catalog_origin_continuity(catalog, errors)
    if errors:
        return None, None, None

    rel_name = "catalog/index.json" if raw_version == V1_FORMAT_VERSION else "catalog/index.v2.json"
    preserved = PreservedRecord(
        kind="catalog",
        record_format=INDEX_FORMAT,
        format_version=raw_version,
        relative_path=rel_name,
        sha256=_sha256_bytes(raw_bytes),
        raw_bytes=raw_bytes,
    )
    return catalog, raw_version, preserved


def _load_and_validate_approved_origins(
    origins_path: Path,
    catalog: NormalizedCatalog,
    errors: list[ValidationError],
) -> tuple[dict[str, object] | None, PreservedRecord | None]:
    subject = str(origins_path)
    raw_bytes = _read_bounded_regular_file(origins_path, subject, MAX_JSON_BYTES, errors)
    if raw_bytes is None:
        return None, None

    parsed = _parse_strict_json_bytes(raw_bytes, subject, "invalid_approved_origins", errors)
    if parsed is None:
        return None, None
    if not isinstance(parsed, dict):
        errors.append(
            ValidationError(
                subject,
                "invalid_approved_origins",
                "approved origins JSON root must be an object mapping mod id to origin",
            )
        )
        return None, None

    origin_errors = validate_catalog_origins(catalog, parsed)
    if origin_errors:
        errors.extend(origin_errors)
        return None, None

    preserved = PreservedRecord(
        kind="approved_origins",
        record_format="gen3-mod-hub-approved-origins",
        format_version=None,
        relative_path="catalog/approved-origins.json",
        sha256=_sha256_bytes(raw_bytes),
        raw_bytes=raw_bytes,
    )
    return parsed, preserved


def _check_no_self_claim_keys(
    value: object,
    subject: str,
    errors: list[ValidationError],
    *,
    allow_approved_origins_root: bool = False,
    depth: int = 0,
) -> None:
    if depth > 32:
        errors.append(
            ValidationError(subject, "invalid_advisory", "advisory nesting exceeds depth limit")
        )
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                continue
            if key in SELF_CLAIM_KEYS:
                errors.append(
                    ValidationError(
                        subject,
                        "self_claimed_authority",
                        f"advisory record must not contain self-claimed authority key '{key}'",
                    )
                )
            if key == "approved_origins" and not (depth == 0 and allow_approved_origins_root):
                errors.append(
                    ValidationError(
                        subject,
                        "self_claimed_authority",
                        "advisory record must not embed nested 'approved_origins'",
                    )
                )
            _check_no_self_claim_keys(
                item,
                subject,
                errors,
                allow_approved_origins_root=allow_approved_origins_root,
                depth=depth + 1,
            )
    elif isinstance(value, list):
        for item in value:
            _check_no_self_claim_keys(
                item,
                subject,
                errors,
                allow_approved_origins_root=allow_approved_origins_root,
                depth=depth + 1,
            )


def _is_valid_slug(value: object) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= MAX_ID_LENGTH
        and SLUG_PATTERN.fullmatch(value) is not None
        and value not in RESERVED_MOD_IDS
    )


def _validate_advisory_object_keys(
    raw_object: Mapping[str, object],
    required_keys: frozenset[str],
    allowed_keys: frozenset[str],
    subject: str,
    errors: list[ValidationError],
) -> bool:
    ok = True
    for key in sorted(raw_object.keys()):
        if not isinstance(key, str):
            errors.append(
                ValidationError(subject, "invalid_advisory", "object keys must be strings")
            )
            ok = False
            continue
        if key in DYNAMIC_CHOICE_KEYS:
            errors.append(
                ValidationError(
                    subject,
                    "invalid_advisory",
                    f"dynamic choice key '{key}' is forbidden in advisory record",
                )
            )
            ok = False
        elif key not in allowed_keys:
            errors.append(
                ValidationError(
                    subject,
                    "invalid_advisory",
                    f"unexpected key '{key}' in advisory record",
                )
            )
            ok = False
    for required in sorted(required_keys):
        if required not in raw_object:
            errors.append(
                ValidationError(
                    subject,
                    "invalid_advisory",
                    f"missing required key '{required}' in advisory record",
                )
            )
            ok = False
    return ok


def _append_choice_parse_errors(
    subject: str,
    parse_errors: Sequence[PackChoiceValidationError],
    errors: list[ValidationError],
) -> None:
    for parse_error in parse_errors:
        code = (
            "self_claimed_authority"
            if parse_error.code == "self_claimed_authority"
            else "invalid_advisory"
        )
        errors.append(
            ValidationError(
                f"{subject}:{parse_error.path}",
                code,
                parse_error.message,
            )
        )


def _validate_reviewed_origin_dict(
    raw_origin: object,
    subject: str,
    errors: list[ValidationError],
) -> tuple[str, str, str | None] | None:
    if not isinstance(raw_origin, dict):
        errors.append(
            ValidationError(subject, "invalid_advisory", "'reviewed_origin' must be an object")
        )
        return None
    for key in sorted(raw_origin.keys()):
        if not isinstance(key, str) or key not in ORIGIN_ALLOWED_KEYS:
            errors.append(
                ValidationError(
                    subject,
                    "invalid_advisory",
                    f"unexpected key {key!r} in 'reviewed_origin'",
                )
            )
            return None
    canonical_repo = validate_canonical_repository(raw_origin.get("repository"))
    if canonical_repo is None:
        errors.append(
            ValidationError(
                subject,
                "invalid_repository",
                "'reviewed_origin.repository' must be a canonical HTTPS Git repository URL",
            )
        )
        return None
    raw_commit = raw_origin.get("commit")
    if not isinstance(raw_commit, str) or COMMIT_SHA_PATTERN.fullmatch(raw_commit) is None:
        errors.append(
            ValidationError(
                subject,
                "unpinned_commit",
                "'reviewed_origin.commit' must be a 40-character lowercase hexadecimal Git SHA",
            )
        )
        return None
    canonical_subdir: str | None = None
    if "subdir" in raw_origin and raw_origin["subdir"] is not None:
        subdir_ok, canonical_subdir = validate_canonical_subdir(raw_origin["subdir"])
        if not subdir_ok:
            errors.append(
                ValidationError(
                    subject,
                    "invalid_subdir",
                    "'reviewed_origin.subdir' must be a valid relative POSIX path or '.'",
                )
            )
            return None
    return (canonical_repo, raw_commit, canonical_subdir)


def _verify_pin_matches_catalog(
    raw_pin: object,
    active_releases: Mapping[tuple[str, str], ReleaseRecord],
    subject: str,
    errors: list[ValidationError],
    *,
    allowed_keys: frozenset[str] | None = None,
) -> PackMemberPin | None:
    if not isinstance(raw_pin, dict):
        errors.append(ValidationError(subject, "invalid_advisory", "member pin must be an object"))
        return None
    if allowed_keys is not None and not _validate_advisory_object_keys(
        raw_pin, frozenset({"id", "version", "reviewed_origin", "sha256"}), allowed_keys, subject, errors
    ):
        return None
    if "kind" in raw_pin and raw_pin["kind"] != "mod":
        errors.append(
            ValidationError(
                subject,
                "invalid_advisory",
                f"mod pin 'kind' must be 'mod', got {raw_pin['kind']!r}",
            )
        )
        return None

    mod_id = raw_pin.get("id")
    version = raw_pin.get("version")
    sha256 = raw_pin.get("sha256")
    if not _is_valid_slug(mod_id) or parse_canonical_version(version) is None:
        errors.append(
            ValidationError(
                subject,
                "invalid_advisory",
                "member pin must declare valid slug id and canonical version",
            )
        )
        return None
    assert isinstance(mod_id, str)
    assert isinstance(version, str)
    if not isinstance(sha256, str) or SHA256_PATTERN.fullmatch(sha256) is None:
        errors.append(
            ValidationError(
                f"{subject}:{mod_id}@{version}",
                "invalid_sha256",
                "member pin sha256 must be a 64-character lowercase hexadecimal digest",
            )
        )
        return None

    origin = _validate_reviewed_origin_dict(
        raw_pin.get("reviewed_origin"), f"{subject}:{mod_id}@{version}", errors
    )
    if origin is None:
        return None

    release = active_releases.get((mod_id, version))
    if release is None:
        errors.append(
            ValidationError(
                f"{subject}:{mod_id}@{version}",
                "advisory_catalog_mismatch",
                f"advisory pin '{mod_id}@{version}' does not match any active release in pinned catalog",
            )
        )
        return None

    pin_repo, pin_commit, pin_subdir = origin
    if (
        release.sha256 != sha256
        or release.repository != pin_repo
        or release.commit != pin_commit
        or release.source_directory != pin_subdir
    ):
        errors.append(
            ValidationError(
                f"{subject}:{mod_id}@{version}",
                "advisory_catalog_mismatch",
                f"advisory pin '{mod_id}@{version}' disagrees with pinned catalog digest or origin",
            )
        )
        return None

    return PackMemberPin(
        member_id=mod_id,
        version=version,
        reviewed_origin=ReviewedOrigin(
            repository=pin_repo,
            commit=pin_commit,
            subdir=pin_subdir,
        ),
        sha256=sha256,
    )


def _check_pack_origin_attestation(
    pack_id: str,
    pack_repo: str,
    pack_subdir: str | None,
    approved_origins: Mapping[str, object] | None,
    accepted_history_origins: Mapping[str, str] | None,
    subject: str,
    errors: list[ValidationError],
) -> None:
    attested = False
    if accepted_history_origins is not None and pack_id in accepted_history_origins:
        accepted_repo = accepted_history_origins[pack_id]
        if pack_repo != accepted_repo:
            errors.append(
                ValidationError(
                    subject,
                    "origin_mismatch",
                    (
                        f"pack '{pack_id}' origin repository '{pack_repo}' conflicts with "
                        f"accepted history origin '{accepted_repo}'"
                    ),
                )
            )
            return
        attested = True

    if approved_origins is not None:
        if pack_id in approved_origins:
            raw_approved = approved_origins[pack_id]
            if not isinstance(raw_approved, Mapping):
                errors.append(
                    ValidationError(
                        subject,
                        "invalid_approved_origins",
                        f"approved origins entry for '{pack_id}' must be an object",
                    )
                )
                return
            approved_repo = raw_approved.get("repository")
            raw_approved_subdir = raw_approved.get("subdir")
            approved_subdir = None if raw_approved_subdir in (None, ".") else raw_approved_subdir
            if approved_repo != pack_repo or approved_subdir != pack_subdir:
                errors.append(
                    ValidationError(
                        subject,
                        "origin_mismatch",
                        f"pack '{pack_id}' origin disagrees with approved origins entry",
                    )
                )
                return
            attested = True

        if not attested:
            errors.append(
                ValidationError(
                    subject,
                    "unapproved_origin",
                    f"pack '{pack_id}' has no approved origin in approved origins or accepted history",
                )
            )


def _validate_advisory_mods_list(
    raw_mods: object,
    active_releases: Mapping[tuple[str, str], ReleaseRecord],
    subject: str,
    errors: list[ValidationError],
    *,
    strict_flat_advisory: bool,
) -> set[str]:
    advisory_mod_ids: set[str] = set()
    if not isinstance(raw_mods, list):
        errors.append(ValidationError(subject, "invalid_advisory", "advisory 'mods' must be a list"))
        return advisory_mod_ids
    if len(raw_mods) > MAX_ADVISORY_MODS:
        errors.append(
            ValidationError(
                subject,
                "limit_exceeded",
                f"advisory 'mods' exceeds maximum count of {MAX_ADVISORY_MODS}",
            )
        )
        return advisory_mod_ids

    seen_mod_releases: set[tuple[str, str]] = set()
    for index, mod_entry in enumerate(raw_mods):
        mod_subject = f"{subject}:mods[{index}]"
        pin = _verify_pin_matches_catalog(
            mod_entry,
            active_releases,
            mod_subject,
            errors,
            allowed_keys=ADVISORY_CHOICES_MOD_ALLOWED_KEYS if strict_flat_advisory else None,
        )
        if pin is None:
            continue
        release_key = (pin.member_id, pin.version)
        if release_key in seen_mod_releases:
            errors.append(
                ValidationError(
                    mod_subject,
                    "invalid_advisory",
                    f"duplicate advisory mod release '{pin.member_id}@{pin.version}'",
                )
            )
            continue
        seen_mod_releases.add(release_key)
        advisory_mod_ids.add(pin.member_id)

        if strict_flat_advisory and isinstance(mod_entry, dict):
            text_errors: list[PackChoiceValidationError] = []
            _validate_non_empty_text(
                mod_entry.get("name"), "name", MAX_NAME_LENGTH, f"mods[{index}]", text_errors
            )
            if text_errors:
                _append_choice_parse_errors(subject, text_errors, errors)
                continue

            raw_requires = mod_entry.get("requires", [])
            if not isinstance(raw_requires, list) or len(raw_requires) > MAX_REQUIRES:
                errors.append(
                    ValidationError(
                        mod_subject,
                        "invalid_advisory",
                        "advisory mod 'requires' must be a bounded list of mod ids",
                    )
                )
                continue
            seen_req_ids: set[str] = set()
            req_valid = True
            for req in raw_requires:
                if not _is_valid_slug(req):
                    errors.append(
                        ValidationError(
                            mod_subject,
                            "invalid_advisory",
                            f"advisory mod 'requires' entry {req!r} must be a valid slug",
                        )
                    )
                    req_valid = False
                    break
                assert isinstance(req, str)
                if req == pin.member_id:
                    errors.append(
                        ValidationError(
                            mod_subject,
                            "dependency_cycle",
                            f"advisory mod '{pin.member_id}' cannot require itself",
                        )
                    )
                    req_valid = False
                    break
                if req in seen_req_ids:
                    errors.append(
                        ValidationError(
                            mod_subject,
                            "invalid_advisory",
                            f"duplicate advisory mod 'requires' entry '{req}'",
                        )
                    )
                    req_valid = False
                    break
                seen_req_ids.add(req)
            if not req_valid:
                continue

            catalog_release = active_releases[release_key]
            if catalog_release.required_features or any(
                not isinstance(entry, str) for entry in catalog_release.requires
            ):
                errors.append(
                    ValidationError(
                        mod_subject,
                        "advisory_catalog_mismatch",
                        (
                            f"advisory mod '{pin.member_id}@{pin.version}' declares required_features "
                            "or ranged requires in catalog and is not representable in advisory mods"
                        ),
                    )
                )
                continue
            if sorted(seen_req_ids) != sorted(
                entry for entry in catalog_release.requires if isinstance(entry, str)
            ):
                errors.append(
                    ValidationError(
                        mod_subject,
                        "advisory_catalog_mismatch",
                        f"advisory mod '{pin.member_id}@{pin.version}' requires disagrees with catalog",
                    )
                )

    return advisory_mod_ids


def _parse_and_validate_nested_choice(
    raw_choice: object,
    *,
    pack_id: str,
    pack_version: str,
    pack_label: str,
    active_releases: Mapping[tuple[str, str], ReleaseRecord],
    disallowed_pack_ids: frozenset[str],
    approved_origins: Mapping[str, object] | None,
    accepted_history_origins: Mapping[str, str] | None,
    errors: list[ValidationError],
) -> ResolvedChoiceSelection | None:
    if not isinstance(raw_choice, dict):
        errors.append(
            ValidationError(pack_label, "invalid_advisory", "pack choice entry must be an object")
        )
        return None

    start_errors = len(errors)
    if not _validate_advisory_object_keys(
        raw_choice,
        HISTORY_CHOICE_REQUIRED_KEYS,
        HISTORY_CHOICE_ALLOWED_KEYS,
        pack_label,
        errors,
    ):
        return None

    choice_id = raw_choice.get("id")
    if not _is_valid_slug(choice_id):
        errors.append(
            ValidationError(
                pack_label, "invalid_advisory", f"invalid pack choice id {choice_id!r}"
            )
        )
        return None
    assert isinstance(choice_id, str)
    choice_label_subject = f"{pack_label}#{choice_id}"

    choice_parse_errors: list[PackChoiceValidationError] = []
    label: str | None = None
    if "label" in raw_choice:
        label = _validate_non_empty_text(
            raw_choice["label"], "label", MAX_CHOICE_LABEL_LENGTH, choice_label_subject, choice_parse_errors
        )

    raw_members = raw_choice.get("members")
    deduped_members: list[PackMemberPin] = []
    seen_members_by_id: dict[str, PackMemberPin] = {}
    if not isinstance(raw_members, list) or not raw_members:
        errors.append(
            ValidationError(
                choice_label_subject,
                "invalid_advisory",
                "pack choice 'members' must be a non-empty list",
            )
        )
    elif len(raw_members) > MAX_RESOLVED_MEMBERS:
        errors.append(
            ValidationError(
                choice_label_subject,
                "limit_exceeded",
                f"pack choice 'members' exceeds maximum count of {MAX_RESOLVED_MEMBERS}",
            )
        )
    else:
        for raw_member in raw_members:
            pin = _verify_pin_matches_catalog(
                raw_member,
                active_releases,
                choice_label_subject,
                errors,
                allowed_keys=MOD_PIN_ALLOWED_KEYS,
            )
            if pin is None:
                continue
            existing_member = seen_members_by_id.get(pin.member_id)
            if existing_member is not None:
                if existing_member != pin:
                    errors.append(
                        ValidationError(
                            choice_label_subject,
                            "version_conflict",
                            f"conflicting member pins for '{pin.member_id}'",
                        )
                    )
                continue
            seen_members_by_id[pin.member_id] = pin
            deduped_members.append(pin)

    deduped_nested_pins: list[ResolvedNestedPin] = []
    seen_nested_by_id: dict[str, ResolvedNestedPin] = {}
    if "nested_pins" in raw_choice:
        raw_nested_pins = raw_choice["nested_pins"]
        if not isinstance(raw_nested_pins, list):
            errors.append(
                ValidationError(
                    choice_label_subject,
                    "invalid_advisory",
                    "pack choice 'nested_pins' must be a list",
                )
            )
        elif len(raw_nested_pins) > MAX_NESTED_PINS:
            errors.append(
                ValidationError(
                    choice_label_subject,
                    "limit_exceeded",
                    f"pack choice 'nested_pins' exceeds maximum count of {MAX_NESTED_PINS}",
                )
            )
        else:
            for index, raw_nested in enumerate(raw_nested_pins):
                pin_subject = f"{choice_label_subject}:nested_pins[{index}]"
                if not isinstance(raw_nested, dict):
                    errors.append(
                        ValidationError(
                            pin_subject, "invalid_advisory", "nested pin must be an object"
                        )
                    )
                    continue
                if not _validate_advisory_object_keys(
                    raw_nested,
                    HISTORY_NESTED_PIN_ALLOWED_KEYS,
                    HISTORY_NESTED_PIN_ALLOWED_KEYS,
                    pin_subject,
                    errors,
                ):
                    continue
                if raw_nested.get("kind") != "pack":
                    errors.append(
                        ValidationError(
                            pin_subject,
                            "invalid_advisory",
                            f"nested pin 'kind' must be 'pack', got {raw_nested.get('kind')!r}",
                        )
                    )
                    continue
                nested_id = raw_nested.get("id")
                nested_version = raw_nested.get("version")
                nested_choice = raw_nested.get("choice")
                if not _is_valid_slug(nested_id):
                    errors.append(
                        ValidationError(
                            pin_subject, "invalid_advisory", f"invalid nested pack id {nested_id!r}"
                        )
                    )
                    continue
                assert isinstance(nested_id, str)
                if nested_id in disallowed_pack_ids:
                    errors.append(
                        ValidationError(
                            pin_subject,
                            "ambiguous_pack_id",
                            f"nested pack id '{nested_id}' collides with a mod id",
                        )
                    )
                    continue
                if nested_id == pack_id:
                    errors.append(
                        ValidationError(
                            pin_subject,
                            "dependency_cycle",
                            f"pack '{pack_id}' cannot recursively reference itself in nested_pins",
                        )
                    )
                    continue
                if parse_canonical_version(nested_version) is None:
                    errors.append(
                        ValidationError(
                            pin_subject,
                            "invalid_advisory",
                            f"invalid nested pack version {nested_version!r}",
                        )
                    )
                    continue
                assert isinstance(nested_version, str)
                if not _is_valid_slug(nested_choice):
                    errors.append(
                        ValidationError(
                            pin_subject,
                            "invalid_advisory",
                            f"invalid nested pack choice id {nested_choice!r}",
                        )
                    )
                    continue
                assert isinstance(nested_choice, str)

                nested_origin = _validate_reviewed_origin_dict(
                    raw_nested.get("reviewed_origin"), pin_subject, errors
                )
                if nested_origin is None:
                    continue
                nested_repo, nested_commit, nested_subdir = nested_origin
                _check_pack_origin_attestation(
                    nested_id,
                    nested_repo,
                    nested_subdir,
                    approved_origins,
                    accepted_history_origins,
                    pin_subject,
                    errors,
                )

                parsed_nested = ResolvedNestedPin(
                    pack_id=nested_id,
                    version=nested_version,
                    reviewed_origin=ReviewedOrigin(
                        repository=nested_repo,
                        commit=nested_commit,
                        subdir=nested_subdir,
                    ),
                    choice_id=nested_choice,
                )
                existing_nested = seen_nested_by_id.get(nested_id)
                if existing_nested is not None:
                    if existing_nested != parsed_nested:
                        errors.append(
                            ValidationError(
                                pin_subject,
                                "version_conflict",
                                f"conflicting nested_pins entries for '{nested_id}'",
                            )
                        )
                    continue
                seen_nested_by_id[nested_id] = parsed_nested
                deduped_nested_pins.append(parsed_nested)

    parsed_settings = _parse_flat_settings(
        raw_choice.get("settings"), "settings", choice_label_subject, choice_parse_errors
    )

    nested_settings_items: list[tuple[str, tuple[tuple[str, object], ...]]] = []
    if "nested_settings" in raw_choice:
        raw_nested_settings = raw_choice["nested_settings"]
        if not isinstance(raw_nested_settings, dict):
            errors.append(
                ValidationError(
                    choice_label_subject,
                    "invalid_advisory",
                    "pack choice 'nested_settings' must be an object",
                )
            )
        elif len(raw_nested_settings) > MAX_NESTED_SETTINGS_GROUPS:
            errors.append(
                ValidationError(
                    choice_label_subject,
                    "limit_exceeded",
                    f"pack choice 'nested_settings' exceeds maximum of {MAX_NESTED_SETTINGS_GROUPS} groups",
                )
            )
        else:
            for group_pack_id, raw_sub_settings in sorted(raw_nested_settings.items()):
                if not _is_valid_slug(group_pack_id):
                    errors.append(
                        ValidationError(
                            choice_label_subject,
                            "invalid_advisory",
                            f"invalid nested_settings pack key {group_pack_id!r}",
                        )
                    )
                    continue
                assert isinstance(group_pack_id, str)
                if group_pack_id in DYNAMIC_CHOICE_KEYS:
                    errors.append(
                        ValidationError(
                            choice_label_subject,
                            "invalid_advisory",
                            f"nested_settings key '{group_pack_id}' cannot encode dynamic choices",
                        )
                    )
                    continue
                if group_pack_id not in seen_nested_by_id:
                    errors.append(
                        ValidationError(
                            choice_label_subject,
                            "invalid_advisory",
                            f"nested_settings contains entries for unselected pack '{group_pack_id}'",
                        )
                    )
                    continue
                parsed_sub = _parse_flat_settings(
                    raw_sub_settings,
                    group_pack_id,
                    f"{choice_label_subject}:nested_settings",
                    choice_parse_errors,
                )
                if parsed_sub is not None:
                    nested_settings_items.append((group_pack_id, parsed_sub))

    if parsed_settings is not None and not choice_parse_errors:
        _validate_projected_profile_settings(
            parsed_settings,
            nested_settings_items,
            path=choice_label_subject,
            combination=f"{pack_id}@{pack_version}#{choice_id}",
            root_ref=f"pack:{pack_id}@{pack_version}#{choice_id}",
            errors=choice_parse_errors,
        )

    if choice_parse_errors:
        _append_choice_parse_errors(pack_label, choice_parse_errors, errors)

    if len(errors) != start_errors or parsed_settings is None:
        return None
    return ResolvedChoiceSelection(
        choice_id=choice_id,
        members=tuple(deduped_members),
        settings=parsed_settings,
        nested_pins=tuple(deduped_nested_pins),
        nested_settings=tuple(nested_settings_items),
        label=label,
    )


def _cross_check_nested_pack_graph(
    parsed_packs: Sequence[ResolvedPackChoices],
    accepted_history: AcceptedPackChoicesHistory | None,
    subject: str,
    errors: list[ValidationError],
) -> None:
    advisory_by_release: dict[tuple[str, str], ResolvedPackChoices] = {
        (pack.pack_id, pack.version): pack for pack in parsed_packs
    }
    advisory_repo_by_id: dict[str, str] = {
        pack.pack_id: pack.reviewed_origin.repository for pack in parsed_packs
    }
    history_by_release: dict[tuple[str, str], ResolvedPackChoices] = (
        {(pack.pack_id, pack.version): pack for pack in accepted_history.packs}
        if accepted_history is not None
        else {}
    )

    for root_pack in parsed_packs:
        for root_choice in root_pack.choices:
            root_subject = f"{subject}:pack:{root_pack.pack_id}@{root_pack.version}#{root_choice.choice_id}"
            root_members_by_id = {member.member_id: member for member in root_choice.members}
            root_nested_by_id = {pin.pack_id: pin for pin in root_choice.nested_pins}
            root_nested_settings_by_id = dict(root_choice.nested_settings)
            active_pack_ids = {root_pack.pack_id}
            visits = 0

            def walk_choice(current_choice: ResolvedChoiceSelection, depth: int) -> None:
                nonlocal visits
                for pin in current_choice.nested_pins:
                    visits += 1
                    if visits > MAX_EXPANSION_VISITS:
                        errors.append(
                            ValidationError(
                                root_subject,
                                "limit_exceeded",
                                "nested pack cross-check exceeded maximum visit budget",
                            )
                        )
                        return
                    if depth + 1 > MAX_EXPANSION_DEPTH:
                        errors.append(
                            ValidationError(
                                root_subject,
                                "limit_exceeded",
                                f"nested pack hierarchy exceeded maximum depth of {MAX_EXPANSION_DEPTH}",
                            )
                        )
                        return
                    if pin.pack_id in active_pack_ids:
                        errors.append(
                            ValidationError(
                                root_subject,
                                "dependency_cycle",
                                f"cyclic nested pack dependency involving '{pin.pack_id}'",
                            )
                        )
                        return

                    root_nested = root_nested_by_id.get(pin.pack_id)
                    if root_nested is None:
                        errors.append(
                            ValidationError(
                                root_subject,
                                "advisory_catalog_mismatch",
                                f"nested pack pin '{pin.format_ref()}' is missing from parent choice nested_pins",
                            )
                        )
                        return
                    if root_nested != pin:
                        errors.append(
                            ValidationError(
                                root_subject,
                                "version_conflict",
                                f"conflicting nested pack pin for '{pin.pack_id}'",
                            )
                        )
                        return

                    known_repo = advisory_repo_by_id.get(pin.pack_id)
                    if known_repo is not None and known_repo != pin.reviewed_origin.repository:
                        errors.append(
                            ValidationError(
                                root_subject,
                                "origin_mismatch",
                                f"nested pack '{pin.pack_id}' repository conflicts with advisory pack origin",
                            )
                        )
                        return

                    target_pack = advisory_by_release.get((pin.pack_id, pin.version))
                    if target_pack is None:
                        target_pack = history_by_release.get((pin.pack_id, pin.version))
                    if target_pack is None:
                        continue

                    if pin.reviewed_origin != target_pack.reviewed_origin:
                        errors.append(
                            ValidationError(
                                root_subject,
                                "origin_mismatch",
                                f"nested pack pin '{pin.format_ref()}' origin disagrees with target pack release",
                            )
                        )
                        return

                    target_choice = target_pack.choice_map().get(pin.choice_id)
                    if target_choice is None:
                        errors.append(
                            ValidationError(
                                root_subject,
                                "invalid_advisory",
                                f"nested pack '{pin.pack_id}@{pin.version}' does not advertise choice '{pin.choice_id}'",
                            )
                        )
                        return

                    for target_member in target_choice.members:
                        parent_member = root_members_by_id.get(target_member.member_id)
                        if parent_member is None:
                            errors.append(
                                ValidationError(
                                    root_subject,
                                    "advisory_catalog_mismatch",
                                    (
                                        f"parent choice omits member '{target_member.member_id}@"
                                        f"{target_member.version}' required by nested pack '{pin.format_ref()}'"
                                    ),
                                )
                            )
                            return
                        if parent_member != target_member:
                            errors.append(
                                ValidationError(
                                    root_subject,
                                    "version_conflict",
                                    f"parent choice member '{target_member.member_id}' contradicts nested pack '{pin.format_ref()}'",
                                )
                            )
                            return

                    parent_group = root_nested_settings_by_id.get(target_pack.pack_id)
                    if parent_group is not None:
                        if not _settings_tuples_equal(parent_group, target_choice.settings):
                            errors.append(
                                ValidationError(
                                    root_subject,
                                    "invalid_advisory",
                                    f"nested_settings for '{target_pack.pack_id}' contradict settings of '{pin.format_ref()}'",
                                )
                            )
                            return
                    elif target_choice.settings:
                        errors.append(
                            ValidationError(
                                root_subject,
                                "invalid_advisory",
                                f"parent choice omits required nested_settings for '{pin.format_ref()}'",
                            )
                        )
                        return

                    active_pack_ids.add(target_pack.pack_id)
                    walk_choice(target_choice, depth + 1)
                    active_pack_ids.remove(target_pack.pack_id)

            walk_choice(root_choice, 0)


def _cross_check_advisory_against_accepted_history(
    parsed_packs: Sequence[ResolvedPackChoices],
    accepted_history: AcceptedPackChoicesHistory,
    subject: str,
    errors: list[ValidationError],
) -> None:
    history_by_release = {
        (pack.pack_id, pack.version): pack for pack in accepted_history.packs
    }
    for pack in parsed_packs:
        accepted_pack = history_by_release.get((pack.pack_id, pack.version))
        if accepted_pack is None:
            continue
        pack_label = f"{subject}:pack:{pack.pack_id}@{pack.version}"
        if pack.reviewed_origin != accepted_pack.reviewed_origin:
            errors.append(
                ValidationError(
                    pack_label,
                    "origin_mismatch",
                    f"pack '{pack.pack_id}@{pack.version}' reviewed_origin changed from accepted history",
                )
            )
            continue
        if pack.default_choice != accepted_pack.default_choice:
            errors.append(
                ValidationError(
                    pack_label,
                    "advisory_catalog_mismatch",
                    f"pack '{pack.pack_id}@{pack.version}' default_choice changed from accepted history",
                )
            )
            continue

        accepted_choices = accepted_pack.choice_map()
        for choice in pack.choices:
            choice_label = f"{pack_label}#{choice.choice_id}"
            accepted_choice = accepted_choices.get(choice.choice_id)
            if accepted_choice is None:
                errors.append(
                    ValidationError(
                        choice_label,
                        "advisory_catalog_mismatch",
                        f"choice '{choice.choice_id}' of '{pack.pack_id}@{pack.version}' is absent from accepted history",
                    )
                )
                continue
            if choice.members != accepted_choice.members:
                repo_changed = len(choice.members) == len(accepted_choice.members) and any(
                    left.member_id == right.member_id
                    and left.reviewed_origin.repository != right.reviewed_origin.repository
                    for left, right in zip(choice.members, accepted_choice.members)
                )
                errors.append(
                    ValidationError(
                        choice_label,
                        "origin_mismatch" if repo_changed else "advisory_catalog_mismatch",
                        f"choice '{choice.choice_id}' members differ from accepted history",
                    )
                )
                continue
            if choice.nested_pins != accepted_choice.nested_pins:
                errors.append(
                    ValidationError(
                        choice_label,
                        "advisory_catalog_mismatch",
                        f"choice '{choice.choice_id}' nested_pins differ from accepted history",
                    )
                )
                continue
            if not _settings_tuples_equal(choice.settings, accepted_choice.settings):
                errors.append(
                    ValidationError(
                        choice_label,
                        "advisory_catalog_mismatch",
                        f"choice '{choice.choice_id}' settings differ from accepted history",
                    )
                )
                continue
            candidate_nested_settings = {
                key: value for key, value in choice.nested_settings if value
            }
            accepted_nested_settings = {
                key: value for key, value in accepted_choice.nested_settings if value
            }
            if set(candidate_nested_settings) != set(accepted_nested_settings) or any(
                not _settings_tuples_equal(
                    candidate_nested_settings[key], accepted_nested_settings[key]
                )
                for key in candidate_nested_settings
            ):
                errors.append(
                    ValidationError(
                        choice_label,
                        "advisory_catalog_mismatch",
                        f"choice '{choice.choice_id}' nested_settings differ from accepted history",
                    )
                )


def _load_and_validate_pack_advisory(
    advisory_path: Path,
    catalog: NormalizedCatalog,
    active_releases: Mapping[tuple[str, str], ReleaseRecord],
    approved_origins: Mapping[str, object] | None,
    accepted_history: AcceptedPackChoicesHistory | None,
    errors: list[ValidationError],
) -> PreservedRecord | None:
    subject = str(advisory_path)
    raw_bytes = _read_bounded_regular_file(advisory_path, subject, MAX_JSON_BYTES, errors)
    if raw_bytes is None:
        return None

    parsed = _parse_strict_json_bytes(raw_bytes, subject, "invalid_advisory", errors)
    if parsed is None:
        return None
    if not isinstance(parsed, dict):
        errors.append(
            ValidationError(subject, "invalid_advisory", "pack advisory root must be a JSON object")
        )
        return None

    _check_no_self_claim_keys(parsed, subject, errors)
    raw_format = parsed.get("format")
    raw_version = parsed.get("format_version")
    if parsed.get("provisional") is not True:
        errors.append(
            ValidationError(
                subject, "invalid_advisory", "pack advisory must declare 'provisional': true"
            )
        )

    if (
        raw_format == ADVISORY_FORMAT
        and type(raw_version) is int
        and raw_version == ADVISORY_FORMAT_VERSION
    ):
        kind: AdvisoryKind = "pack_advisory"
        rel_path = "catalog/advisory-pack-check.json"
    elif (
        raw_format == ADVISORY_CHOICES_FORMAT
        and type(raw_version) is int
        and raw_version == ADVISORY_CHOICES_FORMAT_VERSION
    ):
        kind = "pack_choices_advisory"
        rel_path = "catalog/advisory-pack-choices.json"
    else:
        errors.append(
            ValidationError(
                subject,
                "invalid_advisory",
                "pack advisory format must be v1 gen3-mod-hub-advisory-pack-check or gen3-mod-hub-advisory-pack-choices",
            )
        )
        return None

    if kind == "pack_choices_advisory":
        _validate_advisory_object_keys(
            parsed,
            ADVISORY_CHOICES_ROOT_ALLOWED_KEYS,
            ADVISORY_CHOICES_ROOT_ALLOWED_KEYS,
            subject,
            errors,
        )

    catalog_mod_ids = {mod.mod_id for mod in catalog.mods}
    advisory_mod_ids = _validate_advisory_mods_list(
        parsed.get("mods"),
        active_releases,
        subject,
        errors,
        strict_flat_advisory=(kind == "pack_choices_advisory"),
    )
    disallowed_pack_ids = frozenset(catalog_mod_ids | advisory_mod_ids)
    accepted_history_origins = (
        accepted_history.origin_map() if accepted_history is not None else None
    )

    raw_packs = parsed.get("packs")
    parsed_choices_packs: list[ResolvedPackChoices] = []
    seen_pack_releases: set[tuple[str, str]] = set()
    pack_repo_by_id: dict[str, str] = {}

    if not isinstance(raw_packs, list):
        errors.append(
            ValidationError(subject, "invalid_advisory", "advisory 'packs' must be a list")
        )
    elif len(raw_packs) > MAX_ADVISORY_PACKS:
        errors.append(
            ValidationError(
                subject,
                "limit_exceeded",
                f"advisory 'packs' exceeds maximum count of {MAX_ADVISORY_PACKS}",
            )
        )
    else:
        for pack_entry in raw_packs:
            if not isinstance(pack_entry, dict):
                errors.append(
                    ValidationError(subject, "invalid_advisory", "pack entry must be an object")
                )
                continue
            if kind == "pack_choices_advisory" and not _validate_advisory_object_keys(
                pack_entry,
                HISTORY_PACK_REQUIRED_KEYS,
                HISTORY_PACK_ALLOWED_KEYS,
                subject,
                errors,
            ):
                continue
            if pack_entry.get("kind") != "pack":
                errors.append(
                    ValidationError(
                        subject,
                        "invalid_advisory",
                        f"pack entry 'kind' must be 'pack', got {pack_entry.get('kind')!r}",
                    )
                )
                continue
            pack_id = pack_entry.get("id")
            pack_version = pack_entry.get("version")
            if not _is_valid_slug(pack_id):
                errors.append(
                    ValidationError(subject, "invalid_advisory", f"invalid pack id {pack_id!r}")
                )
                continue
            assert isinstance(pack_id, str)
            if pack_id in disallowed_pack_ids:
                errors.append(
                    ValidationError(
                        f"{subject}:{pack_id}",
                        "ambiguous_pack_id",
                        f"pack id '{pack_id}' collides with a mod id in the pinned catalog",
                    )
                )
                continue
            if parse_canonical_version(pack_version) is None:
                errors.append(
                    ValidationError(
                        f"{subject}:{pack_id}",
                        "invalid_advisory",
                        f"invalid pack version {pack_version!r}",
                    )
                )
                continue
            assert isinstance(pack_version, str)
            pack_label = f"{subject}:pack:{pack_id}@{pack_version}"
            release_key = (pack_id, pack_version)
            if release_key in seen_pack_releases:
                errors.append(
                    ValidationError(
                        pack_label,
                        "duplicate_pack_release",
                        f"advisory contains duplicate pack release '{pack_id}@{pack_version}'",
                    )
                )
                continue
            seen_pack_releases.add(release_key)

            origin = _validate_reviewed_origin_dict(
                pack_entry.get("reviewed_origin"), pack_label, errors
            )
            if origin is not None:
                existing_repo = pack_repo_by_id.get(pack_id)
                if existing_repo is not None and existing_repo != origin[0]:
                    errors.append(
                        ValidationError(
                            pack_label,
                            "origin_continuity_error",
                            (
                                f"pack '{pack_id}' has competing origin repository '{origin[0]}' "
                                f"conflicting with '{existing_repo}'"
                            ),
                        )
                    )
                else:
                    pack_repo_by_id[pack_id] = origin[0]
                _check_pack_origin_attestation(
                    pack_id,
                    origin[0],
                    origin[2],
                    approved_origins,
                    accepted_history_origins,
                    pack_label,
                    errors,
                )

            if kind == "pack_advisory":
                members = pack_entry.get("members")
                if not isinstance(members, list) or not members:
                    errors.append(
                        ValidationError(
                            pack_label, "invalid_advisory", "flat pack must declare non-empty members"
                        )
                    )
                    continue
                for member in members:
                    _verify_pin_matches_catalog(
                        member,
                        active_releases,
                        pack_label,
                        errors,
                        allowed_keys=MOD_PIN_ALLOWED_KEYS,
                    )
            else:
                pack_parse_errors: list[PackChoiceValidationError] = []
                pack_name = _validate_non_empty_text(
                    pack_entry.get("name"), "name", MAX_NAME_LENGTH, pack_label, pack_parse_errors
                )
                description: str | None = None
                if "description" in pack_entry:
                    description = _validate_non_empty_text(
                        pack_entry["description"],
                        "description",
                        MAX_DESCRIPTION_LENGTH,
                        pack_label,
                        pack_parse_errors,
                    )
                authors: tuple[str, ...] = ()
                if "authors" in pack_entry:
                    parsed_authors = _parse_authors(
                        pack_entry["authors"], pack_label, pack_parse_errors
                    )
                    if parsed_authors is not None:
                        authors = parsed_authors
                if pack_parse_errors:
                    _append_choice_parse_errors(subject, pack_parse_errors, errors)

                choices = pack_entry.get("choices")
                default_choice = pack_entry.get("default_choice")
                if not isinstance(choices, list) or not choices:
                    errors.append(
                        ValidationError(
                            pack_label,
                            "invalid_advisory",
                            "pack choices entry must declare non-empty choices",
                        )
                    )
                    continue
                if len(choices) > MAX_CHOICES_PER_PACK:
                    errors.append(
                        ValidationError(
                            pack_label,
                            "limit_exceeded",
                            f"pack choices entry exceeds maximum count of {MAX_CHOICES_PER_PACK}",
                        )
                    )
                    continue

                seen_choice_ids: set[str] = set()
                parsed_choices: list[ResolvedChoiceSelection] = []
                for choice in choices:
                    parsed_choice = _parse_and_validate_nested_choice(
                        choice,
                        pack_id=pack_id,
                        pack_version=pack_version,
                        pack_label=pack_label,
                        active_releases=active_releases,
                        disallowed_pack_ids=disallowed_pack_ids,
                        approved_origins=approved_origins,
                        accepted_history_origins=accepted_history_origins,
                        errors=errors,
                    )
                    if parsed_choice is None:
                        continue
                    if parsed_choice.choice_id in seen_choice_ids:
                        errors.append(
                            ValidationError(
                                pack_label,
                                "invalid_advisory",
                                f"pack choices entry declares duplicate choice '{parsed_choice.choice_id}'",
                            )
                        )
                        continue
                    seen_choice_ids.add(parsed_choice.choice_id)
                    parsed_choices.append(parsed_choice)

                if not _is_valid_slug(default_choice) or default_choice not in seen_choice_ids:
                    errors.append(
                        ValidationError(
                            pack_label,
                            "invalid_advisory",
                            f"pack 'default_choice' {default_choice!r} is missing from choices",
                        )
                    )
                    continue
                assert isinstance(default_choice, str)

                if origin is not None and pack_name is not None:
                    parsed_choices_packs.append(
                        ResolvedPackChoices(
                            pack_id=pack_id,
                            version=pack_version,
                            name=pack_name,
                            reviewed_origin=ReviewedOrigin(
                                repository=origin[0],
                                commit=origin[1],
                                subdir=origin[2],
                            ),
                            default_choice=default_choice,
                            choices=tuple(parsed_choices),
                            description=description,
                            authors=authors,
                        )
                    )

    if not errors and kind == "pack_choices_advisory":
        _cross_check_nested_pack_graph(parsed_choices_packs, accepted_history, subject, errors)
        if not errors and accepted_history is not None:
            _cross_check_advisory_against_accepted_history(
                parsed_choices_packs, accepted_history, subject, errors
            )

    if errors:
        return None
    assert isinstance(raw_format, str)
    assert type(raw_version) is int
    return PreservedRecord(
        kind=kind,
        record_format=raw_format,
        format_version=raw_version,
        relative_path=rel_path,
        sha256=_sha256_bytes(raw_bytes),
        raw_bytes=raw_bytes,
    )


def _load_and_validate_accepted_history(
    history_path: Path,
    catalog: NormalizedCatalog,
    active_releases: Mapping[tuple[str, str], ReleaseRecord],
    approved_origins: Mapping[str, object] | None,
    errors: list[ValidationError],
) -> tuple[AcceptedPackChoicesHistory | None, PreservedRecord | None]:
    subject = str(history_path)
    raw_bytes = _read_bounded_regular_file(history_path, subject, MAX_JSON_BYTES, errors)
    if raw_bytes is None:
        return None, None

    parsed = _parse_strict_json_bytes(raw_bytes, subject, "invalid_accepted_history", errors)
    if parsed is None:
        return None, None
    if not isinstance(parsed, dict):
        errors.append(
            ValidationError(
                subject, "invalid_accepted_history", "accepted history root must be a JSON object"
            )
        )
        return None, None

    _check_no_self_claim_keys(parsed, subject, errors, allow_approved_origins_root=True)
    history, parse_errors = parse_accepted_choices_history(parsed)
    for parse_error in parse_errors:
        errors.append(
            ValidationError(
                f"{subject}:{parse_error.path}",
                parse_error.code,
                parse_error.message,
            )
        )
    if history is None or parse_errors:
        return None, None

    catalog_mod_ids = {mod.mod_id for mod in catalog.mods}
    history_mod_ids: set[str] = set()
    if "mods" in parsed:
        history_mod_ids = _validate_advisory_mods_list(
            parsed["mods"],
            active_releases,
            subject,
            errors,
            strict_flat_advisory=True,
        )
    disallowed_pack_ids = frozenset(catalog_mod_ids | history_mod_ids)
    history_origin_map = history.origin_map()

    for pack_id, pack_repo in sorted(history.approved_origins):
        if validate_canonical_repository(pack_repo) is None:
            errors.append(
                ValidationError(
                    f"{subject}:approved_origins:{pack_id}",
                    "invalid_repository",
                    "accepted history approved_origins must use canonical HTTPS URLs",
                )
            )
            continue
        if pack_id in disallowed_pack_ids:
            errors.append(
                ValidationError(
                    f"{subject}:approved_origins:{pack_id}",
                    "ambiguous_pack_id",
                    f"accepted history approved_origins key '{pack_id}' collides with a mod id",
                )
            )
            continue
        if approved_origins is not None and pack_id in approved_origins:
            raw_approved = approved_origins[pack_id]
            if isinstance(raw_approved, Mapping) and raw_approved.get("repository") != pack_repo:
                errors.append(
                    ValidationError(
                        f"{subject}:approved_origins:{pack_id}",
                        "origin_mismatch",
                        (
                            f"accepted history origin '{pack_repo}' for pack '{pack_id}' "
                            "disagrees with approved origins"
                        ),
                    )
                )

    for pack_record in history.packs:
        pack_id = pack_record.pack_id
        pack_version = pack_record.version
        pack_label = f"{subject}:pack:{pack_id}@{pack_version}"
        if pack_id in disallowed_pack_ids:
            errors.append(
                ValidationError(
                    f"{subject}:pack:{pack_id}",
                    "ambiguous_pack_id",
                    f"accepted history pack id '{pack_id}' collides with catalog mod id",
                )
            )
        if approved_origins is not None and pack_id in approved_origins:
            _check_pack_origin_attestation(
                pack_id,
                pack_record.reviewed_origin.repository,
                pack_record.reviewed_origin.subdir,
                approved_origins,
                history_origin_map,
                pack_label,
                errors,
            )

        for choice_record in pack_record.choices:
            choice_id = choice_record.choice_id
            for member in choice_record.members:
                release = active_releases.get((member.member_id, member.version))
                member_label = (
                    f"{subject}:pack:{pack_id}@{pack_version}#{choice_id}:"
                    f"{member.member_id}@{member.version}"
                )
                if release is None:
                    errors.append(
                        ValidationError(
                            member_label,
                            "advisory_catalog_mismatch",
                            f"accepted history pin '{member.member_id}@{member.version}' is not an active release in pinned catalog",
                        )
                    )
                    continue
                if (
                    release.sha256 != member.sha256
                    or release.repository != member.reviewed_origin.repository
                    or release.commit != member.reviewed_origin.commit
                    or release.source_directory != member.reviewed_origin.subdir
                ):
                    errors.append(
                        ValidationError(
                            member_label,
                            "advisory_catalog_mismatch",
                            f"accepted history pin '{member.member_id}@{member.version}' disagrees with pinned catalog digest or origin",
                        )
                    )
            for nested_pin in choice_record.nested_pins:
                nested_label = (
                    f"{subject}:pack:{pack_id}@{pack_version}#{choice_id}:"
                    f"nested:{nested_pin.pack_id}@{nested_pin.version}"
                )
                if nested_pin.pack_id in disallowed_pack_ids:
                    errors.append(
                        ValidationError(
                            nested_label,
                            "ambiguous_pack_id",
                            f"accepted history nested pack id '{nested_pin.pack_id}' collides with a mod id",
                        )
                    )
                    continue
                _check_pack_origin_attestation(
                    nested_pin.pack_id,
                    nested_pin.reviewed_origin.repository,
                    nested_pin.reviewed_origin.subdir,
                    approved_origins,
                    history_origin_map,
                    nested_label,
                    errors,
                )

    if not errors:
        _cross_check_nested_pack_graph(history.packs, None, subject, errors)

    if errors:
        return None, None
    return (
        history,
        PreservedRecord(
            kind="accepted_history",
            record_format=ADVISORY_CHOICES_FORMAT,
            format_version=ADVISORY_CHOICES_FORMAT_VERSION,
            relative_path="catalog/accepted-history.json",
            sha256=_sha256_bytes(raw_bytes),
            raw_bytes=raw_bytes,
        ),
    )


def _select_target_releases(
    catalog: NormalizedCatalog,
    selected_releases: tuple[tuple[str, str], ...],
    artifact_bindings: Mapping[tuple[str, str], Path],
    errors: list[ValidationError],
) -> tuple[list[tuple[str, ReleaseRecord]], list[tuple[str, str, str]]]:
    all_releases: dict[tuple[str, str], ReleaseRecord] = {}
    active_releases: dict[tuple[str, str], ReleaseRecord] = {}
    withdrawn_releases: list[tuple[str, str, str]] = []

    for mod in catalog.sorted_mods():
        for release in mod.sorted_releases():
            key = (mod.mod_id, release.version)
            all_releases[key] = release
            if release.is_active:
                active_releases[key] = release
            elif release.is_withdrawn:
                withdrawn_releases.append((mod.mod_id, release.version, release.sha256))

    targets: list[tuple[str, ReleaseRecord]] = []
    if not selected_releases:
        for mod in catalog.sorted_mods():
            for release in mod.sorted_releases():
                if release.is_active:
                    targets.append((mod.mod_id, release))
    else:
        seen_selected: set[tuple[str, str]] = set()
        for mod_id, version in selected_releases:
            key = (mod_id, version)
            label = f"{mod_id}@{version}"
            if key in seen_selected:
                errors.append(
                    ValidationError(
                        label,
                        "duplicate_release_selector",
                        f"duplicate '--release' selector '{label}'",
                    )
                )
                continue
            seen_selected.add(key)

            release = all_releases.get(key)
            if release is None:
                errors.append(
                    ValidationError(
                        label,
                        "missing_catalog_release",
                        f"requested release '{label}' is not present in pinned catalog",
                    )
                )
                continue
            if release.is_withdrawn:
                errors.append(
                    ValidationError(
                        label,
                        "withdrawn_release",
                        f"requested release '{label}' is withdrawn and cannot be staged",
                    )
                )
                continue
            targets.append((mod_id, release))
        targets.sort(key=lambda item: (item[0], item[1].version_key))

    if not targets and not errors:
        errors.append(
            ValidationError(
                "catalog",
                "no_active_releases",
                "pinned catalog contains no active releases to stage",
            )
        )
        return [], withdrawn_releases

    selected_keys = {(mod_id, release.version) for mod_id, release in targets}
    for (bound_mod, bound_version) in sorted(artifact_bindings):
        bound_key = (bound_mod, bound_version)
        label = f"{bound_mod}@{bound_version}"
        if bound_key not in all_releases:
            errors.append(
                ValidationError(
                    label,
                    "unknown_artifact_binding",
                    f"explicit '--artifact' target '{label}' does not exist in pinned catalog",
                )
            )
        elif all_releases[bound_key].is_withdrawn:
            errors.append(
                ValidationError(
                    label,
                    "withdrawn_release",
                    f"explicit '--artifact' target '{label}' is withdrawn and cannot be staged",
                )
            )
        elif bound_key not in selected_keys:
            errors.append(
                ValidationError(
                    label,
                    "unused_artifact_binding",
                    f"explicit '--artifact' target '{label}' is outside selected '--release' set",
                )
            )

    selected_by_mod: dict[str, list[ReleaseRecord]] = {}
    for mod_id, release in targets:
        selected_by_mod.setdefault(mod_id, []).append(release)

    for mod_id, release in targets:
        target_label = f"{mod_id}@{release.version}"
        for requirement in release.requires:
            if isinstance(requirement, str):
                if requirement not in selected_by_mod:
                    errors.append(
                        ValidationError(
                            target_label,
                            "missing_dependency",
                            f"release '{target_label}' requires '{requirement}', which is absent from staged releases",
                        )
                    )
            elif isinstance(requirement, ReleaseRequirement):
                parsed_range = parse_release_version_range(requirement.version_range)
                if not isinstance(parsed_range, ReleaseVersionRange):
                    errors.append(
                        ValidationError(
                            target_label,
                            "invalid_range",
                            f"release '{target_label}' has invalid range for '{requirement.mod_id}'",
                        )
                    )
                    continue
                candidates = selected_by_mod.get(requirement.mod_id, [])
                if not any(parsed_range.contains(item.version_key) for item in candidates):
                    errors.append(
                        ValidationError(
                            target_label,
                            "missing_dependency",
                            (
                                f"release '{target_label}' requires '{requirement.mod_id} "
                                f"{requirement.version_range}', which is unsatisfied by staged releases"
                            ),
                        )
                    )

    return targets, withdrawn_releases


def _resolve_artifact_directory(
    mod_id: str,
    release: ReleaseRecord,
    config: OfflineStageConfig,
    errors: list[ValidationError],
) -> Path | None:
    target = f"{mod_id}@{release.version}"
    explicit = config.artifact_bindings.get((mod_id, release.version))
    if explicit is not None:
        if not _validate_existing_directory_path(
            explicit,
            target,
            "missing_retained_artifact",
            (
                f"missing retained artifact for '{target}' (expected sha256 "
                f"{release.sha256}, origin {_format_origin(release)})"
            ),
            errors,
        ):
            return None
        return explicit

    matches: list[Path] = []
    for retained_root in config.retained_roots:
        if not _validate_existing_directory_path(
            retained_root,
            str(retained_root),
            "missing_retained_root",
            f"retained root directory does not exist: {retained_root}",
            errors,
        ):
            return None

        mod_dir = retained_root / mod_id
        mod_kind, mod_detail = _inspect_path_entry(mod_dir)
        if mod_kind == "symlink_or_reparse":
            errors.append(
                ValidationError(
                    target,
                    "unsafe_path",
                    f"retained mod directory for '{target}' must not be a symlink or reparse point",
                )
            )
            return None
        if mod_kind == "absent":
            continue
        if mod_kind == "io_error":
            errors.append(
                ValidationError(
                    target, "io_error", f"cannot inspect retained mod directory: {mod_detail}"
                )
            )
            return None
        if mod_kind != "directory":
            errors.append(
                ValidationError(
                    target,
                    "unsafe_path",
                    f"retained mod entry for '{target}' must be a regular directory",
                )
            )
            return None

        digest_dir = mod_dir / release.sha256
        digest_kind, digest_detail = _inspect_path_entry(digest_dir)
        if digest_kind == "symlink_or_reparse":
            errors.append(
                ValidationError(
                    target,
                    "unsafe_path",
                    f"retained artifact directory for '{target}' must not be a symlink or reparse point",
                )
            )
            return None
        if digest_kind == "absent":
            continue
        if digest_kind == "io_error":
            errors.append(
                ValidationError(
                    target, "io_error", f"cannot inspect retained artifact directory: {digest_detail}"
                )
            )
            return None
        if digest_kind != "directory":
            errors.append(
                ValidationError(
                    target,
                    "unsafe_path",
                    f"retained artifact entry for '{target}' must be a regular directory",
                )
            )
            return None
        matches.append(digest_dir)

    if len(matches) == 0:
        errors.append(
            ValidationError(
                target,
                "missing_retained_artifact",
                (
                    f"missing exact retained artifact for '{target}' (expected sha256 "
                    f"{release.sha256}, origin {_format_origin(release)}); substitution refused"
                ),
            )
        )
        return None
    if len(matches) > 1:
        errors.append(
            ValidationError(
                target,
                "ambiguous_retained_artifact",
                f"multiple --retained-root directories contain '{mod_id}/{release.sha256}'",
            )
        )
        return None
    return matches[0]


def _scan_artifact_tree(
    artifact_root: Path,
    target: str,
    errors: list[ValidationError],
) -> tuple[list[ScannedFileEntry], int] | None:
    files: list[ScannedFileEntry] = []
    seen_lower_paths: set[str] = set()
    total_bytes = 0

    def walk_directory(current_dir: Path, relative_prefix: str, depth: int) -> bool:
        nonlocal total_bytes
        if depth > MAX_TREE_DEPTH:
            errors.append(
                ValidationError(
                    target,
                    "unsafe_path",
                    "retained artifact exceeds maximum directory depth",
                )
            )
            return False

        try:
            with os.scandir(current_dir) as iterator:
                entries = sorted(iterator, key=lambda item: item.name)
        except OSError as error:
            errors.append(
                ValidationError(target, "io_error", f"cannot list artifact directory: {error}")
            )
            return False

        for entry in entries:
            entry_path = Path(entry.path)
            if _is_symlink_or_reparse_point(entry_path):
                errors.append(
                    ValidationError(
                        target,
                        "unsafe_path",
                        f"symbolic link or reparse point refused inside artifact: {entry.name!r}",
                    )
                )
                return False

            entry_name = entry.name
            if entry_name == ".git":
                errors.append(
                    ValidationError(
                        target,
                        "unsafe_path",
                        "retained artifact must not contain '.git' directory or file",
                    )
                )
                return False
            if entry_name.lower().encode("utf-8", errors="replace") == AUTHOR_METADATA_FILENAME:
                errors.append(
                    ValidationError(
                        target,
                        "unsafe_path",
                        "hub-submission.json must sit next to, never inside, the payload root",
                    )
                )
                return False

            rel_posix = entry_name if not relative_prefix else f"{relative_prefix}/{entry_name}"
            try:
                rel_bytes = rel_posix.encode("ascii")
            except UnicodeEncodeError:
                errors.append(
                    ValidationError(
                        target,
                        "unsafe_path",
                        f"retained artifact contains non-ASCII relative path {rel_posix!r}",
                    )
                )
                return False

            path_error = _validate_payload_blob_path(rel_bytes)
            if path_error is not None:
                errors.append(
                    ValidationError(target, "unsafe_path", f"{path_error}: {rel_posix!r}")
                )
                return False

            lowered = rel_posix.lower()
            if lowered in seen_lower_paths:
                errors.append(
                    ValidationError(
                        target,
                        "unsafe_path",
                        f"retained artifact contains case-insensitive path collision: {rel_posix!r}",
                    )
                )
                return False
            seen_lower_paths.add(lowered)

            try:
                entry_stat = os.lstat(entry_path)
            except OSError as error:
                errors.append(
                    ValidationError(target, "io_error", f"cannot stat artifact entry: {error}")
                )
                return False

            if stat.S_ISDIR(entry_stat.st_mode):
                if not walk_directory(entry_path, rel_posix, depth + 1):
                    return False
                continue

            if not stat.S_ISREG(entry_stat.st_mode):
                errors.append(
                    ValidationError(
                        target,
                        "unsafe_path",
                        f"non-regular file refused inside artifact: {rel_posix!r}",
                    )
                )
                return False

            if len(files) >= MAX_TREE_FILES:
                errors.append(
                    ValidationError(
                        target,
                        "limit_exceeded",
                        f"retained artifact exceeds maximum of {MAX_TREE_FILES} files",
                    )
                )
                return False

            file_size = entry_stat.st_size
            if rel_bytes in DOCUMENTS and file_size > MAX_DOCUMENT_BYTES:
                errors.append(
                    ValidationError(
                        target,
                        "limit_exceeded",
                        "root mod document exceeds maximum SDK size limit",
                    )
                )
                return False
            if file_size > MAX_TREE_BYTES or total_bytes > MAX_TREE_BYTES - file_size:
                errors.append(
                    ValidationError(
                        target,
                        "limit_exceeded",
                        f"retained artifact exceeds maximum of {MAX_TREE_BYTES} bytes",
                    )
                )
                return False

            total_bytes += file_size
            files.append(
                ScannedFileEntry(
                    relative_posix=rel_posix,
                    source_path=entry_path,
                    size=file_size,
                )
            )
        return True

    if not walk_directory(artifact_root, "", 0):
        return None
    files.sort(key=lambda item: item.relative_posix.encode("ascii"))
    return files, total_bytes


def _hash_scanned_tree(
    files: Sequence[ScannedFileEntry],
    target: str,
    errors: list[ValidationError],
    *,
    artifact_root: Path | None = None,
) -> tuple[str, bytes] | None:
    root_docs = [entry for entry in files if entry.relative_posix.encode("ascii") in DOCUMENTS]
    if len(root_docs) != 1:
        errors.append(
            ValidationError(
                target,
                "invalid_artifact",
                "retained artifact must contain exactly one root mod.json or mod.jsonc",
            )
        )
        return None

    digest = hashlib.sha256(TREE_HEADER)
    document = bytearray()
    for entry in files:
        if artifact_root is not None and not _validate_relative_parent_dirs(
            artifact_root, entry.relative_posix, target, errors
        ):
            return None
        if _is_symlink_or_reparse_point(entry.source_path):
            errors.append(
                ValidationError(
                    target,
                    "unsafe_path",
                    f"file became symlink or reparse point during verification: {entry.relative_posix!r}",
                )
            )
            return None

        rel_bytes = entry.relative_posix.encode("ascii")
        digest.update(rel_bytes + b"\0" + str(entry.size).encode("ascii") + b"\n")
        is_root_doc = rel_bytes in DOCUMENTS
        read_total = 0
        handle = _open_regular_file_readonly(entry.source_path, target, errors)
        if handle is None:
            return None
        try:
            with handle:
                while chunk := handle.read(CHUNK_SIZE):
                    read_total += len(chunk)
                    if read_total > entry.size:
                        errors.append(
                            ValidationError(
                                target,
                                "io_error",
                                f"artifact file size changed during verification: {entry.relative_posix!r}",
                            )
                        )
                        return None
                    digest.update(chunk)
                    if is_root_doc:
                        document.extend(chunk)
        except OSError as error:
            errors.append(
                ValidationError(
                    target,
                    "io_error",
                    f"cannot read artifact file '{entry.relative_posix}': {error}",
                )
            )
            return None

        if read_total != entry.size:
            errors.append(
                ValidationError(
                    target,
                    "io_error",
                    f"artifact file size changed during verification: {entry.relative_posix!r}",
                )
            )
            return None
        digest.update(b"\n")

    return digest.hexdigest(), bytes(document)


def _verify_mod_document_against_release(
    document: bytes,
    mod_id: str,
    release: ReleaseRecord,
    catalog_format_version: int,
    target: str,
    errors: list[ValidationError],
) -> bool:
    parsed = _parse_v2_mod_document(document)
    if isinstance(parsed, str):
        errors.append(ValidationError(target, "invalid_artifact", parsed))
        return False

    format_version, metadata = parsed
    if metadata.get("id") != mod_id:
        errors.append(
            ValidationError(
                target,
                "manifest_id_mismatch",
                f"artifact mod.id {metadata.get('id')!r} does not match pinned id '{mod_id}'",
            )
        )
        return False
    if metadata.get("version") != release.version:
        errors.append(
            ValidationError(
                target,
                "manifest_version_mismatch",
                (
                    f"artifact mod.version {metadata.get('version')!r} does not match "
                    f"pinned version '{release.version}'"
                ),
            )
        )
        return False

    raw_requires = metadata.get("requires", [])
    if not isinstance(raw_requires, list) or not all(isinstance(item, str) for item in raw_requires):
        errors.append(
            ValidationError(target, "invalid_artifact", "mod.requires must be an array of strings")
        )
        return False
    if len(raw_requires) > MAX_REQUIRES:
        errors.append(
            ValidationError(
                target,
                "invalid_artifact",
                f"mod.requires exceeds maximum of {MAX_REQUIRES} items",
            )
        )
        return False

    source_requires = [item for item in raw_requires if isinstance(item, str)]
    if len(set(source_requires)) != len(source_requires):
        errors.append(
            ValidationError(target, "invalid_artifact", "mod.requires contains duplicate entries")
        )
        return False
    if mod_id in source_requires:
        errors.append(
            ValidationError(target, "invalid_artifact", "mod.requires cannot reference itself")
        )
        return False

    pinned_requires = list(release.required_mod_ids)
    if catalog_format_version == V1_FORMAT_VERSION:
        if source_requires != pinned_requires:
            errors.append(
                ValidationError(
                    target,
                    "manifest_requires_mismatch",
                    "artifact mod.requires does not match pinned v1 catalog requires order",
                )
            )
            return False
    else:
        if set(source_requires) != set(pinned_requires) or len(source_requires) != len(pinned_requires):
            errors.append(
                ValidationError(
                    target,
                    "manifest_requires_mismatch",
                    "artifact mod.requires does not match pinned catalog requires",
                )
            )
            return False

    feature_error = _v2_required_features_error(release.required_features, format_version)
    if feature_error is not None:
        errors.append(ValidationError(target, "required_features_mismatch", feature_error))
        return False
    return True


def _verify_single_release_artifact(
    mod_id: str,
    release: ReleaseRecord,
    catalog_format_version: int,
    config: OfflineStageConfig,
    errors: list[ValidationError],
) -> VerifiedArtifactPlan | None:
    target = f"{mod_id}@{release.version}"
    source_dir = _resolve_artifact_directory(mod_id, release, config, errors)
    if source_dir is None:
        return None

    scanned = _scan_artifact_tree(source_dir, target, errors)
    if scanned is None:
        return None
    files, total_bytes = scanned

    hashed = _hash_scanned_tree(files, target, errors, artifact_root=source_dir)
    if hashed is None:
        return None
    actual_sha256, document = hashed

    if actual_sha256 != release.sha256:
        errors.append(
            ValidationError(
                target,
                "digest_mismatch",
                (
                    f"retained artifact SHA-256 mismatch for '{target}' "
                    f"(origin {_format_origin(release)}): expected {release.sha256}, "
                    f"got {actual_sha256}"
                ),
            )
        )
        return None

    if not _verify_mod_document_against_release(
        document, mod_id, release, catalog_format_version, target, errors
    ):
        return None

    return VerifiedArtifactPlan(
        mod_id=mod_id,
        release=release,
        source_dir=source_dir,
        files=tuple(files),
        total_bytes=total_bytes,
    )


def _render_stage_manifest(
    *,
    catalog_record: PreservedRecord,
    approved_origins_record: PreservedRecord | None,
    advisory_records: Sequence[PreservedRecord],
    staged_releases: Sequence[StagedReleaseRecord],
    skipped_withdrawn: Sequence[tuple[str, str, str]],
    selection_mode: Literal["all_active_releases", "explicit_releases"],
) -> bytes:
    payload: dict[str, object] = {
        "format": STAGE_MANIFEST_FORMAT,
        "format_version": STAGE_MANIFEST_FORMAT_VERSION,
        "provisional": True,
        "grants_approval": False,
        "rewrote_origins": False,
        "authorizes_local_source": False,
        "selection_mode": selection_mode,
        "catalog": {
            "format": catalog_record.record_format,
            "format_version": catalog_record.format_version,
            "path": catalog_record.relative_path,
            "sha256": catalog_record.sha256,
            "preserved_unchanged": True,
        },
        "approved_origins": (
            {
                "path": approved_origins_record.relative_path,
                "sha256": approved_origins_record.sha256,
                "preserved_unchanged": True,
            }
            if approved_origins_record is not None
            else None
        ),
        "advisory_records": [
            {
                "kind": record.kind,
                "format": record.record_format,
                "format_version": record.format_version,
                "path": record.relative_path,
                "sha256": record.sha256,
                "preserved_unchanged": True,
            }
            for record in advisory_records
        ],
        "releases": [record.to_dict() for record in staged_releases],
        "skipped_withdrawn": [
            {"id": mod_id, "version": version, "sha256": sha256}
            for mod_id, version, sha256 in skipped_withdrawn
        ],
        "engine_handoff": ENGINE_OFFLINE_HANDOFF,
    }
    return (json.dumps(payload, indent=2, ensure_ascii=True) + "\n").encode("utf-8")


def _materialize_stage_atomically(
    output_dir: Path,
    preserved_records: Sequence[PreservedRecord],
    plans: Sequence[VerifiedArtifactPlan],
    manifest_bytes: bytes,
    errors: list[ValidationError],
) -> bool:
    if not _validate_output_dir_path(output_dir, errors):
        return False

    temp_dir = output_dir.parent / f".gen3-offline-stage-{secrets.token_hex(8)}.tmp"
    temp_created = False
    committed = False

    try:
        temp_dir.mkdir(parents=False, exist_ok=False)
        temp_created = True

        for record in preserved_records:
            destination = temp_dir / Path(*record.relative_path.split("/"))
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(record.raw_bytes)
            if _sha256_bytes(destination.read_bytes()) != record.sha256:
                errors.append(
                    ValidationError(
                        record.relative_path,
                        "stage_verification_failed",
                        "staged official record digest differed after write",
                    )
                )
                return False

        for plan in plans:
            target = f"{plan.mod_id}@{plan.release.version}"
            if not _validate_existing_directory_path(
                plan.source_dir,
                target,
                "missing_retained_artifact",
                f"retained artifact source directory disappeared before copy: {plan.source_dir}",
                errors,
            ):
                return False

            dest_root = temp_dir / "retained" / plan.mod_id / plan.release.sha256
            dest_root.mkdir(parents=True, exist_ok=True)
            for file_entry in plan.files:
                if not _validate_relative_parent_dirs(
                    plan.source_dir, file_entry.relative_posix, target, errors
                ):
                    return False
                reader = _open_regular_file_readonly(file_entry.source_path, target, errors)
                if reader is None:
                    return False
                dest_file = dest_root / Path(*file_entry.relative_posix.split("/"))
                dest_file.parent.mkdir(parents=True, exist_ok=True)
                written_total = 0
                with reader, dest_file.open("wb") as writer:
                    while chunk := reader.read(CHUNK_SIZE):
                        written_total += len(chunk)
                        if written_total > file_entry.size:
                            errors.append(
                                ValidationError(
                                    target,
                                    "stage_verification_failed",
                                    f"artifact file size grew during copy: {file_entry.relative_posix!r}",
                                )
                            )
                            return False
                        writer.write(chunk)
                if written_total != file_entry.size:
                    errors.append(
                        ValidationError(
                            target,
                            "stage_verification_failed",
                            f"artifact file size shrank during copy: {file_entry.relative_posix!r}",
                        )
                    )
                    return False

            recheck_errors: list[ValidationError] = []
            recheck_scan = _scan_artifact_tree(dest_root, target, recheck_errors)
            if recheck_errors or recheck_scan is None:
                errors.extend(recheck_errors)
                return False
            if len(recheck_scan[0]) != len(plan.files):
                errors.append(
                    ValidationError(
                        target,
                        "stage_verification_failed",
                        "staged retained artifact file count differed after copy",
                    )
                )
                return False
            recheck_hash = _hash_scanned_tree(
                recheck_scan[0], target, recheck_errors, artifact_root=dest_root
            )
            if recheck_errors or recheck_hash is None:
                errors.extend(recheck_errors)
                return False
            if recheck_hash[0] != plan.release.sha256:
                errors.append(
                    ValidationError(
                        target,
                        "stage_verification_failed",
                        "staged retained artifact digest changed during copy",
                    )
                )
                return False

        (temp_dir / "offline-stage-manifest.json").write_bytes(manifest_bytes)

        if not _validate_output_dir_path(output_dir, errors):
            return False
        if _is_symlink_or_reparse_point(temp_dir):
            errors.append(
                ValidationError(
                    str(output_dir),
                    "unsafe_output_path",
                    "staging temp directory changed to symlink or reparse point before commit",
                )
            )
            return False

        try:
            temp_dir.rename(output_dir)
        except FileExistsError:
            errors.append(
                ValidationError(
                    str(output_dir),
                    "output_exists",
                    "output directory appeared concurrently before commit; refusing to overwrite",
                )
            )
            return False
        committed = True
        return True
    except OSError as error:
        errors.append(
            ValidationError(str(output_dir), "io_error", f"failed to finalize offline stage: {error}")
        )
        return False
    finally:
        if (
            temp_created
            and not committed
            and not _is_symlink_or_reparse_point(temp_dir)
            and temp_dir.exists()
        ):
            shutil.rmtree(temp_dir, ignore_errors=True)


def stage_offline_catalog(config: OfflineStageConfig) -> OfflineStageResult:
    errors = _check_output_and_input_paths(config)
    if errors:
        return OfflineStageResult(None, None, (), (), (), tuple(errors))

    catalog, catalog_format_version, catalog_record = _load_and_validate_catalog(
        config.catalog_path, errors
    )
    if errors or catalog is None or catalog_format_version is None or catalog_record is None:
        return OfflineStageResult(None, None, (), (), (), tuple(errors))

    approved_origins: dict[str, object] | None = None
    approved_origins_record: PreservedRecord | None = None
    if config.approved_origins_path is not None:
        approved_origins, approved_origins_record = _load_and_validate_approved_origins(
            config.approved_origins_path, catalog, errors
        )
        if errors:
            return OfflineStageResult(None, None, (), (), (), tuple(errors))

    active_releases: dict[tuple[str, str], ReleaseRecord] = {}
    for mod in catalog.sorted_mods():
        for release in mod.sorted_releases():
            if release.is_active:
                active_releases[(mod.mod_id, release.version)] = release

    accepted_history: AcceptedPackChoicesHistory | None = None
    history_record: PreservedRecord | None = None
    if config.accepted_history_path is not None:
        accepted_history, history_record = _load_and_validate_accepted_history(
            config.accepted_history_path,
            catalog,
            active_releases,
            approved_origins,
            errors,
        )

    pack_record: PreservedRecord | None = None
    if config.pack_advisory_path is not None:
        pack_record = _load_and_validate_pack_advisory(
            config.pack_advisory_path,
            catalog,
            active_releases,
            approved_origins,
            accepted_history,
            errors,
        )

    advisory_records: list[PreservedRecord] = []
    if pack_record is not None:
        advisory_records.append(pack_record)
    if history_record is not None:
        advisory_records.append(history_record)
    if errors:
        return OfflineStageResult(None, None, (), (), (), tuple(errors))

    targets, withdrawn_releases = _select_target_releases(
        catalog, config.selected_releases, config.artifact_bindings, errors
    )
    if errors:
        return OfflineStageResult(None, None, (), (), (), tuple(errors))

    plans: list[VerifiedArtifactPlan] = []
    for mod_id, release in targets:
        plan = _verify_single_release_artifact(
            mod_id, release, catalog_format_version, config, errors
        )
        if plan is not None:
            plans.append(plan)
    if errors:
        return OfflineStageResult(None, None, (), (), (), tuple(errors))

    staged_releases: list[StagedReleaseRecord] = []
    for plan in plans:
        release = plan.release
        assert release.repository is not None
        assert release.commit is not None
        assert release.engine_min is not None
        requires_serialized = tuple(
            entry if isinstance(entry, str) else entry.to_v2_dict()
            for entry in release.requires
        )
        staged_releases.append(
            StagedReleaseRecord(
                mod_id=plan.mod_id,
                version=release.version,
                source_kind=release.source_kind,
                repository=release.repository,
                commit=release.commit,
                subdir=release.source_directory,
                requires=requires_serialized,
                required_features=release.required_features,
                engine_min=release.engine_min,
                sha256=release.sha256,
                retained_path=f"retained/{plan.mod_id}/{release.sha256}",
                file_count=len(plan.files),
                total_bytes=plan.total_bytes,
            )
        )

    preserved_records: list[PreservedRecord] = [catalog_record]
    if approved_origins_record is not None:
        preserved_records.append(approved_origins_record)
    preserved_records.extend(advisory_records)

    selection_mode: Literal["all_active_releases", "explicit_releases"] = (
        "explicit_releases" if config.selected_releases else "all_active_releases"
    )
    manifest_bytes = _render_stage_manifest(
        catalog_record=catalog_record,
        approved_origins_record=approved_origins_record,
        advisory_records=advisory_records,
        staged_releases=staged_releases,
        skipped_withdrawn=withdrawn_releases,
        selection_mode=selection_mode,
    )

    if not _materialize_stage_atomically(
        config.output_dir, preserved_records, plans, manifest_bytes, errors
    ):
        return OfflineStageResult(None, None, (), (), (), tuple(errors))

    return OfflineStageResult(
        output_dir=config.output_dir,
        manifest_path=config.output_dir / "offline-stage-manifest.json",
        staged_releases=tuple(staged_releases),
        skipped_withdrawn=tuple(withdrawn_releases),
        preserved_records=tuple(preserved_records),
        errors=(),
    )


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Verify already-retained local mod artifacts against a pinned gen3-mod-hub catalog "
            "and stage a reproducible offline bundle without rewriting official records or trust."
        )
    )
    parser.add_argument(
        "--catalog",
        type=Path,
        required=True,
        help="Path to the pinned official gen3-mod-hub v1 or v2 catalog JSON.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help=(
            "Destination directory for the reproducible offline stage "
            "(must not exist; its parent directory must already exist)."
        ),
    )
    parser.add_argument(
        "--retained-root",
        action="append",
        type=Path,
        default=[],
        metavar="DIR",
        help="Explicit content-addressed retained package root (<DIR>/<mod_id>/<sha256>/).",
    )
    parser.add_argument(
        "--artifact",
        action="append",
        nargs=2,
        default=[],
        metavar=("MOD@VERSION", "DIR"),
        help="Explicit local directory binding for one pinned MOD@VERSION release.",
    )
    parser.add_argument(
        "--release",
        action="append",
        default=[],
        metavar="MOD@VERSION",
        help="Optional explicit subset of pinned releases to stage (default: all active releases).",
    )
    parser.add_argument(
        "--approved-origins",
        type=Path,
        default=None,
        help="Optional explicit approved origins JSON file to enforce and preserve unchanged.",
    )
    parser.add_argument(
        "--pack-advisory",
        type=Path,
        default=None,
        help="Optional flat or nested pack advisory JSON file to verify against catalog and preserve unchanged.",
    )
    parser.add_argument(
        "--accepted-history",
        type=Path,
        default=None,
        help="Optional accepted pack choices history JSON file to verify against catalog and preserve unchanged.",
    )
    return parser.parse_args(argv)


def _parse_cli_config(args: argparse.Namespace) -> tuple[OfflineStageConfig | None, list[ValidationError]]:
    errors: list[ValidationError] = []

    selected: list[tuple[str, str]] = []
    for raw_release in args.release:
        parsed = parse_release_selector(raw_release)
        if parsed is None:
            errors.append(
                ValidationError(
                    "--release",
                    "invalid_release_selector",
                    f"release selector {raw_release!r} must use '<mod-id>@<MAJOR.MINOR.PATCH>' format",
                )
            )
            continue
        selected.append(parsed)

    artifact_bindings: dict[tuple[str, str], Path] = {}
    for raw_release, raw_dir in args.artifact:
        parsed = parse_release_selector(raw_release)
        if parsed is None:
            errors.append(
                ValidationError(
                    "--artifact",
                    "invalid_release_selector",
                    f"artifact selector {raw_release!r} must use '<mod-id>@<MAJOR.MINOR.PATCH>' format",
                )
            )
            continue
        if parsed in artifact_bindings:
            errors.append(
                ValidationError(
                    raw_release,
                    "duplicate_artifact_binding",
                    f"duplicate '--artifact' binding for '{raw_release}'",
                )
            )
            continue
        artifact_bindings[parsed] = Path(raw_dir)

    if errors:
        return None, errors

    return (
        OfflineStageConfig(
            catalog_path=args.catalog,
            output_dir=args.output,
            retained_roots=tuple(args.retained_root),
            artifact_bindings=artifact_bindings,
            selected_releases=tuple(selected),
            approved_origins_path=args.approved_origins,
            pack_advisory_path=args.pack_advisory,
            accepted_history_path=args.accepted_history,
        ),
        [],
    )


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    config, parse_errors = _parse_cli_config(args)
    if parse_errors or config is None:
        for error in parse_errors:
            print(error.format_line(), file=sys.stderr)
        print(
            f"Offline catalog staging aborted: {len(parse_errors)} argument error(s).",
            file=sys.stderr,
        )
        return 1

    result = stage_offline_catalog(config)
    if not result.is_valid:
        for error in result.errors:
            print(error.format_line(), file=sys.stderr)
        print(
            f"Offline catalog staging aborted: {len(result.errors)} verification error(s).",
            file=sys.stderr,
        )
        return 1

    print(
        f"Staged {len(result.staged_releases)} verified release(s) and "
        f"{len(result.preserved_records)} official record(s) into {result.output_dir}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
