from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import tracemalloc
from typing import TypeVar
import unittest
from unittest.mock import Mock, patch

from scripts.build_index import build_index
from scripts.validate_hub import (
    HubManifest,
    ModHistory,
    NormalizedCatalog,
    ReleaseRecord,
    ReleaseRequirement,
    WithdrawalInfo,
    validate_repository,
)
from scripts import verify_source
from scripts.verify_source import (
    _chunks,
    _metadata_error,
    _strip_jsonc,
    main,
    verify_v2_catalog_sources,
    verify_v2_repository,
)
from test_hub import (
    make_active_release,
    make_manifest,
    make_v2_manifest,
    make_withdrawn_release,
    write_json,
    write_manifest,
)

REPOSITORY = "https://example.invalid/reviewed.git"
# Independent vectors from `gen3-mod-tool hub hash <directory> --json`.
ALPHA_HASH = "0b4737d1e1730adc6b83cf04f60aff29ee7e2b0eaf5d3bddf2d8369a09f1d172"
BETA_HASH = "9d6c51a341188998f360fe72cccaba3735e581f34b5f9fcd889df6d99b9dc122"
GAMMA_HASH = "8f22e1117ef588aab37e8d2cf21ed26396ee623c5054ff8c83ee562b4fcf61b0"
DELTA_HASH = "e5e696db3cb33065285b01b7de3a0ab7c137bb9cb5f90b164f0cdf7bb3fb4719"


Result = TypeVar("Result")


def measure_peak(operation: Callable[[], Result]) -> tuple[Result, int]:
    already_tracing = tracemalloc.is_tracing()
    if not already_tracing:
        tracemalloc.start()
    try:
        baseline = tracemalloc.get_traced_memory()[0]
        tracemalloc.reset_peak()
        result = operation()
        return result, tracemalloc.get_traced_memory()[1] - baseline
    finally:
        if not already_tracing:
            tracemalloc.stop()


def document(mod_id: str, *requires: str) -> bytes:
    metadata: dict[str, object] = {
        "id": mod_id,
        "version": "1.0.0",
        "name": "Synthetic",
        "game": "example:game/demo",
    }
    if requires:
        metadata["requires"] = requires
    content = {"format": "gen3-content-mod", "format_version": 3, "mod": metadata}
    return (json.dumps(content) + "\n").encode("utf-8")


def versioned_document(
    mod_id: str,
    version: str = "1.0.0",
    *requires: str,
    format_version: int = 3,
) -> bytes:
    metadata: dict[str, object] = {
        "id": mod_id,
        "version": version,
        "name": f"Mod {mod_id}",
        "game": "example:game/demo",
    }
    if requires:
        metadata["requires"] = list(requires)
    content = {
        "format": "gen3-content-mod",
        "format_version": format_version,
        "mod": metadata,
    }
    return (json.dumps(content) + "\n").encode("utf-8")


def canonical_tree_sha256(files: Mapping[bytes, bytes]) -> str:
    digest = hashlib.sha256(verify_source.TREE_HEADER)
    for blob_path in sorted(files):
        content = files[blob_path]
        digest.update(blob_path + b"\0" + str(len(content)).encode("ascii") + b"\n")
        digest.update(content)
        digest.update(b"\n")
    return digest.hexdigest()


class MetadataTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manifest = HubManifest(
            schema_version=1, mod_id="alpha", version="1.0.0", name="Alpha",
            description="Synthetic fixture", authors=("example",), repository=REPOSITORY,
            commit="a" * 40, subdir=None, requires=(), engine_min="0.1.0", tags=(), sha256=ALPHA_HASH,
        )

    def test_only_supported_integer_versions_are_accepted(self) -> None:
        content = json.loads(document("alpha"))
        for version in (1, 2, 3, True, 1.0, 99, "3"):
            with self.subTest(version=version):
                content["format_version"] = version
                error = _metadata_error(json.dumps(content).encode(), self.manifest)

                if type(version) is int and version in (1, 2, 3):
                    self.assertIsNone(error)
                else:
                    self.assertIn("format_version", str(error))

    def test_missing_or_invalid_metadata_is_identified_before_comparing_fields(self) -> None:
        valid = json.loads(document("alpha"))
        for content, reason in (
            (None, "invalid mod.json or mod.jsonc format"),
            ({**valid, "format": "unknown"}, "invalid mod.json or mod.jsonc format"),
            ({"format": "gen3-content-mod", "format_version": 3}, "missing mod object"),
            ({**valid, "mod": []}, "missing mod object"),
        ):
            with self.subTest(content=content):
                error = _metadata_error(json.dumps(content).encode(), self.manifest)
                self.assertIn(reason, str(error))

    def test_quoted_comment_markers_survive_trailing_commas_and_comments(self) -> None:
        quoted = 'escaped " //,} /* also ,] \\ end'
        encoded = json.dumps(quoted)
        text = '{"field":[' + encoded + ', /* trailing */], // next\n}'

        decoded = json.loads(_strip_jsonc(text))

        self.assertEqual({"field": [quoted]}, decoded)

    def test_comma_only_collections_and_excessive_nesting_fail_closed(self) -> None:
        for invalid in (b"{,}", b"[,]", b"[1,,]", b"[" * 2000 + b"]" * 2000):
            with self.subTest(prefix=invalid[:5]):
                raw = document("alpha").replace(b'"Synthetic"', invalid)
                self.assertIn("invalid or ambiguous", str(_metadata_error(raw, self.manifest)))

    def test_long_plain_string_does_not_build_per_character_regex_frames(self) -> None:
        size = 256 * 1024
        text = '"' + 'x' * size + '"'
        decoded, peak = measure_peak(lambda: _strip_jsonc(text))

        self.assertEqual(text, decoded)
        self.assertLess(peak, 16 * size)

    def test_depth_counts_open_containers_not_siblings(self) -> None:
        siblings = b"[" + b",".join([b"[]"] * 33) + b"]"
        raw = document("alpha").replace(b'"Synthetic"', siblings)

        self.assertIsNone(_metadata_error(raw, self.manifest))

    def test_invalid_json_is_not_release_metadata(self) -> None:
        valid = document("alpha")
        for raw in (b"{", valid.replace(b'"Synthetic"', b'NaN'),
                    valid.replace(b'"version":', b'"version": "9.9.9", "version":')):
            with self.subTest(raw=raw):
                self.assertEqual("invalid or ambiguous mod.json or mod.jsonc", _metadata_error(raw, self.manifest))

    def test_sdk_depth_limit_counts_only_containers_outside_strings(self) -> None:
        for depth, accepted in ((32, True), (33, False)):
            with self.subTest(depth=depth):
                nested = b"[" * (depth - 2) + b'"[[["' + b"]" * (depth - 2)
                raw = document("alpha").replace(b'"Synthetic"', nested)
                error = _metadata_error(raw, self.manifest)
                self.assertEqual(accepted, error is None)

    def test_short_blob_or_missing_terminator_is_not_a_successful_read(self) -> None:
        for raw, size, message in ((b"abc", 4, "truncated"), (b"abc!", 3, "terminator")):
            with self.subTest(raw=raw), self.assertRaisesRegex(verify_source.SourceReadError, message):
                list(_chunks(io.BytesIO(raw), size))


