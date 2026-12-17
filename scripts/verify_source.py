from __future__ import annotations

import argparse
from collections.abc import Collection, Iterable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import tempfile
from typing import IO

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.build_index import render_index_json
from scripts.validate_hub import (
    COMMIT_SHA_PATTERN,
    CONTENT_FORMAT_FEATURE_PREFIX,
    MAX_REQUIRES,
    SHA256_PATTERN,
    SUBDIR_SEGMENT_PATTERN,
    SUPPORTED_REQUIRED_FEATURES,
    SUPPORTED_SOURCE_KIND,
    HubManifest,
    NormalizedCatalog,
    ReleaseRecord,
    ValidationError,
    validate_catalog_origins,
    validate_repository,
)


TREE_HEADER = b"gen3-mod-hub-tree-v1\n"
DOCUMENTS = {b"mod.json", b"mod.jsonc"}
AUTHOR_METADATA_FILENAME = b"hub-submission.json"
SUPPORTED_FORMAT_VERSIONS = (1, 2, 3)
MAX_DOCUMENT_BYTES = 4 * 1024 * 1024
MAX_DOCUMENT_DEPTH = 32
MAX_TREE_BYTES = 64 * 1024 * 1024
MAX_TREE_FILES = 4096
MAX_TREE_DEPTH = 16
MAX_TREE_PATH_BYTES = 256
MAX_LISTING_BYTES = 4 * 1024 * 1024
CHUNK_SIZE = 64 * 1024
INVALID_LISTING = "invalid pinned tree listing"
INVALID_SUBDIR = "subdir must name a directory in the pinned commit"
INVALID_BLOB = "cannot read pinned blob"


class SourceReadError(ValueError):
    """A release diagnostic safe to show without exposing local Git data."""


@dataclass(frozen=True, slots=True)
class V2SourceVerificationResult:
    catalog: NormalizedCatalog
    verified_releases: tuple[tuple[str, str], ...]
    skipped_withdrawn: tuple[tuple[str, str], ...]
    errors: tuple[ValidationError, ...]

    @property
    def is_valid(self) -> bool:
        return len(self.errors) == 0


def _environment(objects: Path | None) -> dict[str, str]:
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    environment.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_ALLOW_PROTOCOL="",
        GIT_NO_LAZY_FETCH="1",
    )
    if objects is not None:
        environment["GIT_OBJECT_DIRECTORY"] = str(objects.resolve())
    return environment


@contextmanager
def _reader(directory: Path, arguments: list[str], objects: Path | None) -> Iterator[subprocess.Popen[bytes]]:
    command = ["git", f"--git-dir={directory}", "--no-replace-objects", *arguments]
    with subprocess.Popen(
        command,
        env=_environment(objects),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as process:
        yield process
    if process.returncode:
        raise subprocess.CalledProcessError(process.returncode, command)


def _git(directory: Path, *arguments: str, objects: Path | None = None) -> bytes:
    with _reader(directory, list(arguments), objects) as process:
        assert process.stdout is not None
        listing = bytearray()
        while chunk := process.stdout.read(CHUNK_SIZE):
            if arguments[0] == "ls-tree" and len(listing) + len(chunk) > MAX_LISTING_BYTES:
                raise SourceReadError("Git listing exceeds the verification limit")
            listing.extend(chunk)
        return bytes(listing)


def _listing_entry(entry: bytes) -> tuple[bytes, bytes, str, bytes]:
    match = re.fullmatch(rb"([0-7]{6}) (blob|tree|commit) ([a-f0-9]{40})\t([^\x00]+)", entry)
    if not match:
        raise SourceReadError(INVALID_LISTING)
    mode, kind, object_id, path = match.groups()
    return mode, kind, object_id.decode("ascii"), path


def _pinned_blobs_for_pin(
    commit: str,
    source_directory: str | None,
    objects: Path,
    directory: Path,
) -> dict[bytes, str] | str:
    if not objects.is_dir():
        return "repository object directory unavailable"
    if not commit or commit.startswith("-"):
        return "commit must name a Git commit"
    if _git(directory, "cat-file", "-t", commit, objects=objects).strip() != b"commit":
        return "commit must name a Git commit"

    subtree = commit
    if source_directory is not None:
        try:
            expected_path = source_directory.encode("ascii")
        except UnicodeEncodeError:
            return INVALID_SUBDIR
        entry = _git(
            directory,
            "ls-tree",
            "-z",
            commit,
            "--",
            source_directory,
            objects=objects,
        )
        if not entry.endswith(b"\0"):
            return INVALID_SUBDIR
        mode, kind, subtree, path = _listing_entry(entry[:-1])
        if mode != b"040000" or kind != b"tree" or path != expected_path:
            return INVALID_SUBDIR

    listing = _git(directory, "ls-tree", "-rz", subtree, objects=objects)
    if listing and not listing.endswith(b"\0"):
        return INVALID_LISTING
    if listing.count(b"\0") > MAX_TREE_FILES:
        return "too many files in pinned tree"
    blobs: dict[bytes, str] = {}
    for entry in listing.split(b"\0")[:-1]:
        mode, kind, object_id, path = _listing_entry(entry)
        if mode not in (b"100644", b"100755") or kind != b"blob":
            return "expected regular blobs only"
        if path in blobs:
            return "duplicate blob path in pinned tree"
        blobs[path] = object_id
    return blobs


def _pinned_blobs(
    manifest: HubManifest,
    objects: Path,
    directory: Path,
) -> dict[bytes, str] | str:
    return _pinned_blobs_for_pin(manifest.commit, manifest.source_directory, objects, directory)


def _request_blob(process: subprocess.Popen[bytes], object_id: str) -> int:
    assert process.stdin is not None and process.stdout is not None
    requested = object_id.encode("ascii")
    process.stdin.write(requested + b"\n")
    process.stdin.flush()
    header = process.stdout.readline().split()
    if len(header) != 3 or header[:2] != [requested, b"blob"] or not header[2].isdigit():
        raise SourceReadError(INVALID_BLOB)
    try:
        return int(header[2])
    except ValueError as error:
        raise SourceReadError(INVALID_BLOB) from error


def _chunks(stream: IO[bytes], remaining: int) -> Iterator[bytes]:
    while remaining:
        chunk = stream.read(min(remaining, CHUNK_SIZE))
        if not chunk:
            raise SourceReadError("truncated pinned blob")
        remaining -= len(chunk)
        yield chunk
    if stream.read(1) != b"\n":
        raise SourceReadError("missing pinned blob terminator")


def _hash_tree(process: subprocess.Popen[bytes], blobs: dict[bytes, str]) -> tuple[str, bytes]:
    assert process.stdout is not None
    digest = hashlib.sha256(TREE_HEADER)
    document = bytearray()
    total = 0
    for path in sorted(blobs):
        size = _request_blob(process, blobs[path])
        total += size
        if path in DOCUMENTS and size > MAX_DOCUMENT_BYTES:
            raise SourceReadError("root document exceeds the SDK size limit")
        if total > MAX_TREE_BYTES:
            raise SourceReadError("pinned tree exceeds the SDK size limit")
        digest.update(path + b"\0" + str(size).encode("ascii") + b"\n")
        for chunk in _chunks(process.stdout, size):
            digest.update(chunk)
            if path in DOCUMENTS:
                document.extend(chunk)
        digest.update(b"\n")
    return digest.hexdigest(), bytes(document)


def _verify(manifest: HubManifest, objects: Path, directory: Path) -> str | None:
    blobs = _pinned_blobs(manifest, objects, directory)
    if isinstance(blobs, str):
        return blobs
    tree_error = _validate_v1_payload_tree(blobs)
    if tree_error is not None:
        return tree_error
    if len(blobs.keys() & DOCUMENTS) != 1:
        return "expected exactly one root mod.json or mod.jsonc"

    with _reader(directory, ["cat-file", "--batch"], objects) as process:
        digest, document = _hash_tree(process, blobs)
    if digest != manifest.sha256:
        return "sha256 does not match the pinned tree"
    return _metadata_error(document, manifest)


_JSONC_TOKEN = re.compile(r'//[^\r\n]*|/\*.*?\*/|[^"/,{}\[\]: \t\r\n]+|[^ \t\r\n]', re.DOTALL)


def _strip_jsonc(text: str) -> str:
    decoder = json.JSONDecoder()
    tokens: list[str] = []
    cursor = 0
    depth = 0
    while match := _JSONC_TOKEN.search(text, cursor):
        cursor = match.end()
        token = match.group()
        if token.startswith(("//", "/*")):
            continue
        if token == '"':
            _, cursor = decoder.raw_decode(text, match.start())
            token = text[match.start():cursor]
        elif token in ("[", "{"):
            depth += 1
            if depth > MAX_DOCUMENT_DEPTH:
                raise ValueError("document nesting exceeds the SDK limit")
        elif token in ("]", "}"):
            depth -= 1
            if len(tokens) >= 2 and tokens[-1] == "," and tokens[-2] not in ("{", "["):
                tokens.pop()
        tokens.append(token)
    return " ".join(tokens)


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate JSON key")
    return fields


def _reject_nonstandard_number(value: str) -> None:
    raise ValueError(f"invalid JSON number {value}")


def _parse_mod_document(document: bytes) -> tuple[int, dict[str, object]] | str:
    try:
        content: object = json.loads(
            _strip_jsonc(document.decode("utf-8")),
            object_pairs_hook=_unique_fields,
            parse_constant=_reject_nonstandard_number,
        )
    except (ValueError, RecursionError):
        return "invalid or ambiguous mod.json or mod.jsonc"

    if not isinstance(content, dict) or content.get("format") != "gen3-content-mod":
        return "invalid mod.json or mod.jsonc format"
    version = content.get("format_version")
    if type(version) is not int or version not in SUPPORTED_FORMAT_VERSIONS:
        return "unsupported mod.json or mod.jsonc format_version"

    metadata = content.get("mod")
    if not isinstance(metadata, dict):
        return "missing mod object in mod.json or mod.jsonc"
    return version, metadata


def _metadata_error(document: bytes, manifest: HubManifest) -> str | None:
    parsed = _parse_mod_document(document)
    if isinstance(parsed, str):
        return parsed
    _, metadata = parsed
    if metadata.get("id") != manifest.mod_id:
        return "id does not match mod.id"
    if metadata.get("version") != manifest.version:
        return "version does not match mod.version"
    if metadata.get("requires", []) != list(manifest.requires):
        return "requires does not match mod.requires"
    return None


def _v2_required_features_error(
    required_features: tuple[str, ...],
    format_version: int,
) -> str | None:
    if not required_features:
        return None
    if len(set(required_features)) != len(required_features):
        return "required_features contains duplicate entries"

    expected_format_feature = f"{CONTENT_FORMAT_FEATURE_PREFIX}{format_version}"
    for feature in required_features:
        if feature not in SUPPORTED_REQUIRED_FEATURES:
            return f"unsupported required_features entry '{feature}'"
        if (
            feature.startswith(CONTENT_FORMAT_FEATURE_PREFIX)
            and feature != expected_format_feature
        ):
            return (
                f"required_features entry '{feature}' conflicts with "
                f"format_version {format_version}"
            )
    if expected_format_feature not in required_features:
        return (
            f"required_features must include '{expected_format_feature}' "
            f"for format_version {format_version}"
        )
    return None


def _contains_json_nul(value: object) -> bool:
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, dict):
        return any(
            _contains_json_nul(key) or _contains_json_nul(item)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return any(_contains_json_nul(item) for item in value)
    return False


def _parse_v2_mod_document(document: bytes) -> tuple[int, dict[str, object]] | str:
    if b"\x00" in document:
        return "invalid or ambiguous mod.json or mod.jsonc"
    try:
        content: object = json.loads(
            _strip_jsonc(document.decode("utf-8")),
            object_pairs_hook=_unique_fields,
            parse_constant=_reject_nonstandard_number,
        )
    except (ValueError, RecursionError):
        return "invalid or ambiguous mod.json or mod.jsonc"
    if _contains_json_nul(content):
        return "invalid or ambiguous mod.json or mod.jsonc"

    if not isinstance(content, dict) or content.get("format") != "gen3-content-mod":
        return "invalid mod.json or mod.jsonc format"
    version = content.get("format_version")
    if type(version) is not int or version not in SUPPORTED_FORMAT_VERSIONS:
        return "unsupported mod.json or mod.jsonc format_version"

    metadata = content.get("mod")
    if not isinstance(metadata, dict):
        return "missing mod object in mod.json or mod.jsonc"
    return version, metadata


def _validate_payload_blob_path(blob_path: bytes) -> str | None:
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
            segment in ("", ".", "..")
            or SUBDIR_SEGMENT_PATTERN.fullmatch(segment) is None
        ):
            return "pinned tree contains an unsafe relative path"
    return None