class ObjectReaderTests(unittest.TestCase):
    def test_response_must_be_the_requested_blob_with_a_decimal_size(self) -> None:
        requested = 'a' * 40
        for response in (f"{'b' * 40} blob 1", f"{requested} tree 1", f"{requested} blob +1"):
            with self.subTest(response=response):
                process = Mock(stdin=io.BytesIO(), stdout=io.BytesIO((response + "\n").encode()))
                with self.assertRaisesRegex(verify_source.SourceReadError, "^cannot read pinned blob$"):
                    verify_source._request_blob(process, requested)

    @unittest.skipUnless(hasattr(sys, "set_int_max_str_digits"), "interpreter decimal conversion limit")
    def test_oversized_decimal_length_is_a_safe_reader_error(self) -> None:
        limit = sys.int_info.str_digits_check_threshold
        self.addCleanup(sys.set_int_max_str_digits, sys.get_int_max_str_digits())
        sys.set_int_max_str_digits(limit)
        requested = "a" * 40
        header = f"{requested} blob {'9' * (limit + 1)}\n".encode()
        process = Mock(stdin=io.BytesIO(), stdout=io.BytesIO(header))

        with self.assertRaisesRegex(verify_source.SourceReadError, "^cannot read pinned blob$"):
            verify_source._request_blob(process, requested)

    def test_metadata_is_reassembled_across_multiple_reads(self) -> None:
        requested = "a" * 40
        raw = document("alpha")
        response = f"{requested} blob {len(raw)}\n".encode() + raw + b"\n"
        process = Mock(stdin=io.BytesIO(), stdout=io.BytesIO(response))

        with patch.object(verify_source, "CHUNK_SIZE", 7):
            digest, assembled = verify_source._hash_tree(process, {b"mod.json": requested})

        self.assertEqual(ALPHA_HASH, digest)
        self.assertEqual(raw, assembled)

    def test_capacity_matches_the_supported_tree_and_document_bounds(self) -> None:
        self.assertEqual(4 * 1024 * 1024, verify_source.MAX_LISTING_BYTES)
        self.assertEqual(4096, verify_source.MAX_TREE_FILES)
        self.assertEqual(64 * 1024 * 1024, verify_source.MAX_TREE_BYTES)
        self.assertEqual(4 * 1024 * 1024, verify_source.MAX_DOCUMENT_BYTES)

    def test_maximum_number_of_long_sdk_paths_fits_the_listing_budget(self) -> None:
        prefix = b"100644 blob " + b"a" * 40 + b"\t" + b"d" * 240 + b"/"
        listing = b"".join(prefix + f"{index:011}.txt\0".encode() for index in range(4096))
        self.assertEqual((54 + 256) * 4096, len(listing))
        with patch.object(verify_source, "_reader") as reader:
            reader.return_value.__enter__.return_value.stdout = io.BytesIO(listing)
            self.assertEqual(listing, verify_source._git(Path("."), "ls-tree", "-rz", "HEAD"))

    @staticmethod
    def read_listing(listing: bytes, limit: int) -> bytes:
        with patch.object(verify_source, "_reader") as reader, \
                patch.object(verify_source, "MAX_LISTING_BYTES", limit), patch.object(verify_source, "CHUNK_SIZE", 3):
            reader.return_value.__enter__.return_value.stdout = io.BytesIO(listing)
            return verify_source._git(Path("."), "ls-tree")

    def test_listing_limit_is_inclusive_across_chunks(self) -> None:
        listing = b"x" * 8
        self.assertEqual(listing, self.read_listing(listing, limit=len(listing)))

    def test_listing_overflow_is_rejected_across_chunks(self) -> None:
        limit = 8
        with self.assertRaisesRegex(verify_source.SourceReadError, "listing exceeds"):
            self.read_listing(b"x" * (limit + 1), limit=limit)

    def test_payload_tree_validators_enforce_v1_and_v2_path_boundaries(self) -> None:
        self.assertEqual(16, verify_source.MAX_TREE_DEPTH)
        self.assertEqual(256, verify_source.MAX_TREE_PATH_BYTES)

        exact_256_path = b"d" * 240 + b"/" + b"00000000000.txt"
        over_256_path = b"d" * 241 + b"/" + b"00000000000.txt"
        max_depth_path = b"/".join(f"d{index}".encode("ascii") for index in range(1, 17)) + b"/leaf.txt"
        over_depth_path = b"/".join(f"d{index}".encode("ascii") for index in range(1, 18)) + b"/leaf.txt"
        self.assertEqual(256, len(exact_256_path))
        self.assertEqual(257, len(over_256_path))
        self.assertEqual(16, max_depth_path.count(b"/"))
        self.assertEqual(17, over_depth_path.count(b"/"))

        oid = "a" * 40
        for valid_path in (b"mod.json", exact_256_path, max_depth_path):
            with self.subTest(valid_path=valid_path):
                blobs = {b"mod.json": oid, valid_path: oid}
                self.assertIsNone(verify_source._validate_v1_payload_tree(blobs))
                self.assertIsNone(verify_source._validate_v2_payload_tree(blobs))

        for v1_only_path, v2_fragment in (
            (b".git", "unsafe relative path"),
            (b".git/config", "unsafe relative path"),
            (b"sub/.git/config", "unsafe relative path"),
            (b"hub-submission.json", "hub-submission.json"),
            (b"data/Hub-Submission.JSON", "hub-submission.json"),
        ):
            with self.subTest(v1_only_path=v1_only_path):
                blobs = {b"mod.json": oid, v1_only_path: oid}
                self.assertIsNone(verify_source._validate_v1_payload_tree(blobs))
                v2_error = verify_source._validate_v2_payload_tree(blobs)
                self.assertIsNotNone(v2_error)
                self.assertIn(v2_fragment, str(v2_error))

        rejected_cases = (
            (over_256_path, "unsafe relative path"),
            (over_depth_path, "directory depth limit"),
            (b"assets/my sprite.txt", "unsafe relative path"),
            (b"assets/bad:name.txt", "unsafe relative path"),
            (b"assets/bad\x07.txt", "unsafe relative path"),
            (b"assets\\file.txt", "unsafe relative path"),
            (b"assets/caf\xc3\xa9.txt", "non-ASCII relative path"),
            (b"", "unsafe relative path"),
            (b".", "unsafe relative path"),
            (b"..", "unsafe relative path"),
            (b"assets/./a.txt", "unsafe relative path"),
            (b"assets/../a.txt", "unsafe relative path"),
            (b"/mod.json", "unsafe relative path"),
            (b"assets/", "unsafe relative path"),
            (b"assets//a.txt", "unsafe relative path"),
        )
        for bad_path, expected_fragment in rejected_cases:
            with self.subTest(bad_path=bad_path):
                blobs = {b"mod.json": oid, bad_path: oid}
                v1_error = verify_source._validate_v1_payload_tree(blobs)
                v2_error = verify_source._validate_v2_payload_tree(blobs)
                self.assertIsNotNone(v1_error)
                self.assertIsNotNone(v2_error)
                self.assertIn(expected_fragment, str(v1_error))
                self.assertIn(expected_fragment, str(v2_error))


class ReleaseTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.catalog = root / "catalog"
        self.output = root / "release" / "index.json"
        self.git_dir = root / "reviewed.git"
        self.git("init", "--bare", "--template=", "--object-format=sha1")
        self.alpha = self.pin(self.tree({"mod.json": document("alpha")}))

    def git(self, *arguments: str, data: bytes = b"") -> str:
        environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        environment.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        result = subprocess.run(
            ["git", f"--git-dir={self.git_dir}", *arguments],
            input=data,
            capture_output=True,
            env=environment,
            check=True,
        )
        return result.stdout.decode("ascii").strip()

    def tree(self, files: dict[str, bytes | str]) -> str:
        entries = []
        for name, content in files.items():
            if isinstance(content, bytes):
                blob = self.git("hash-object", "-w", "--stdin", data=content)
                entries.append(f"100644 blob {blob}\t{name}\n")
            else:
                entries.append(f"040000 tree {content}\t{name}\n")
        return self.git("mktree", data="".join(entries).encode("ascii"))

    def tree_bytes(self, files: dict[bytes, bytes | str]) -> str:
        entries: list[bytes] = []
        for name, content in files.items():
            if isinstance(content, bytes):
                blob = self.git("hash-object", "-w", "--stdin", data=content)
                entries.append(f"100644 blob {blob}\t".encode("ascii") + name + b"\0")
            else:
                entries.append(f"040000 tree {content}\t".encode("ascii") + name + b"\0")
        return self.git("mktree", "-z", data=b"".join(entries))

    def tree_with_nested_file(
        self,
        root_files: dict[str, bytes | str],
        directory_names: tuple[str, ...],
        leaf_name: str,
        leaf_content: bytes,
    ) -> str:
        assert directory_names
        subtree_oid = self.tree({leaf_name: leaf_content})
        for directory_name in reversed(directory_names[1:]):
            subtree_oid = self.tree({directory_name: subtree_oid})
        combined = dict(root_files)
        combined[directory_names[0]] = subtree_oid
        return self.tree(combined)

    def pin(self, tree: str) -> str:
        author = "Fixture <fixture@example.invalid> 1000000000 +0000"
        raw = f"tree {tree}\nauthor {author}\ncommitter {author}\n\nSynthetic\n"
        return self.git("hash-object", "-t", "commit", "-w", "--stdin", data=raw.encode("ascii"))

    def write_pointer(self, mod_id: str = "alpha", **overrides: object) -> None:
        manifest = make_manifest(
            mod_id,
            repository=REPOSITORY,
            version="1.0.0",
            commit=self.alpha,
            subdir=".",
            sha256=ALPHA_HASH,
        )
        manifest.update(overrides)
        write_manifest(self.catalog, f"{mod_id}.json", manifest)

    def release(self, *sources: tuple[str, Path]) -> tuple[int, str]:
        arguments = ["--repo-root", str(self.catalog), "--output", str(self.output)]
        for url, directory in sources or ((REPOSITORY, self.git_dir),):
            arguments.extend(["--source", url, str(directory)])
        errors = io.StringIO()
        with redirect_stderr(errors):
            status = main(arguments)
        return status, errors.getvalue()

    def assert_rejected(self, mod_id: str, field: str) -> None:
        self.assertTrue(validate_repository(self.catalog).is_valid)

        status, diagnostics = self.release()

        self.assertNotEqual(status, 0)
        self.assertIn(mod_id, diagnostics)
        self.assertIn(field, diagnostics)
        self.assertFalse(self.output.exists())

    def test_executable_regular_document_has_the_same_digest(self) -> None:
        blob = self.git("rev-parse", f"{self.alpha}:mod.json")
        tree = self.git("mktree", data=f"100755 blob {blob}\tmod.json\n".encode())
        self.write_pointer(commit=self.pin(tree))

        status, diagnostics = self.release()

        self.assertEqual(0, status, diagnostics)

    def test_duplicate_tree_paths_fail_before_hashing(self) -> None:
        self.write_pointer()
        blob = self.git("rev-parse", f"{self.alpha}:mod.json")
        listing = f"100644 blob {blob}\tmod.json\0".encode() * 2
        with patch.object(verify_source, "_git", side_effect=[b"", b"commit\n", listing]):
            self.assert_rejected("alpha", "duplicate blob path")

    def test_the_git_reader_ignores_inherited_stores_and_forbids_fetching(self) -> None:
        self.write_pointer()
        empty = self.git_dir.parent / "empty"
        (empty / "objects").mkdir(parents=True)
        ambient = {"GIT_ALTERNATE_OBJECT_DIRECTORIES": str(self.git_dir / "objects"),
                   "GIT_ALLOW_PROTOCOL": "https", "GIT_NO_LAZY_FETCH": "0"}

        with patch.dict(os.environ, ambient), patch.object(subprocess, "Popen", wraps=subprocess.Popen) as processes:
            status, diagnostics = self.release((REPOSITORY, empty))

        self.assertEqual(1, status)
        self.assertIn("cannot read pinned commit", diagnostics)
        self.assertFalse(self.output.exists())
        self.assertGreaterEqual(processes.call_count, 2)
        for call in processes.call_args_list:
            environment = call.kwargs["env"]
            self.assertNotIn("GIT_ALTERNATE_OBJECT_DIRECTORIES", environment)
            self.assertEqual("", environment["GIT_ALLOW_PROTOCOL"])
            self.assertEqual("1", environment["GIT_NO_LAZY_FETCH"])
            self.assertIn("--no-replace-objects", call.args[0])
            self.assertIn(call.args[0][3], {"init", "cat-file", "ls-tree"})

    def write_two_repository_catalog(self) -> tuple[str, Path]:
        other_url = "https://example.invalid/second.git"
        first = self.git_dir
        self.git_dir = first.parent / "second.git"
        self.git("init", "--bare", "--template=", "--object-format=sha1")
        beta = self.pin(self.tree({"mod.json": document("beta", "alpha")}))
        self.write_pointer("beta", repository=other_url, requires=["alpha"], commit=beta, sha256=BETA_HASH)
        alpha = make_manifest("alpha", repository=REPOSITORY, version="1.0.0", commit=self.alpha, sha256=ALPHA_HASH)
        alpha.pop("subdir")
        write_manifest(self.catalog, "alpha.json", alpha)
        return other_url, first

    def test_distinct_repositories_are_bound_by_url_not_argument_order(self) -> None:
        other_url, first = self.write_two_repository_catalog()
        expected = self.catalog / "dist/index.json"
        self.assertTrue(build_index(self.catalog, expected).is_valid)

        status, diagnostics = self.release((other_url, self.git_dir), (REPOSITORY, first))

        self.assertEqual(0, status, diagnostics)
        self.assertEqual(expected.read_bytes(), self.output.read_bytes())

        self.assertNotIn("subdir", json.loads(self.output.read_bytes())["mods"][0])

    def test_swapping_the_bound_repository_stores_preserves_the_previous_release(self) -> None:
        other_url, first = self.write_two_repository_catalog()
        self.output.parent.mkdir()
        self.output.write_bytes(b"previous")

        status, diagnostics = self.release((other_url, first), (REPOSITORY, self.git_dir))

        self.assertEqual(1, status)
        self.assertEqual(["alpha", "beta"], [line.split()[0] for line in diagnostics.splitlines()])
        self.assertEqual(b"previous", self.output.read_bytes())

    def test_bound_directory_without_an_object_store_is_not_a_source(self) -> None:
        self.write_pointer()

        status, diagnostics = self.release((REPOSITORY, self.catalog))

        self.assertEqual(1, status)
        self.assertIn("alpha [invalid_source]: repository object directory unavailable", diagnostics)
        self.assertFalse(self.output.exists())

    def test_all_failed_pointers_are_reported_without_publishing(self) -> None:
        self.write_pointer(repository="https://example.invalid/unbound.git")
        self.write_pointer("beta", sha256=BETA_HASH)
        self.output.parent.mkdir()
        self.output.write_bytes(b"previous")

        status, diagnostics = self.release()

        self.assertEqual(1, status)
        self.assertEqual(diagnostics.splitlines(), [
            "alpha [repository]: no reviewed source",
            "beta [invalid_source]: sha256 does not match the pinned tree",
        ])
        self.assertEqual(b"previous", self.output.read_bytes())

    def test_reordered_requirements_are_rejected(self) -> None:
        self.write_pointer()
        self.write_pointer("beta", requires=["alpha"], sha256=BETA_HASH,
                           commit=self.pin(self.tree({"mod.json": document("beta", "alpha")})))
        gamma = self.pin(self.tree({"mod.json": document("gamma", "alpha", "beta")}))
        self.write_pointer("gamma", commit=gamma, requires=["beta", "alpha"], sha256=GAMMA_HASH)
        self.assert_rejected("gamma", "requires does not match mod.requires")

    def test_substituting_a_direct_requirement_is_not_a_match(self) -> None:
        self.write_pointer()
        beta = self.pin(self.tree({"mod.json": document("beta", "alpha")}))
        self.write_pointer("beta", requires=["delta"], sha256=BETA_HASH, commit=beta)
        self.write_pointer("delta", commit=self.pin(self.tree({"mod.json": document("delta")})),
                           sha256=DELTA_HASH)

        self.assert_rejected("beta", "requires does not match mod.requires")

    def test_script_uses_its_own_catalog_and_replaces_an_existing_release(self) -> None:
        self.write_pointer()
        self.output.parent.mkdir()
        self.output.write_bytes(b"stale")
        scripts = self.catalog / "scripts"
        scripts.mkdir()
        for name in ("verify_source.py", "build_index.py", "validate_hub.py"):
            shutil.copyfile(Path(verify_source.__file__).with_name(name), scripts / name)
        expected = self.catalog / "dist/index.json"
        self.assertTrue(build_index(self.catalog, expected).is_valid)
        command = [sys.executable, "-I", str(scripts / "verify_source.py")]
        source = ["--source", REPOSITORY, str(self.git_dir)]
        output = ["--output", str(self.output)]

        result = subprocess.run(command + source + output, capture_output=True, check=False)

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(expected.read_bytes(), self.output.read_bytes())

    def test_release_cli_requires_both_source_and_output(self) -> None:
        command = [sys.executable, "-I", str(Path(verify_source.__file__).resolve())]
        source = ["--source", REPOSITORY, str(self.git_dir)]
        output = ["--output", str(self.output)]
        for supplied, missing in ((source, b"--output"), (output, b"--source")):
            with self.subTest(missing=missing):
                failure = subprocess.run(command + supplied, capture_output=True, check=False)
                self.assertEqual(2, failure.returncode)
                self.assertIn(missing, failure.stderr)

    def test_tree_limits_stop_before_replacing_an_output(self) -> None:
        self.write_pointer()
        for constant, reason in (("MAX_TREE_FILES", "too many files"), ("MAX_TREE_BYTES", "tree exceeds"),
                                 ("MAX_LISTING_BYTES", "listing exceeds")):
            with self.subTest(constant=constant), patch.object(verify_source, constant, 0):
                self.assert_rejected("alpha", reason)

    def test_wrong_version_fails_even_with_the_correct_tree_hash(self) -> None:
        self.write_pointer(version="1.0.1")

        self.assert_rejected("alpha", "version")

    def test_renamed_pointer_still_has_to_match_the_document_id(self) -> None:
        self.write_pointer("alias")

        self.assert_rejected("alias", "mod.id")

    def test_missing_direct_requirement_fails_even_with_a_valid_graph(self) -> None:
        self.write_pointer()
        beta = self.pin(self.tree({"mod.json": document("beta", "alpha")}))
        self.write_pointer("beta", commit=beta, sha256=BETA_HASH, requires=[])

        self.assert_rejected("beta", "requires")

    def test_valid_digest_for_a_different_tree_is_rejected(self) -> None:
        self.write_pointer(sha256=BETA_HASH)

        self.assert_rejected("alpha", "sha256")

    def test_three_matching_modules_produce_the_legacy_index_bytes(self) -> None:
        beta = self.tree({"mod.json": document("beta", "alpha")})
        gamma = self.tree({"mod.json": document("gamma", "alpha", "beta")})
        shared = self.pin(self.tree({"modules": self.tree({"beta": beta, "gamma": gamma})}))
        self.write_pointer(
            "gamma",
            commit=shared,
            subdir="modules/gamma",
            requires=["alpha", "beta"],
            sha256=GAMMA_HASH,
        )
        self.write_pointer(
            "beta",
            commit=shared,
            subdir="modules/beta",
            requires=["alpha"],
            sha256=BETA_HASH,
        )
        self.write_pointer()
        legacy = self.catalog / "dist" / "index.json"
        self.assertTrue(build_index(self.catalog, legacy).is_valid)

        status, diagnostics = self.release()

        self.assertEqual(status, 0, diagnostics)
        self.assertEqual(self.output.read_bytes(), legacy.read_bytes())
        pointers = json.loads(self.output.read_bytes())["mods"]
        self.assertNotIn("subdir", pointers[0])
        self.assertEqual("modules/beta", pointers[1]["subdir"])
        self.assertEqual("modules/gamma", pointers[2]["subdir"])

    def test_unavailable_evidence_never_overwrites_a_previous_release(self) -> None:
        self.output.parent.mkdir()
        self.output.write_bytes(b"previous release")
        for field, value in (
            ("repository", "https://example.invalid/other.git"),
            ("commit", "f" * 40),
            ("subdir", "absent"),
            ("subdir", "mod.json"),
        ):
            with self.subTest(field=field, value=value):
                self.write_pointer(**{field: value})
                self.assertTrue(validate_repository(self.catalog).is_valid)

                status, diagnostics = self.release()

                self.assertNotEqual(status, 0)
                self.assertIn("alpha", diagnostics)
                self.assertIn(field, diagnostics)
                self.assertEqual(self.output.read_bytes(), b"previous release")

    def test_pin_must_be_a_commit_not_its_tree_id(self) -> None:
        self.write_pointer(commit=self.tree({"mod.json": document("alpha")}))

        self.assert_rejected("alpha", "commit must name a Git commit")

    def test_subdir_must_be_a_tree_not_a_gitlink_to_an_available_commit(self) -> None:
        link = self.git("mktree", data=f"160000 commit {self.alpha}\tlinked\n".encode("ascii"))
        self.write_pointer(commit=self.pin(link), subdir="linked")

        self.assert_rejected("alpha", "subdir must name a directory in the pinned commit")

    def test_symlinks_and_gitlinks_are_not_regular_source_evidence(self) -> None:
        link_target = self.git("hash-object", "-w", "--stdin", data=b"mod.json")
        for entry in (f"120000 blob {link_target}", f"160000 commit {self.alpha}"):
            with self.subTest(entry=entry):
                tree = self.git("mktree", data=f"{entry}\tlink\n".encode("ascii"))
                self.write_pointer(commit=self.pin(tree))

                self.assert_rejected("alpha", "regular")

    def test_mixed_raw_bytes_are_hashed_in_path_order_regardless_of_checkout_settings(self) -> None:
        data = self.tree({"raw": b"\x00\xff\r\nline\n"})
        tree = self.tree({"mod.json": document("alpha"), "data": data, "data.txt": b"only-in-source\r\n"})
        self.write_pointer(
            commit=self.pin(tree),
            sha256="c37d4b7ec862de72f79f7ffbf977be71768c8c68514db2ded1690467126b316c",
        )
        outputs = []
        for autocrlf in ("true", "false"):
            self.git("config", "core.autocrlf", autocrlf)

            status, diagnostics = self.release()

            self.assertEqual(status, 0, diagnostics)
            outputs.append(self.output.read_bytes())
        self.assertEqual(outputs[0], outputs[1])
        self.assertNotIn(b"only-in-source", outputs[0])

    def test_requires_exactly_one_root_document_even_with_a_matching_digest(self) -> None:
        raw = document("alpha")
        for files, digest in (
            ({"other": raw}, "5fa34cacdb2a079b5d8c4048f6220be9672e395141fc603bb9f05df43d68445c"),
            (
                {"mod.json": raw, "mod.jsonc": raw},
                "70008af9739b0aaf9441a66826da31fd0e6b532a89357b0d4f8e5849c304153e",
            ),
        ):
            with self.subTest(files=list(files)):
                self.write_pointer(commit=self.pin(self.tree(files)), sha256=digest)

                self.assert_rejected("alpha", "mod.json")

    def test_matching_digest_does_not_authorize_duplicate_metadata(self) -> None:
        duplicate = document("alpha").replace(b'"version":', b'"version": "9.9.9", "version":')
        self.write_pointer(
            commit=self.pin(self.tree({"mod.json": duplicate})),
            sha256="d4c0318979472db597e8e73055ae293046bcba6d56bb60c31c37f5d904817130",
        )

        self.assert_rejected("alpha", "invalid or ambiguous mod.json or mod.jsonc")

    def test_jsonc_is_parsed_without_changing_the_hashed_bytes_or_quoted_text(self) -> None:
        raw = document("alpha").replace(b'"Synthetic"', b'"escaped \\" //,} /*" /* metadata */')
        raw = raw.replace(b"}}", b",}, // trailing\r\n}")
        self.write_pointer(
            commit=self.pin(self.tree({"mod.jsonc": raw})),
            sha256="510272371887740f253582dffd5da695f58a4fba783ea893240aa5ce63d33f59",
        )

        status, diagnostics = self.release()

        self.assertEqual(status, 0, diagnostics)

    def test_duplicate_bindings_are_not_an_implicit_choice_of_origin(self) -> None:
        self.write_pointer()

        with redirect_stderr(io.StringIO()) as errors, self.assertRaises(SystemExit) as failure:
            main(
                [
                    "--repo-root", str(self.catalog),
                    "--source", REPOSITORY, "not-the-reviewed-source",
                    "--source", REPOSITORY, str(self.git_dir),
                    "--output", str(self.output),
                ]
            )

        self.assertNotEqual(failure.exception.code, 0)
        self.assertIn("--source", errors.getvalue())
        self.assertFalse(self.output.exists())

    @unittest.skipUnless(os.name == "posix", "POSIX creation permissions")
    def test_new_release_inherits_the_legacy_build_mode(self) -> None:
        self.write_pointer()
        legacy = self.catalog / "dist/index.json"
        previous_mask = os.umask(0o027)
        self.addCleanup(os.umask, previous_mask)
        self.assertTrue(build_index(self.catalog, legacy).is_valid)

        status, diagnostics = self.release()

        self.assertEqual(0, status, diagnostics)
        self.assertEqual(0o640, stat.S_IMODE(self.output.stat().st_mode))
        self.assertEqual(stat.S_IMODE(legacy.stat().st_mode), stat.S_IMODE(self.output.stat().st_mode))
        self.assertEqual(legacy.read_bytes(), self.output.read_bytes())

    @unittest.skipUnless(os.name == "posix", "POSIX ownership")
    def test_replacement_starts_private_and_restores_ownership_before_access(self) -> None:
        self.output.parent.mkdir()
        self.output.write_bytes(b"old")
        previous_mask = os.umask(0o022)
        self.addCleanup(os.umask, previous_mask)
        original = self.output.stat()
        owner = original.st_uid + 1
        expected_size = len(verify_source.render_index_json(()).encode("utf-8"))
        self.assertGreater(expected_size, 0)
        observed: list[tuple[int, int, int, int]] = []

        def record_ownership(descriptor: int, user_id: int, group_id: int) -> None:
            candidate = os.fstat(descriptor)
            observed.append((user_id, group_id, stat.S_IMODE(candidate.st_mode), candidate.st_size))

        for group in (original.st_gid, original.st_gid + 1):
            with self.subTest(group=group):
                observed.clear()
                previous = Mock(st_mode=stat.S_IFREG | 0o640, st_uid=owner, st_gid=group)
                with patch.object(Path, "lstat", return_value=previous), patch.object(os, "fchown", record_ownership):
                    verify_source._write_release(self.output, ())

                self.assertEqual([(owner, group, 0o600, expected_size)], observed)
                self.assertEqual(0o640, stat.S_IMODE(self.output.stat().st_mode))

    @unittest.skipUnless(os.name == "posix", "POSIX ownership")
    def test_same_owner_needs_no_ownership_privilege(self) -> None:
        self.output.parent.mkdir()
        self.output.write_bytes(b"old")
        self.output.chmod(0o640)

        with patch.object(os, "fchown", side_effect=PermissionError):
            verify_source._write_release(self.output, ())

        self.assertEqual(0o640, stat.S_IMODE(self.output.stat().st_mode))
        self.assertEqual(verify_source.render_index_json(()).encode("utf-8"), self.output.read_bytes())

    @unittest.skipUnless(os.name == "posix", "POSIX publication lock")
    def test_busy_publisher_preserves_private_output(self) -> None:
        import fcntl

        self.write_pointer()
        self.output.parent.mkdir()
        self.output.write_bytes(b"private")
        self.output.chmod(0o600)
        directory = os.open(self.output.parent, os.O_RDONLY)
        try:
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
            status, errors = self.release()
        finally:
            os.close(directory)

        self.assertEqual((1, "Cannot write release output.\n"), (status, errors))
        self.assertEqual(b"private", self.output.read_bytes())
        self.assertEqual([self.output], list(self.output.parent.iterdir()))

    @unittest.skipUnless(os.name == "posix", "POSIX publication lock")
    def test_publication_lock_covers_snapshot_through_replace_then_releases(self) -> None:
        import fcntl

        self.output.parent.mkdir()
        directory = os.open(self.output.parent, os.O_RDONLY)
        self.addCleanup(os.close, directory)
        original_lstat = Path.lstat
        original_replace = Path.replace
        events: list[str] = []

        def assert_locked(stage: str) -> None:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(directory, fcntl.LOCK_SH | fcntl.LOCK_NB)
            events.append(stage)

        def snapshot(output: Path) -> os.stat_result:
            assert_locked("snapshot")
            return original_lstat(output)

        def replace(candidate: Path, output: Path) -> Path:
            assert_locked("replace")
            return original_replace(candidate, output)

        with patch.object(Path, "lstat", snapshot), patch.object(Path, "replace", replace):
            verify_source._write_release(self.output, ())

        self.assertEqual(["snapshot", "replace"], events)
        fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)

    @unittest.skipUnless(os.name == "posix", "POSIX publication lock")
    def test_failed_replace_releases_the_lock(self) -> None:
        import fcntl

        self.output.parent.mkdir()
        directory = os.open(self.output.parent, os.O_RDONLY)
        self.addCleanup(os.close, directory)
        with patch.object(Path, "replace", side_effect=PermissionError), self.assertRaises(PermissionError):
            verify_source._write_release(self.output, ())

        fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.assertFalse(self.output.exists())

    def inject_late_close_error(self) -> list[int]:
        original_close = os.close
        attempts: list[int] = []

        def close_directory(descriptor: int) -> None:
            self.assertNotIn(descriptor, attempts, "retried a closed lock descriptor")
            if not os.path.samestat(os.fstat(descriptor), self.output.parent.stat()):
                original_close(descriptor)
                return
            attempts.append(descriptor)
            original_close(descriptor)
            raise OSError("injected after close")

        close_patch = patch.object(os, "close", close_directory)
        close_patch.start()
        self.addCleanup(close_patch.stop)
        return attempts

    @unittest.skipUnless(os.name == "posix", "POSIX publication lock")
    def test_failed_replace_remains_the_cause_after_a_late_close_error(self) -> None:
        self.output.parent.mkdir()
        self.output.write_bytes(b"old")
        denied = PermissionError("replace denied")
        attempts = self.inject_late_close_error()

        with patch.object(Path, "replace", side_effect=denied), self.assertRaises(PermissionError) as failure:
            verify_source._write_release(self.output, ())

        self.assertIs(denied, failure.exception)
        self.assertEqual(1, len(attempts))
        self.assertEqual(b"old", self.output.read_bytes())
        self.assertEqual([self.output], list(self.output.parent.iterdir()))

    @unittest.skipUnless(os.name == "posix", "POSIX publication lock")
    def test_postcommit_close_error_does_not_report_a_failed_release(self) -> None:
        self.write_pointer()
        self.output.parent.mkdir()
        self.output.write_bytes(b"old")
        attempts = self.inject_late_close_error()

        status, diagnostics = self.release()

        self.assertEqual(1, len(attempts))
        self.assertEqual(0, status, diagnostics)
        self.assertNotIn("Cannot write release output", diagnostics)
        self.assertEqual(verify_source.render_index_json(validate_repository(self.catalog).manifests).encode(),
                         self.output.read_bytes())

    @unittest.skipUnless(os.name == "posix", "POSIX ownership")
    def test_failed_group_restoration_keeps_only_the_previous_release(self) -> None:
        self.write_pointer()
        self.output.parent.mkdir()
        self.output.write_bytes(b"old")
        original = self.output.stat()
        previous = Mock(st_mode=original.st_mode, st_uid=original.st_uid, st_gid=original.st_gid + 1)
        with patch.object(Path, "lstat", return_value=previous), patch.object(os, "fchown", side_effect=PermissionError):
            status, errors = self.release()

        self.assertEqual((1, "Cannot write release output.\n"), (status, errors))
        self.assertEqual(b"old", self.output.read_bytes())
        self.assertEqual([self.output], list(self.output.parent.iterdir()))

    @unittest.skipUnless(os.name == "posix", "POSIX permissions")
    def test_replacement_drops_special_bits(self) -> None:
        self.output.parent.mkdir()
        self.output.touch()
        self.output.chmod(0o1640)

        verify_source._write_release(self.output, ())

        self.assertEqual(0o640, stat.S_IMODE(self.output.stat().st_mode))

    @unittest.skipUnless(os.name == "posix", "POSIX symlink permissions")
    def test_symlink_is_replaced_without_inheriting_target_or_link_permissions(self) -> None:
        self.output.parent.mkdir()
        target = self.output.with_name("target")
        target.write_bytes(b"untouched")
        target.chmod(0o600)
        self.output.symlink_to(target)
        previous_mask = os.umask(0o027)
        self.addCleanup(os.umask, previous_mask)

        verify_source._write_release(self.output, ())

        self.assertEqual(b"untouched", target.read_bytes())
        self.assertFalse(self.output.is_symlink())
        self.assertEqual(0o640, stat.S_IMODE(self.output.stat().st_mode))

    def test_a_name_collision_never_overwrites_or_removes_another_candidate(self) -> None:
        self.output.parent.mkdir()
        self.output.write_bytes(b"previous")
        existing = self.output.with_name(".index-collision.tmp")
        existing.write_bytes(b"another writer")

        with patch.object(verify_source.secrets, "token_hex", return_value="collision"), self.assertRaises(FileExistsError):
            verify_source._write_release(self.output, ())

        self.assertEqual(b"another writer", existing.read_bytes())
        self.assertEqual(b"previous", self.output.read_bytes())

    @unittest.skipUnless(os.name == "posix", "POSIX replacement permissions")
    def test_replacing_an_existing_release_preserves_its_readers(self) -> None:
        self.write_pointer()
        self.output.parent.mkdir()
        previous_mask = os.umask(0o022)
        self.addCleanup(os.umask, previous_mask)
        for mode in (0o600, 0o640, 0o664):
            with self.subTest(mode=mode):
                self.output.write_bytes(b"previous")
                self.output.chmod(mode)

                status, diagnostics = self.release()

                self.assertEqual(0, status, diagnostics)
                self.assertEqual(mode, stat.S_IMODE(self.output.stat().st_mode))
                self.assertNotEqual(b"previous", self.output.read_bytes())

    def test_an_unexpected_subtree_cannot_substitute_for_a_reviewed_path(self) -> None:
        self.write_pointer(subdir="reviewed")
        for entry in ("040000 tree {}\tother\0", "040000 tree {}\treviewedX",
                      "100644 tree {}\treviewed\0", "040000 blob {}\treviewed\0"):
            listing = entry.format(self.alpha).encode()
            with self.subTest(entry=entry), patch.object(verify_source, "_git", side_effect=[b"", b"commit\n", listing]):
                self.assert_rejected("alpha", "subdir must name a directory in the pinned commit")

    def test_an_unexpected_value_error_is_not_a_public_source_diagnostic(self) -> None:
        self.write_pointer()
        with patch.object(verify_source, "_git", side_effect=[b"", ValueError("internal failure")]):
            with self.assertRaisesRegex(ValueError, "^internal failure$"):
                self.release()
        self.assertFalse(self.output.exists())

    def test_release_needs_no_directory_cleanup_after_replacing_the_index(self) -> None:
        self.write_pointer()
        self.output.parent.mkdir()
        self.output.write_bytes(b"old output")
        cleanup = tempfile.TemporaryDirectory.cleanup

        def fail_after_publication(directory: tempfile.TemporaryDirectory[str]) -> None:
            cleanup(directory)
            if self.output.read_bytes() != b"old output":
                raise PermissionError("late cleanup")

        with patch.object(tempfile.TemporaryDirectory, "cleanup", fail_after_publication):
            status, errors = self.release()

        self.assertEqual(0, status, errors)
        self.assertNotEqual(b"old output", self.output.read_bytes())

    def test_exact_document_limit_hashes_and_decodes_every_block(self) -> None:
        raw = document("alpha").rjust(4 * 1024 * 1024)
        self.write_pointer(commit=self.pin(self.tree({"mod.json": raw})),
                           sha256="9abe1e6cfe46b00c1ea1100f134bd7bd5c37bbeb28c28a8b004764b14361b6fd")

        status, diagnostics = self.release()

        self.assertEqual(0, status, diagnostics)

    def test_malformed_listing_is_reported_without_parser_details(self) -> None:
        self.write_pointer()
        for entry in ("broken\0", "100644 blob {}\tprivate", "100644 blob a\tprivate\0",
                      "100644 blob " + "g" * 40 + "\tprivate\0", "100644 blob {}\t\0",
                      "800644 blob {}\tprivate\0", "100644 data {}\tprivate\0"):
            listing = entry.format(self.alpha).encode()
            with self.subTest(entry=entry), patch.object(verify_source, "_git", side_effect=[b"", b"commit\n", listing]):
                status, diagnostics = self.release()

                self.assertEqual(1, status)
                self.assertEqual("alpha [invalid_source]: invalid pinned tree listing\n", diagnostics)
                self.assertFalse(self.output.exists())

    def test_distinct_files_count_towards_a_single_inclusive_budget(self) -> None:
        root = document("alpha")
        asset = b"x"
        name = "d" * 240
        subtree = self.tree({"00000000000.txt": asset})
        tree = self.tree({name: subtree, "mod.json": root})
        self.write_pointer(commit=self.pin(tree), sha256="cb4662fb97ca3c08b0087e5743bf561e7f433efdec3d983afe157084a3523c41")
        total = len(root) + len(asset)
        self.output.parent.mkdir()
        for budget in (total, total - 1):
            with self.subTest(budget=budget), patch.object(verify_source, "MAX_TREE_BYTES", budget), \
                    patch.object(verify_source, "MAX_TREE_FILES", 2):
                self.output.write_bytes(b"previous release")

                status, diagnostics = self.release()

                if budget == total:
                    self.assertEqual(0, status, diagnostics)
                    self.assertEqual("alpha", json.loads(self.output.read_bytes())["mods"][0]["id"])
                else:
                    self.assertEqual(1, status)
                    self.assertIn("pinned tree exceeds the SDK size limit", diagnostics)
                    self.assertEqual(b"previous release", self.output.read_bytes())

    def test_larger_than_supported_metadata_stops_before_publication(self) -> None:
        raw = document("alpha") + b" " * (4 * 1024 * 1024)
        self.write_pointer(commit=self.pin(self.tree({"mod.json": raw})))

        self.assert_rejected("alpha", "document exceeds")

    def test_large_assets_are_hashed_without_buffering_their_contents(self) -> None:
        tree = self.tree({"mod.json": document("alpha"), "asset": b"x" * (6 * 1024 * 1024)})
        self.write_pointer(commit=self.pin(tree), sha256="b73f1d4091c28e011ab3111e309bb4dcc923a8e6907f124bf0a5e127d6274c29")

        (status, diagnostics), peak = measure_peak(self.release)

        self.assertEqual(0, status, diagnostics)
        self.assertLess(peak, 3 * 1024 * 1024)

    def test_a_failed_output_replace_preserves_the_previous_release(self) -> None:
        self.write_pointer()
        self.output.parent.mkdir()
        self.output.write_bytes(b"previous release")

        with patch.object(Path, "replace", side_effect=PermissionError):
            status, diagnostics = self.release()

        self.assertNotEqual(status, 0)
        self.assertIn("output", diagnostics)
        self.assertEqual(self.output.read_bytes(), b"previous release")
        self.assertEqual(list(self.output.parent.iterdir()), [self.output])

    def test_missing_blob_cannot_be_replaced_by_a_local_ref_or_a_working_file(self) -> None:
        self.write_pointer()
        replacement = self.pin(self.tree({"mod.json": document("other")}))
        blob = self.git("rev-parse", f"{self.alpha}^{{tree}}:mod.json")
        self.git("replace", self.alpha, replacement)
        loose_object = self.git_dir / "objects" / blob[:2] / blob[2:]
        # Git for Windows creates loose objects with the read-only attribute.
        loose_object.chmod(0o600)
        loose_object.unlink()
        (self.git_dir / "mod.json").write_bytes(document("alpha"))

        self.assert_rejected("alpha", "cannot read pinned blob")

    def test_missing_git_blocks_release_but_not_structure_checks(self) -> None:
        self.write_pointer()

        with patch.dict(os.environ, PATH=""):
            self.assertTrue(validate_repository(self.catalog).is_valid)
            status, diagnostics = self.release()

        self.assertNotEqual(status, 0)
        self.assertIn("Git", diagnostics)
        self.assertFalse(self.output.exists())

    def test_invalid_graph_is_rejected_before_source_validation(self) -> None:
        self.write_pointer(requires=["missing"])

        with patch.dict(os.environ, PATH=""):
            status, diagnostics = self.release()

        self.assertNotEqual(status, 0)
        self.assertIn("dangling_dependency", diagnostics)
        self.assertFalse(self.output.exists())

    def test_v1_accepts_engine_boundary_paths_dot_git_and_hub_submission(self) -> None:
        root_document = document("alpha")
        depth_16_dirs = tuple(f"d{index}" for index in range(1, 17))
        depth_16_path = ("/".join(depth_16_dirs) + "/leaf.txt").encode("ascii")
        exact_256_dir = "d" * 240
        exact_256_path = f"{exact_256_dir}/00000000000.txt".encode("ascii")
        self.assertEqual(256, len(exact_256_path))

        cases = (
            (
                "exact_256_bytes",
                self.tree({exact_256_dir: self.tree({"00000000000.txt": b"ok"}), "mod.json": root_document}),
                {b"mod.json": root_document, exact_256_path: b"ok"},
            ),
            (
                "max_depth_16",
                self.tree_with_nested_file({"mod.json": root_document}, depth_16_dirs, "leaf.txt", b"ok"),
                {b"mod.json": root_document, depth_16_path: b"ok"},
            ),
            (
                "dot_git_preserved",
                self.tree_bytes({b"mod.json": root_document, b".git": self.tree_bytes({b"config": b"[core]\n"})}),
                {b"mod.json": root_document, b".git/config": b"[core]\n"},
            ),
            (
                "hub_submission_allowed_in_v1",
                self.tree({"mod.json": root_document, "hub-submission.json": b"{}\n"}),
                {b"mod.json": root_document, b"hub-submission.json": b"{}\n"},
            ),
        )
        for label, tree_oid, expected_files in cases:
            with self.subTest(case=label):
                self.write_pointer(
                    commit=self.pin(tree_oid),
                    sha256=canonical_tree_sha256(expected_files),
                )

                status, diagnostics = self.release()

                self.assertEqual(0, status, diagnostics)
                self.assertEqual("alpha", json.loads(self.output.read_bytes())["mods"][0]["id"])

    def test_v1_rejects_over_limit_and_unsafe_payload_paths_before_hashing(self) -> None:
        root_document = document("alpha")
        over_256_dir = "d" * 241
        over_256_path = f"{over_256_dir}/00000000000.txt".encode("ascii")
        self.assertEqual(257, len(over_256_path))
        depth_17_dirs = tuple(f"d{index}" for index in range(1, 18))
        depth_17_path = ("/".join(depth_17_dirs) + "/leaf.txt").encode("ascii")

        self.output.parent.mkdir(parents=True, exist_ok=True)
        cases = (
            (
                "path_257_bytes",
                self.tree({over_256_dir: self.tree({"00000000000.txt": b"x"}), "mod.json": root_document}),
                {b"mod.json": root_document, over_256_path: b"x"},
                "unsafe relative path",
            ),
            (
                "depth_17",
                self.tree_with_nested_file({"mod.json": root_document}, depth_17_dirs, "leaf.txt", b"x"),
                {b"mod.json": root_document, depth_17_path: b"x"},
                "directory depth limit",
            ),
            (
                "space_in_segment",
                self.tree_bytes(
                    {
                        b"mod.json": root_document,
                        b"assets": self.tree_bytes({b"my sprite.txt": b"x"}),
                    }
                ),
                {b"mod.json": root_document, b"assets/my sprite.txt": b"x"},
                "unsafe relative path",
            ),
            (
                "non_ascii_segment",
                self.tree_bytes(
                    {
                        b"mod.json": root_document,
                        b"assets": self.tree_bytes({b"caf\xc3\xa9.txt": b"x"}),
                    }
                ),
                {b"mod.json": root_document, b"assets/caf\xc3\xa9.txt": b"x"},
                "non-ASCII relative path",
            ),
        )
        for label, tree_oid, files_map, expected_reason in cases:
            with self.subTest(case=label):
                self.output.write_bytes(b"previous release")
                self.write_pointer(
                    commit=self.pin(tree_oid),
                    sha256=canonical_tree_sha256(files_map),
                )
                self.assertTrue(validate_repository(self.catalog).is_valid)

                status, diagnostics = self.release()

                self.assertEqual(1, status)
                self.assertIn("alpha", diagnostics)
                self.assertIn(expected_reason, diagnostics)
                self.assertEqual(b"previous release", self.output.read_bytes())

    def test_v1_rejects_dot_dotdot_and_empty_segments_in_tree_listing(self) -> None:
        self.write_pointer()
        blob = self.git("rev-parse", f"{self.alpha}:mod.json").encode("ascii")
        for bad_path in (
            b"./extra.txt",
            b"assets/../extra.txt",
            b"/extra.txt",
            b"assets//extra.txt",
            b"assets/",
        ):
            with self.subTest(bad_path=bad_path):
                listing = (
                    b"100644 blob " + blob + b"\tmod.json\0"
                    + b"100644 blob " + blob + b"\t" + bad_path + b"\0"
                )
                with patch.object(verify_source, "_git", side_effect=[b"", b"commit\n", listing]):
                    self.assert_rejected("alpha", "unsafe relative path")