def _validate_v1_payload_tree(blobs: dict[bytes, str]) -> str | None:
    for blob_path in sorted(blobs):
        path_error = _validate_payload_blob_path(blob_path)
        if path_error is not None:
            return path_error
    return None


def _validate_v2_payload_tree(blobs: dict[bytes, str]) -> str | None:
    for blob_path in sorted(blobs):
        basename = blob_path.rsplit(b"/", 1)[-1].lower()
        if basename == AUTHOR_METADATA_FILENAME:
            return "hub-submission.json must sit next to, never inside, the payload root"
        path_error = _validate_payload_blob_path(blob_path)
        if path_error is not None:
            return path_error
        if b".git" in blob_path.split(b"/"):
            return "pinned tree contains an unsafe relative path"
    return None


def _v2_metadata_error(document: bytes, mod_id: str, release: ReleaseRecord) -> str | None:
    parsed = _parse_v2_mod_document(document)
    if isinstance(parsed, str):
        return parsed
    format_version, metadata = parsed
    if metadata.get("id") != mod_id:
        return "id does not match mod.id"
    if metadata.get("version") != release.version:
        return "version does not match mod.version"

    raw_requires = metadata.get("requires", [])
    if not isinstance(raw_requires, list) or not all(
        isinstance(entry, str) for entry in raw_requires
    ):
        return "mod.requires must be an array of strings"
    if len(raw_requires) > MAX_REQUIRES:
        return f"mod.requires exceeds maximum of {MAX_REQUIRES} items"
    source_requires = [entry for entry in raw_requires if isinstance(entry, str)]
    source_requires_set = set(source_requires)
    if len(source_requires_set) != len(source_requires):
        return "mod.requires contains duplicate entries"
    if mod_id in source_requires_set:
        return "mod.requires cannot reference itself"

    release_requires = release.required_mod_ids
    release_requires_set = set(release_requires)
    if (
        len(release_requires_set) != len(release_requires)
        or source_requires_set != release_requires_set
        or len(source_requires) != len(release_requires)
    ):
        return "requires does not match mod.requires"

    return _v2_required_features_error(release.required_features, format_version)