class V2SourceVerificationTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.catalog = self.root / "catalog"
        self.trusted = self.root / "trusted"
        self.git_dir = self.root / "reviewed.git"
        self.git("init", "--bare", "--template=", "--object-format=sha1")

        alpha_100_doc = versioned_document("alpha", "1.0.0", format_version=2)
        alpha_100_tree = self.tree({"mod.json": alpha_100_doc})
        self.alpha_100_commit = self.pin_subdir("mods/alpha", alpha_100_tree)
        self.alpha_100_sha256 = canonical_tree_sha256({b"mod.json": alpha_100_doc})

        alpha_110_doc = (
            b'// synthetic v2 jsonc\n'
            b'{"format": "gen3-content-mod", "format_version": 3, '
            b'"mod": {"id": "alpha", "version": "1.1.0", "name": "Mod alpha", '
            b'"game": "example:game/demo",},}\n'
        )
        alpha_110_tree = self.tree({"mod.jsonc": alpha_110_doc})
        self.alpha_110_commit = self.pin_subdir("mods/alpha", alpha_110_tree)
        self.alpha_110_sha256 = canonical_tree_sha256({b"mod.jsonc": alpha_110_doc})

        self.beta_100_commit = "1" * 40
        self.beta_100_sha256 = "b" * 64

        beta_110_doc = versioned_document("beta", "1.1.0", "alpha", format_version=3)
        beta_110_tree = self.tree({"mod.json": beta_110_doc})
        self.beta_110_commit = self.pin_subdir("mods/beta", beta_110_tree)
        self.beta_110_sha256 = canonical_tree_sha256({b"mod.json": beta_110_doc})

    def git(self, *arguments: str, data: bytes = b"") -> str:
        environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        environment.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        result = subprocess.run(
            ["git", f"--git-dir={self.git_dir}", *arguments],
            input=data,
            capture_output=True,
            env=environment,
            check=True,
        )
        return result.stdout.decode("ascii").strip()

    def tree(self, files: dict[str, bytes | str]) -> str:
        entries: list[str] = []
        for name, content in files.items():
            if isinstance(content, bytes):
                blob = self.git("hash-object", "-w", "--stdin", data=content)
                entries.append(f"100644 blob {blob}\t{name}\n")
            else:
                entries.append(f"040000 tree {content}\t{name}\n")
        return self.git("mktree", data="".join(entries).encode("ascii"))

    def tree_bytes(self, files: dict[bytes, bytes | str]) -> str:
        entries: list[bytes] = []
        for name, content in files.items():
            if isinstance(content, bytes):
                blob = self.git("hash-object", "-w", "--stdin", data=content)
                entries.append(f"100644 blob {blob}\t".encode("ascii") + name + b"\0")
            else:
                entries.append(f"040000 tree {content}\t".encode("ascii") + name + b"\0")
        return self.git("mktree", "-z", data=b"".join(entries))

    def tree_with_nested_file(
        self,
        root_files: dict[str, bytes | str],
        directory_names: tuple[str, ...],
        leaf_name: str,
        leaf_content: bytes,
    ) -> str:
        assert directory_names
        subtree_oid = self.tree({leaf_name: leaf_content})
        for directory_name in reversed(directory_names[1:]):
            subtree_oid = self.tree({directory_name: subtree_oid})
        combined = dict(root_files)
        combined[directory_names[0]] = subtree_oid
        return self.tree(combined)

    def pin(self, tree_oid: str) -> str:
        author = "Fixture <fixture@example.invalid> 1000000000 +0000"
        raw = f"tree {tree_oid}\nauthor {author}\ncommitter {author}\n\nSynthetic\n"
        return self.git("hash-object", "-t", "commit", "-w", "--stdin", data=raw.encode("ascii"))

    def pin_subdir(self, subdir: str | None, subtree_oid: str) -> str:
        if subdir is None or subdir == ".":
            return self.pin(subtree_oid)
        current_oid = subtree_oid
        for segment in reversed(subdir.split("/")):
            current_oid = self.tree({segment: current_oid})
        return self.pin(current_oid)

    def default_origins(self) -> dict[str, dict[str, object]]:
        return {
            "alpha": {
                "source_kind": "git",
                "repository": REPOSITORY,
                "subdir": "mods/alpha",
            },
            "beta": {
                "source_kind": "git",
                "repository": REPOSITORY,
                "subdir": "mods/beta",
            },
        }

    def write_default_baseline(self, filename: str = "baseline.v2.json") -> Path:
        payload: dict[str, object] = {
            "format": "gen3-mod-hub-index",
            "format_version": 2,
            "mods": [
                {
                    "id": "alpha",
                    "name": "Mod alpha",
                    "description": "Synthetic alpha baseline.",
                    "tags": ["synthetic"],
                    "releases": [
                        make_active_release(
                            "1.0.0",
                            repository=REPOSITORY,
                            commit=self.alpha_100_commit,
                            subdir="mods/alpha",
                            requires=[],
                            sha256=self.alpha_100_sha256,
                        )
                    ],
                },
                {
                    "id": "beta",
                    "name": "Mod beta",
                    "description": "Synthetic beta baseline.",
                    "tags": ["synthetic"],
                    "releases": [
                        make_active_release(
                            "1.0.0",
                            repository=REPOSITORY,
                            commit=self.beta_100_commit,
                            subdir="mods/beta",
                            requires=[],
                            sha256=self.beta_100_sha256,
                        )
                    ],
                },
            ],
        }
        return write_json(self.trusted / filename, payload)

    def write_default_origins(self, filename: str = "origins.json") -> Path:
        return write_json(self.trusted / filename, self.default_origins())

    def alpha_releases(
        self,
        *,
        release_110_overrides: Mapping[str, object] | None = None,
        reverse_order: bool = False,
    ) -> list[dict[str, object]]:
        release_100 = make_active_release(
            "1.0.0",
            repository=REPOSITORY,
            commit=self.alpha_100_commit,
            subdir="mods/alpha",
            requires=[],
            sha256=self.alpha_100_sha256,
        )
        release_110 = make_active_release(
            "1.1.0",
            repository=REPOSITORY,
            commit=self.alpha_110_commit,
            subdir="mods/alpha",
            requires=[],
            required_features=[],
            sha256=self.alpha_110_sha256,
        )
        if release_110_overrides:
            release_110.update(release_110_overrides)
        releases = [release_100, release_110]
        if reverse_order:
            releases.reverse()
        return releases

    def beta_releases(
        self,
        *,
        release_110_overrides: Mapping[str, object] | None = None,
        reverse_order: bool = False,
    ) -> list[dict[str, object]]:
        release_100 = make_withdrawn_release(
            "1.0.0",
            sha256=self.beta_100_sha256,
            superseded_by="1.1.0",
        )
        release_110 = make_active_release(
            "1.1.0",
            repository=REPOSITORY,
            commit=self.beta_110_commit,
            subdir="mods/beta",
            requires=[{"id": "alpha", "range": ">=1.0.0,<2.0.0"}],
            required_features=["content.format.3"],
            sha256=self.beta_110_sha256,
        )
        if release_110_overrides:
            release_110.update(release_110_overrides)
        releases = [release_100, release_110]
        if reverse_order:
            releases.reverse()
        return releases

    def write_default_candidate(
        self,
        repo_root: Path | None = None,
        *,
        alpha_110_overrides: Mapping[str, object] | None = None,
        beta_110_overrides: Mapping[str, object] | None = None,
        reverse_order: bool = False,
    ) -> Path:
        target_root = repo_root or self.catalog
        write_manifest(
            target_root,
            "alpha.json",
            make_v2_manifest(
                "alpha",
                self.alpha_releases(
                    release_110_overrides=alpha_110_overrides,
                    reverse_order=reverse_order,
                ),
            ),
        )
        write_manifest(
            target_root,
            "beta.json",
            make_v2_manifest(
                "beta",
                self.beta_releases(
                    release_110_overrides=beta_110_overrides,
                    reverse_order=reverse_order,
                ),
            ),
        )
        return target_root

    def run_v2_cli(self, arguments: list[str]) -> tuple[int, str, str]:
        stdout_buffer = io.StringIO()
        stderr_buffer = io.StringIO()
        with redirect_stdout(stdout_buffer), redirect_stderr(stderr_buffer):
            status_code = main(["--v2", *arguments])
        return status_code, stdout_buffer.getvalue(), stderr_buffer.getvalue()

    def single_mod_catalog(
        self,
        commit: str,
        sha256: str,
        *,
        mod_id: str = "alpha",
        version: str = "1.0.0",
        subdir: str | None = "mods/alpha",
        requires: tuple[str | ReleaseRequirement, ...] = (),
        required_features: tuple[str, ...] = (),
        include_withdrawn: bool = False,
    ) -> NormalizedCatalog:
        releases: list[ReleaseRecord] = []
        if include_withdrawn:
            releases.append(
                ReleaseRecord(
                    version="0.9.0",
                    status="withdrawn",
                    sha256="c" * 64,
                    withdrawal=WithdrawalInfo(
                        reason="upstream_unavailable",
                        superseded_by=version,
                    ),
                )
            )
        releases.append(
            ReleaseRecord(
                version=version,
                status="active",
                sha256=sha256,
                repository=REPOSITORY,
                commit=commit,
                subdir=subdir,
                requires=requires,
                engine_min="0.1.0",
                required_features=required_features,
            )
        )
        return NormalizedCatalog(
            mods=(
                ModHistory(
                    schema_version=2,
                    mod_id=mod_id,
                    name=f"Mod {mod_id}",
                    description="Synthetic v2 catalog fixture.",
                    authors=("example",),
                    tags=("synthetic",),
                    releases=tuple(releases),
                ),
            )
        )

    def test_v2_api_and_cli_verify_active_and_withdrawn_releases_deterministically(self) -> None:
        baseline_path = self.write_default_baseline()
        origins_path = self.write_default_origins()
        self.write_default_candidate(self.catalog)
        alt_root = self.root / "alt-catalog"
        self.write_default_candidate(alt_root, reverse_order=True)

        repo_result = verify_v2_repository(
            self.catalog,
            {REPOSITORY: self.git_dir},
            baseline_path=baseline_path,
            approved_origins_path=origins_path,
            allowed_withdrawals=("beta@1.0.0",),
        )
        alt_result = verify_v2_repository(
            self.catalog,
            {REPOSITORY: self.git_dir},
            mods_dir=alt_root / "mods",
            baseline_path=baseline_path,
            approved_origins_path=origins_path,
            allowed_withdrawals=("beta@1.0.0",),
        )
        direct_result = verify_v2_catalog_sources(
            repo_result.catalog,
            {REPOSITORY: self.git_dir},
            approved_origins=self.default_origins(),
        )

        expected_verified = (("alpha", "1.0.0"), ("alpha", "1.1.0"), ("beta", "1.1.0"))
        expected_skipped = (("beta", "1.0.0"),)
        self.assertTrue(repo_result.is_valid, [error.format_line() for error in repo_result.errors])
        self.assertEqual(expected_verified, repo_result.verified_releases)
        self.assertEqual(expected_skipped, repo_result.skipped_withdrawn)
        self.assertEqual(repo_result.verified_releases, alt_result.verified_releases)
        self.assertEqual(repo_result.skipped_withdrawn, alt_result.skipped_withdrawn)
        self.assertEqual(repo_result.catalog.to_v2_dict(), alt_result.catalog.to_v2_dict())
        self.assertTrue(direct_result.is_valid, [error.format_line() for error in direct_result.errors])
        self.assertEqual(expected_verified, direct_result.verified_releases)
        self.assertEqual(expected_skipped, direct_result.skipped_withdrawn)

        cli_args_primary = [
            "--repo-root",
            str(self.catalog),
            "--baseline",
            str(baseline_path),
            "--approved-origins",
            str(origins_path),
            "--allow-withdrawal",
            "beta@1.0.0",
            "--source",
            REPOSITORY,
            str(self.git_dir),
        ]
        cli_args_alt = [*cli_args_primary, "--mods-dir", str(alt_root / "mods")]
        status_primary, stdout_primary, stderr_primary = self.run_v2_cli(cli_args_primary)
        status_alt, stdout_alt, stderr_alt = self.run_v2_cli(cli_args_alt)

        self.assertEqual(0, status_primary, stderr_primary)
        self.assertEqual(0, status_alt, stderr_alt)
        self.assertEqual("", stderr_primary)
        self.assertEqual("", stderr_alt)
        self.assertEqual(
            "Verified 3 active v2 release(s), skipped 1 withdrawn tombstone(s), 0 errors.\n",
            stdout_primary,
        )
        self.assertEqual(stdout_primary, stdout_alt)

    def test_v2_rejects_digest_metadata_and_required_features_mismatches(self) -> None:
        baseline_path = self.write_default_baseline()
        origins_path = self.write_default_origins()
        sentinel = self.catalog / "dist" / "index.v2.json"
        sentinel.parent.mkdir(parents=True, exist_ok=True)
        sentinel.write_bytes(b"sentinel\n")

        wrong_version_doc = versioned_document("alpha", "9.9.9", format_version=3)
        wrong_version_commit = self.pin_subdir("mods/alpha", self.tree({"mod.json": wrong_version_doc}))
        wrong_version_sha256 = canonical_tree_sha256({b"mod.json": wrong_version_doc})

        wrong_id_doc = versioned_document("other", "1.1.0", format_version=3)
        wrong_id_commit = self.pin_subdir("mods/alpha", self.tree({"mod.json": wrong_id_doc}))
        wrong_id_sha256 = canonical_tree_sha256({b"mod.json": wrong_id_doc})

        missing_req_doc = versioned_document("beta", "1.1.0", format_version=3)
        missing_req_commit = self.pin_subdir("mods/beta", self.tree({"mod.json": missing_req_doc}))
        missing_req_sha256 = canonical_tree_sha256({b"mod.json": missing_req_doc})

        format2_doc = versioned_document("beta", "1.1.0", "alpha", format_version=2)
        format2_commit = self.pin_subdir("mods/beta", self.tree({"mod.json": format2_doc}))
        format2_sha256 = canonical_tree_sha256({b"mod.json": format2_doc})

        repo_cases: tuple[
            tuple[str, Mapping[str, object] | None, Mapping[str, object] | None, str, str],
            ...,
        ] = (
            (
                "digest_mismatch",
                {"sha256": "0" * 64},
                None,
                "alpha@1.1.0",
                "sha256 does not match the pinned tree",
            ),
            (
                "version_mismatch",
                {"commit": wrong_version_commit, "sha256": wrong_version_sha256},
                None,
                "alpha@1.1.0",
                "version does not match mod.version",
            ),
            (
                "id_mismatch",
                {"commit": wrong_id_commit, "sha256": wrong_id_sha256},
                None,
                "alpha@1.1.0",
                "id does not match mod.id",
            ),
            (
                "requires_mismatch",
                None,
                {"commit": missing_req_commit, "sha256": missing_req_sha256},
                "beta@1.1.0",
                "requires does not match mod.requires",
            ),
            (
                "required_features_format_conflict",
                None,
                {"commit": format2_commit, "sha256": format2_sha256},
                "beta@1.1.0",
                "conflicts with format_version 2",
            ),
        )

        for label, alpha_overrides, beta_overrides, expected_target, expected_message in repo_cases:
            with self.subTest(case=label):
                self.write_default_candidate(
                    self.catalog,
                    alpha_110_overrides=alpha_overrides,
                    beta_110_overrides=beta_overrides,
                )

                result = verify_v2_repository(
                    self.catalog,
                    {REPOSITORY: self.git_dir},
                    baseline_path=baseline_path,
                    approved_origins_path=origins_path,
                    allowed_withdrawals=("beta@1.0.0",),
                )
                status_code, stdout_text, stderr_text = self.run_v2_cli(
                    [
                        "--repo-root",
                        str(self.catalog),
                        "--baseline",
                        str(baseline_path),
                        "--approved-origins",
                        str(origins_path),
                        "--allow-withdrawal",
                        "beta@1.0.0",
                        "--source",
                        REPOSITORY,
                        str(self.git_dir),
                    ]
                )

                self.assertFalse(result.is_valid)
                self.assertTrue(
                    any(
                        error.path == expected_target
                        and error.code == "invalid_source"
                        and expected_message in error.message
                        for error in result.errors
                    ),
                    [error.format_line() for error in result.errors],
                )
                self.assertEqual(1, status_code)
                self.assertEqual("", stdout_text)
                self.assertIn(expected_target, stderr_text)
                self.assertIn(expected_message, stderr_text)
                self.assertEqual(b"sentinel\n", sentinel.read_bytes())

        direct_feature_cases = (
            (("lua.combat.v2",), "unsupported required_features entry 'lua.combat.v2'"),
            (("content.format.3", "content.format.3"), "required_features contains duplicate entries"),
        )
        for bad_features, expected_message in direct_feature_cases:
            with self.subTest(required_features=bad_features):
                catalog = self.single_mod_catalog(
                    self.alpha_100_commit,
                    self.alpha_100_sha256,
                    required_features=bad_features,
                )

                result = verify_v2_catalog_sources(catalog, {REPOSITORY: self.git_dir})

                self.assertFalse(result.is_valid)
                self.assertEqual((), result.verified_releases)
                self.assertTrue(
                    any(
                        error.code == "invalid_source" and expected_message in error.message
                        for error in result.errors
                    ),
                    [error.format_line() for error in result.errors],
                )

    def test_v2_payload_tree_enforces_boundaries_and_rejects_violations(self) -> None:
        baseline_path = self.write_default_baseline()
        origins_path = self.write_default_origins()
        mod_doc = versioned_document("alpha", "1.1.0", format_version=3)

        exact_256_dir = "d" * 240
        exact_256_path = f"{exact_256_dir}/00000000000.txt".encode("ascii")
        depth_16_dirs = tuple(f"d{index}" for index in range(1, 17))
        depth_16_path = ("/".join(depth_16_dirs) + "/leaf.txt").encode("ascii")
        valid_boundary_cases = (
            (
                "exact_256_bytes",
                self.tree({exact_256_dir: self.tree({"00000000000.txt": b"ok"}), "mod.json": mod_doc}),
                {b"mod.json": mod_doc, exact_256_path: b"ok"},
            ),
            (
                "max_depth_16",
                self.tree_with_nested_file({"mod.json": mod_doc}, depth_16_dirs, "leaf.txt", b"ok"),
                {b"mod.json": mod_doc, depth_16_path: b"ok"},
            ),
        )
        for label, payload_tree, files_map in valid_boundary_cases:
            with self.subTest(valid_case=label):
                catalog = self.single_mod_catalog(
                    self.pin_subdir("mods/alpha", payload_tree),
                    canonical_tree_sha256(files_map),
                    version="1.1.0",
                    required_features=("content.format.3",),
                )

                result = verify_v2_catalog_sources(catalog, {REPOSITORY: self.git_dir})

                self.assertTrue(result.is_valid, [error.format_line() for error in result.errors])
                self.assertEqual((("alpha", "1.1.0"),), result.verified_releases)

        over_256_dir = "d" * 241
        over_256_path = f"{over_256_dir}/00000000000.txt".encode("ascii")
        depth_17_dirs = tuple(f"d{index}" for index in range(1, 18))
        depth_17_path = ("/".join(depth_17_dirs) + "/leaf.txt").encode("ascii")
        violation_cases = (
            (
                "root_hub_submission",
                self.tree({"mod.json": mod_doc, "hub-submission.json": b"{}\n"}),
                {b"mod.json": mod_doc, b"hub-submission.json": b"{}\n"},
                "hub-submission.json",
            ),
            (
                "nested_hub_submission_mixed_case",
                self.tree({"mod.json": mod_doc, "data": self.tree({"Hub-Submission.JSON": b"{}\n"})}),
                {b"mod.json": mod_doc, b"data/Hub-Submission.JSON": b"{}\n"},
                "hub-submission.json",
            ),
            (
                "root_dot_git",
                self.tree_bytes({b"mod.json": mod_doc, b".git": b"gitdir: ../real\n"}),
                {b"mod.json": mod_doc, b".git": b"gitdir: ../real\n"},
                "unsafe relative path",
            ),
            (
                "nested_dot_git",
                self.tree_bytes(
                    {b"mod.json": mod_doc, b".git": self.tree_bytes({b"config": b"[core]\n"})}
                ),
                {b"mod.json": mod_doc, b".git/config": b"[core]\n"},
                "unsafe relative path",
            ),
            (
                "depth_17",
                self.tree_with_nested_file({"mod.json": mod_doc}, depth_17_dirs, "leaf.txt", b"x"),
                {b"mod.json": mod_doc, depth_17_path: b"x"},
                "directory depth limit",
            ),
            (
                "path_257_bytes",
                self.tree({over_256_dir: self.tree({"00000000000.txt": b"x"}), "mod.json": mod_doc}),
                {b"mod.json": mod_doc, over_256_path: b"x"},
                "unsafe relative path",
            ),
            (
                "space_in_segment",
                self.tree_bytes(
                    {
                        b"mod.json": mod_doc,
                        b"assets": self.tree_bytes({b"my sprite.txt": b"x"}),
                    }
                ),
                {b"mod.json": mod_doc, b"assets/my sprite.txt": b"x"},
                "unsafe relative path",
            ),
            (
                "non_ascii_segment",
                self.tree_bytes(
                    {
                        b"mod.json": mod_doc,
                        b"assets": self.tree_bytes({b"caf\xc3\xa9.txt": b"x"}),
                    }
                ),
                {b"mod.json": mod_doc, b"assets/caf\xc3\xa9.txt": b"x"},
                "non-ASCII relative path",
            ),
        )
        for label, payload_tree, files_map, expected_reason in violation_cases:
            with self.subTest(violation=label):
                commit_oid = self.pin_subdir("mods/alpha", payload_tree)
                digest = canonical_tree_sha256(files_map)
                catalog = self.single_mod_catalog(commit_oid, digest, version="1.1.0")

                direct_result = verify_v2_catalog_sources(catalog, {REPOSITORY: self.git_dir})
                self.write_default_candidate(
                    self.catalog,
                    alpha_110_overrides={"commit": commit_oid, "sha256": digest},
                )
                status_code, _, stderr_text = self.run_v2_cli(
                    [
                        "--repo-root",
                        str(self.catalog),
                        "--baseline",
                        str(baseline_path),
                        "--approved-origins",
                        str(origins_path),
                        "--allow-withdrawal",
                        "beta@1.0.0",
                        "--source",
                        REPOSITORY,
                        str(self.git_dir),
                    ]
                )

                self.assertFalse(direct_result.is_valid)
                self.assertTrue(
                    any(expected_reason in error.message for error in direct_result.errors),
                    [error.format_line() for error in direct_result.errors],
                )
                self.assertEqual(1, status_code)
                self.assertIn("alpha@1.1.0", stderr_text)
                self.assertIn(expected_reason, stderr_text)

    def test_v2_refuses_missing_or_unapproved_origins_and_baseline_violations(self) -> None:
        baseline_path = self.write_default_baseline()
        origins_path = self.write_default_origins()
        self.write_default_candidate(self.catalog)

        missing_baseline_result = verify_v2_repository(
            self.catalog,
            {REPOSITORY: self.git_dir},
            baseline_path=None,
            approved_origins_path=origins_path,
        )
        self.assertFalse(missing_baseline_result.is_valid)
        self.assertIn("missing_baseline", {error.code for error in missing_baseline_result.errors})

        catalog = self.single_mod_catalog(
            self.alpha_100_commit,
            self.alpha_100_sha256,
            include_withdrawn=True,
        )
        missing_origin_result = verify_v2_catalog_sources(
            catalog,
            {REPOSITORY: self.git_dir},
            approved_origins={},
        )
        self.assertFalse(missing_origin_result.is_valid)
        self.assertEqual((), missing_origin_result.verified_releases)
        self.assertIn("unapproved_origin", {error.code for error in missing_origin_result.errors})

        competing_origin_result = verify_v2_catalog_sources(
            catalog,
            {REPOSITORY: self.git_dir},
            approved_origins={
                "alpha": {
                    "source_kind": "git",
                    "repository": "https://example.invalid/other.git",
                    "subdir": "mods/alpha",
                }
            },
        )
        self.assertFalse(competing_origin_result.is_valid)
        self.assertEqual((), competing_origin_result.verified_releases)
        self.assertIn("origin_mismatch", {error.code for error in competing_origin_result.errors})

        # Unapproved new mod not in baseline and without explicit approved origins.
        unapproved_root = self.root / "unapproved-catalog"
        self.write_default_candidate(unapproved_root)
        write_manifest(
            unapproved_root,
            "stranger.json",
            make_v2_manifest(
                "stranger",
                [
                    make_active_release(
                        "1.0.0",
                        repository="https://example.invalid/stranger.git",
                        commit="2" * 40,
                        subdir="mods/stranger",
                        sha256="d" * 64,
                    )
                ],
            ),
        )
        unapproved_result = verify_v2_repository(
            unapproved_root,
            {REPOSITORY: self.git_dir},
            baseline_path=baseline_path,
            allowed_withdrawals=("beta@1.0.0",),
        )
        self.assertFalse(unapproved_result.is_valid)
        self.assertIn("unapproved_origin", {error.code for error in unapproved_result.errors})

        # Rewritten baseline history for alpha@1.0.0.
        rewritten_root = self.root / "rewritten-catalog"
        self.write_default_candidate(rewritten_root)
        rewritten_alpha = self.alpha_releases()
        rewritten_alpha[0]["sha256"] = "e" * 64
        write_manifest(rewritten_root, "alpha.json", make_v2_manifest("alpha", rewritten_alpha))
        rewritten_result = verify_v2_repository(
            rewritten_root,
            {REPOSITORY: self.git_dir},
            baseline_path=baseline_path,
            approved_origins_path=origins_path,
            allowed_withdrawals=("beta@1.0.0",),
        )
        self.assertFalse(rewritten_result.is_valid)
        self.assertIn("rewritten_history", {error.code for error in rewritten_result.errors})

        # Unauthorized withdrawal of baseline active beta@1.0.0 (no --allow-withdrawal).
        unauthorized_result = verify_v2_repository(
            self.catalog,
            {REPOSITORY: self.git_dir},
            baseline_path=baseline_path,
            approved_origins_path=origins_path,
        )
        status_unauth, _, stderr_unauth = self.run_v2_cli(
            [
                "--repo-root",
                str(self.catalog),
                "--baseline",
                str(baseline_path),
                "--approved-origins",
                str(origins_path),
                "--source",
                REPOSITORY,
                str(self.git_dir),
            ]
        )
        self.assertFalse(unauthorized_result.is_valid)
        self.assertIn(
            "unauthorized_withdrawal",
            {error.code for error in unauthorized_result.errors},
        )
        self.assertEqual(1, status_unauth)
        self.assertIn("unauthorized_withdrawal", stderr_unauth)

        # Missing --source binding for active releases fails closed.
        missing_source_result = verify_v2_repository(
            self.catalog,
            {},
            baseline_path=baseline_path,
            approved_origins_path=origins_path,
            allowed_withdrawals=("beta@1.0.0",),
        )
        self.assertFalse(missing_source_result.is_valid)
        self.assertEqual((), missing_source_result.verified_releases)
        self.assertEqual(3, len(missing_source_result.errors))
        self.assertTrue(
            all(
                error.code == "repository" and error.message == "no reviewed source"
                for error in missing_source_result.errors
            ),
            [error.format_line() for error in missing_source_result.errors],
        )

    def test_v2_cli_argument_guards_fail_closed(self) -> None:
        baseline_path = self.write_default_baseline()
        self.write_default_candidate(self.catalog)

        parser_error_cases = (
            (
                "v2_forbids_output",
                [
                    "--v2",
                    "--repo-root",
                    str(self.catalog),
                    "--baseline",
                    str(baseline_path),
                    "--output",
                    str(self.root / "out.json"),
                ],
                "--output",
            ),
            (
                "v2_requires_baseline",
                ["--v2", "--repo-root", str(self.catalog)],
                "--baseline",
            ),
            (
                "baseline_requires_v2",
                [
                    "--repo-root",
                    str(self.catalog),
                    "--baseline",
                    str(baseline_path),
                    "--source",
                    REPOSITORY,
                    str(self.git_dir),
                    "--output",
                    str(self.root / "out.json"),
                ],
                "--v2",
            ),
        )
        for label, argv, expected_flag in parser_error_cases:
            with self.subTest(case=label):
                stderr_buffer = io.StringIO()
                with redirect_stderr(stderr_buffer), self.assertRaises(SystemExit) as failure:
                    main(argv)

                self.assertEqual(2, failure.exception.code)
                self.assertIn(expected_flag, stderr_buffer.getvalue())

        status_bad_url, stdout_bad_url, stderr_bad_url = self.run_v2_cli(
            [
                "--repo-root",
                str(self.catalog),
                "--baseline",
                str(baseline_path),
                "--source",
                "https://Example.Invalid/reviewed.git",
                str(self.git_dir),
            ]
        )
        self.assertEqual(1, status_bad_url)
        self.assertEqual("", stdout_bad_url)
        self.assertIn("invalid_repository", stderr_bad_url)


if __name__ == "__main__":
    unittest.main()