def _verify_active_v2_release(
    mod_id: str,
    release: ReleaseRecord,
    objects: Path,
    directory: Path,
) -> str | None:
    from scripts.release_origins import validate_canonical_repository, validate_canonical_subdir

    if not release.is_active:
        return "expected active release"
    if release.source_kind != SUPPORTED_SOURCE_KIND:
        return "unsupported source_kind for Git verification"
    if release.repository is None or release.commit is None:
        return "active release is missing repository or commit pin"
    if validate_canonical_repository(release.repository) is None:
        return "repository must be a canonical HTTPS Git repository URL"
    if COMMIT_SHA_PATTERN.fullmatch(release.commit) is None:
        return "commit must be a full 40-character lowercase hexadecimal Git SHA"
    if SHA256_PATTERN.fullmatch(release.sha256) is None:
        return "sha256 must be a 64-character lowercase hexadecimal digest"
    if release.subdir is not None:
        subdir_valid, _ = validate_canonical_subdir(release.subdir)
        if not subdir_valid:
            return "subdir must be a valid relative POSIX path or '.'"

    blobs = _pinned_blobs_for_pin(release.commit, release.source_directory, objects, directory)
    if isinstance(blobs, str):
        return blobs
    tree_error = _validate_v2_payload_tree(blobs)
    if tree_error is not None:
        return tree_error
    if len(blobs.keys() & DOCUMENTS) != 1:
        return "expected exactly one root mod.json or mod.jsonc"

    with _reader(directory, ["cat-file", "--batch"], objects) as process:
        digest, document = _hash_tree(process, blobs)
    if digest != release.sha256:
        return "sha256 does not match the pinned tree"
    return _v2_metadata_error(document, mod_id, release)


def _ensure_isolated_git(
    isolated_git: Path,
    initialized: bool,
    failed: bool,
) -> tuple[bool, bool]:
    if initialized or failed:
        return initialized, failed
    try:
        # Use only the supplied objects, never the source's config, promisor remotes or refs.
        _git(isolated_git, "init", "--quiet", "--bare", "--template=", "--object-format=sha1")
        return True, False
    except (OSError, subprocess.CalledProcessError):
        return False, True


def _verify_v2_release_entry(
    mod_id: str,
    release: ReleaseRecord,
    source_directory: Path,
    isolated_git: Path,
) -> str | None:
    try:
        return _verify_active_v2_release(
            mod_id,
            release,
            source_directory / "objects",
            isolated_git,
        )
    except SourceReadError as error:
        return str(error)
    except (OSError, subprocess.CalledProcessError):
        return "cannot read pinned commit, subdir or blob"


def _verify_v2_catalog_in_reader(
    catalog: NormalizedCatalog,
    sources: Mapping[str, Path],
    isolated_git: Path,
) -> V2SourceVerificationResult:
    verified_releases: list[tuple[str, str]] = []
    skipped_withdrawn: list[tuple[str, str]] = []
    errors: list[ValidationError] = []
    seen_mod_ids: set[str] = set()
    seen_releases: set[tuple[str, str]] = set()
    git_initialized = False
    git_init_failed = False

    for mod in catalog.sorted_mods():
        if mod.mod_id in seen_mod_ids:
            errors.append(
                ValidationError(
                    mod.mod_id,
                    "duplicate_id",
                    f"catalog contains duplicate mod id '{mod.mod_id}'",
                )
            )
            continue
        seen_mod_ids.add(mod.mod_id)

        for release in mod.sorted_releases():
            release_key = (mod.mod_id, release.version)
            target = f"{mod.mod_id}@{release.version}"
            if release_key in seen_releases:
                errors.append(
                    ValidationError(
                        target,
                        "duplicate_version",
                        f"catalog contains duplicate release '{target}'",
                    )
                )
                continue
            seen_releases.add(release_key)

            if release.is_withdrawn:
                skipped_withdrawn.append(release_key)
                continue

            if not release.is_active:
                errors.append(
                    ValidationError(
                        target,
                        "invalid_status",
                        f"unexpected release status {release.status!r}",
                    )
                )
                continue
            if release.source_kind != SUPPORTED_SOURCE_KIND:
                errors.append(
                    ValidationError(
                        target,
                        "unsupported_source_kind",
                        f"unsupported source_kind '{release.source_kind}' for Git verification",
                    )
                )
                continue

            source = None if release.repository is None else sources.get(release.repository)
            if source is None:
                errors.append(ValidationError(target, "repository", "no reviewed source"))
                continue

            git_initialized, git_init_failed = _ensure_isolated_git(
                isolated_git,
                git_initialized,
                git_init_failed,
            )
            if git_init_failed:
                errors.append(
                    ValidationError(
                        target,
                        "source_reader_unavailable",
                        "cannot open the isolated Git object reader",
                    )
                )
                continue

            message = _verify_v2_release_entry(mod.mod_id, release, source, isolated_git)
            if message:
                errors.append(ValidationError(target, "invalid_source", message))
            else:
                verified_releases.append(release_key)

    return V2SourceVerificationResult(
        catalog=catalog,
        verified_releases=tuple(verified_releases),
        skipped_withdrawn=tuple(skipped_withdrawn),
        errors=tuple(errors),
    )


def verify_v2_catalog_sources(
    catalog: NormalizedCatalog,
    sources: Mapping[str, Path],
    *,
    approved_origins: Mapping[str, object] | None = None,
) -> V2SourceVerificationResult:
    if approved_origins is not None:
        origin_errors = validate_catalog_origins(catalog, approved_origins)
        if origin_errors:
            return V2SourceVerificationResult(
                catalog=catalog,
                verified_releases=(),
                skipped_withdrawn=(),
                errors=tuple(origin_errors),
            )

    try:
        with tempfile.TemporaryDirectory() as temporary:
            return _verify_v2_catalog_in_reader(catalog, sources, Path(temporary))
    except OSError:
        return V2SourceVerificationResult(
            catalog=catalog,
            verified_releases=(),
            skipped_withdrawn=(),
            errors=(
                ValidationError(
                    "git",
                    "source_reader_unavailable",
                    "cannot open the isolated Git object reader",
                ),
            ),
        )


def verify_v2_repository(
    repo_root: Path,
    sources: Mapping[str, Path],
    *,
    mods_dir: Path | None = None,
    baseline_path: Path | None = None,
    allowed_withdrawals: Collection[str] = (),
    approved_origins: Mapping[str, object] | None = None,
    approved_origins_path: Path | None = None,
) -> V2SourceVerificationResult:
    if baseline_path is None:
        return V2SourceVerificationResult(
            catalog=NormalizedCatalog(),
            verified_releases=(),
            skipped_withdrawn=(),
            errors=(
                ValidationError(
                    "--baseline",
                    "missing_baseline",
                    "v2 active source verification requires a prior immutable external --baseline catalog",
                ),
            ),
        )

    validation = validate_repository(
        repo_root,
        mods_dir,
        baseline_path=baseline_path,
        allowed_withdrawals=allowed_withdrawals,
        approved_origins=approved_origins,
        approved_origins_path=approved_origins_path,
        require_v2=True,
    )
    if not validation.is_valid:
        return V2SourceVerificationResult(
            catalog=validation.history,
            verified_releases=(),
            skipped_withdrawn=(),
            errors=validation.errors,
        )
    return verify_v2_catalog_sources(validation.history, sources)


def _source_errors(
    manifests: tuple[HubManifest, ...],
    sources: dict[str, Path],
    directory: Path,
) -> list[ValidationError]:
    # Use only the supplied objects, never the source's config, promisor remotes or refs.
    _git(directory, "init", "--quiet", "--bare", "--template=", "--object-format=sha1")
    errors: list[ValidationError] = []
    for manifest in manifests:
        source = sources.get(manifest.repository)
        if source is None:
            errors.append(ValidationError(manifest.mod_id, "repository", "no reviewed source"))
            continue

        try:
            message = _verify(manifest, source / "objects", directory)
        except SourceReadError as error:
            message = str(error)
        except (OSError, subprocess.CalledProcessError):
            message = "cannot read pinned commit, subdir or blob"
        if message:
            errors.append(ValidationError(manifest.mod_id, "invalid_source", message))
    return errors


@contextmanager
def _publication_lock(directory: Path) -> Iterator[None]:
    if os.name != "posix":
        yield
        return

    import fcntl

    # The output inode changes on replacement. Its directory stays stable for all writers.
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        # Replacement is the commit point. A late close error cannot change its
        # result, and retrying close could release an unrelated descriptor.
        with suppress(OSError):
            os.close(descriptor)


def _release_permissions(output: Path) -> os.stat_result | None:
    if os.name != "posix":
        return None
    try:
        previous = output.lstat()
    except FileNotFoundError:
        return None
    return previous if stat.S_ISREG(previous.st_mode) else None


def _restore_permissions(temporary: IO[bytes], previous: os.stat_result | None) -> None:
    if previous is None:
        return
    temporary.flush()
    descriptor = temporary.fileno()
    created = os.fstat(descriptor)
    if (created.st_uid, created.st_gid) != (previous.st_uid, previous.st_gid):
        os.fchown(descriptor, previous.st_uid, previous.st_gid)
    os.fchmod(descriptor, previous.st_mode & 0o777)


def _replace_index(output: Path, content: bytes) -> None:
    previous = _release_permissions(output)
    candidate = output.parent / f".index-{secrets.token_hex(16)}.tmp"
    # New indexes use the v1 umask. Replacements start private until ownership is restored.
    mode = 0o666 if previous is None else 0o600
    descriptor = os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(descriptor, "wb") as temporary:
            temporary.write(content)
            _restore_permissions(temporary, previous)
        candidate.replace(output)
    except OSError:
        candidate.unlink(missing_ok=True)
        raise


def _write_release(output: Path, manifests: tuple[HubManifest, ...]) -> None:
    content = render_index_json(manifests).encode("utf-8")
    output.parent.mkdir(parents=True, exist_ok=True)
    with _publication_lock(output.parent):
        _replace_index(output, content)


def _report_errors(errors: Iterable[ValidationError]) -> int:
    for error in errors:
        print(error.format_line(), file=sys.stderr)
    return 1


def _run_v2_cli(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    sources: dict[str, Path],
) -> int:
    from scripts.release_origins import validate_canonical_repository

    if args.output is not None:
        parser.error("--output is not allowed with --v2; v2 source verification performs no writes")
    if args.baseline is None:
        parser.error("--baseline is required with --v2")

    source_url_errors = [
        ValidationError(
            "--source",
            "invalid_repository",
            f"source repository URL {url!r} must be a canonical HTTPS Git repository URL",
        )
        for url in sorted(sources)
        if validate_canonical_repository(url) is None
    ]
    if source_url_errors:
        return _report_errors(source_url_errors)

    result = verify_v2_repository(
        args.repo_root,
        sources,
        mods_dir=args.mods_dir,
        baseline_path=args.baseline,
        allowed_withdrawals=tuple(args.allow_withdrawal),
        approved_origins_path=args.approved_origins,
    )
    if not result.is_valid:
        return _report_errors(result.errors)

    print(
        f"Verified {len(result.verified_releases)} active v2 release(s), "
        f"skipped {len(result.skipped_withdrawn)} withdrawn tombstone(s), 0 errors."
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify pinned sources before writing a release index.")
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--source", action="append", nargs=2, metavar=("URL", "GIT_DIR"), default=[])
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--v2", action="store_true")
    parser.add_argument("--mods-dir", type=Path, default=None)
    parser.add_argument("--baseline", type=Path, default=None)
    parser.add_argument("--approved-origins", type=Path, default=None)
    parser.add_argument("--allow-withdrawal", action="append", default=[], metavar="MOD@VERSION")
    args = parser.parse_args(argv)
    sources = {url: Path(path) for url, path in args.source}
    if len(sources) != len(args.source):
        parser.error("supply --source only once per repository URL")

    if args.v2:
        return _run_v2_cli(parser, args, sources)

    if (
        args.mods_dir is not None
        or args.baseline is not None
        or args.approved_origins is not None
        or bool(args.allow_withdrawal)
    ):
        parser.error(
            "--mods-dir, --baseline, --approved-origins, and --allow-withdrawal require --v2"
        )

    missing_arguments: list[str] = []
    if not args.source:
        missing_arguments.append("--source")
    if args.output is None:
        missing_arguments.append("--output")
    if missing_arguments:
        parser.error(f"the following arguments are required: {', '.join(missing_arguments)}")

    result = validate_repository(args.repo_root)
    if not result.is_valid:
        return _report_errors(result.errors)

    try:
        with tempfile.TemporaryDirectory() as temporary:
            errors = _source_errors(result.manifests, sources, Path(temporary))
    except (OSError, subprocess.CalledProcessError):
        print("Cannot open the isolated Git object reader.", file=sys.stderr)
        return 1
    if errors:
        return _report_errors(errors)

    try:
        _write_release(args.output, result.manifests)
    except OSError:
        print("Cannot write release output.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
