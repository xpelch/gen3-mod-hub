from __future__ import annotations

from contextlib import redirect_stderr
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from scripts import check_submission as check_submission_module
from scripts.build_index import build_index
from scripts.check_submission import (
    ReviewedOrigin,
    build_expected_submission,
    build_provisional_catalog_sample,
    check_submission,
    derive_required_features,
    main,
    parse_stable_version,
    parse_version_range,
    render_canonical_json,
)
from scripts.validate_hub import validate_repository
from test_hub import make_manifest, write_manifest

REPOSITORY = "https://example.invalid/reviewed.git"
WICK_MOD_JSON = (
    b'{\n'
    b'  "format": "gen3-content-mod",\n'
    b'  "format_version": 3,\n'
    b'  "mod": {\n'
    b'    "id": "wick",\n'
    b'    "version": "1.0.0",\n'
    b'    "name": {\n'
    b'      "en": "Wick"\n'
    b'    },\n'
    b'    "game": "pokemon:game/firered"\n'
    b'  },\n'
    b'  "trainers": [],\n'
    b'  "flags": ["wick:flag/lit"]\n'
    b'}\n'
)
LANTERN_MOD_JSON = (
    b'{\n'
    b'  "format": "gen3-content-mod",\n'
    b'  "format_version": 3,\n'
    b'  "mod": {\n'
    b'    "id": "lantern",\n'
    b'    "version": "1.1.0",\n'
    b'    "name": {\n'
    b'      "en": "Lantern"\n'
    b'    },\n'
    b'    "game": "pokemon:game/firered",\n'
    b'    "requires": ["wick"]\n'
    b'  },\n'
    b'  "trainers": []\n'
    b'}\n'
)

WICK_HASH = "c4e4ea0d6bd8d452a7195d246010585ec28061ba96b90cd43e51d97c6b8c5dc2"
LANTERN_HASH = "e3ff5e03317cf4691fd7aba8c482c77cb2083a544673c734773c02d248abc0ad"
LANTERN_CRLF_HASH = "76004ca1579d27532185f08f4367333c30d1868f878aa08fbf96e33761ce6458"

ALTERNATE_HUB5_WICK_MOD_JSON = (
    b'{"format": "gen3-content-mod", "format_version": 3, "mod": {"id": "wick", '
    b'"version": "1.0.0", "name": "Wick", "game": "example:game/demo"}}\n'
)
ALTERNATE_HUB5_LANTERN_MOD_JSON = (
    b'{"format": "gen3-content-mod", "format_version": 3, "mod": {"id": "lantern", '
    b'"version": "1.1.0", "name": "Lantern", "game": "example:game/demo", "requires": ["wick"]}}\n'
)
ALTERNATE_HUB5_WICK_HASH = "9856aac0b186dff71f49981b2b535ea9b523b17354d9a8807517b550d92157be"
ALTERNATE_HUB5_LANTERN_HASH = "8a46105cde28d1abe8cd88c5ff13f449cd9f2a481d2b14203b24b0eed087ca02"

WICK_CANONICAL_SUBMISSION = (
    '{"format":"gen3-mod-submission","format_version":1,"id":"wick","version":"1.0.0",'
    '"engine_min":"0.1.0","requires":[],"required_features":["content.format.3"],'
    f'"sha256":"{WICK_HASH}"'
    "}"
)
LANTERN_CANONICAL_SUBMISSION = (
    '{"format":"gen3-mod-submission","format_version":1,"id":"lantern","version":"1.1.0",'
    '"engine_min":"0.1.0","requires":[{"id":"wick","range":">=1.0.0,<2.0.0"}],'
    '"required_features":["content.format.3"],'
    f'"sha256":"{LANTERN_HASH}"'
    "}"
)

LEGACY_INDEX_SIZE = 11415
LEGACY_INDEX_SHA256 = "7e2f98a440f413b731561517c0bf87f18947b63f196f94a1a5ba43d2c8069eae"


def write_json_file(target: Path, payload: object) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=True)
        handle.write("\n")
    return target


def make_mod_document(
    mod_id: str,
    version: str,
    *,
    format_version: int = 3,
    requires: list[str] | None = None,
) -> bytes:
    metadata: dict[str, object] = {
        "id": mod_id,
        "version": version,
        "name": mod_id.title(),
        "game": "example:game/demo",
    }
    if requires is not None:
        metadata["requires"] = requires
    content = {
        "format": "gen3-content-mod",
        "format_version": format_version,
        "mod": metadata,
        "trainers": [],
    }
    return (json.dumps(content) + "\n").encode("utf-8")


def compute_raw_tree_sha256(files: dict[bytes, bytes]) -> str:
    digest = hashlib.sha256(b"gen3-mod-hub-tree-v1\n")
    for path, content in sorted(files.items()):
        digest.update(path + b"\0" + str(len(content)).encode("ascii") + b"\n")
        digest.update(content)
        digest.update(b"\n")
    return digest.hexdigest()


class VersionAndRangeTests(unittest.TestCase):
    def test_strict_stable_version_accepts_canonical_triples(self) -> None:
        for raw, expected in (
            ("0.0.0", (0, 0, 0)),
            ("0.1.0", (0, 1, 0)),
            ("1.0.0", (1, 0, 0)),
            ("1.1.0", (1, 1, 0)),
            ("18446744073709551615.0.0", (18446744073709551615, 0, 0)),
        ):
            with self.subTest(raw=raw):
                parsed = parse_stable_version(raw)
                self.assertNotIsInstance(parsed, str)
                assert not isinstance(parsed, str)
                self.assertEqual((parsed.major, parsed.minor, parsed.patch), expected)
                self.assertEqual(parsed.canonical(), raw)

    def test_strict_stable_version_rejects_prerelease_build_leading_zeros_and_overflow(self) -> None:
        invalid_versions: list[object] = [
            "",
            "1.0",
            "1.0.0.0",
            "01.0.0",
            "1.00.0",
            "1.0.01",
            "1.1.0-rc.1",
            "1.1.0+b1",
            "1.1.0-alpha.1+build.2",
            "1.1.0 ",
            " 1.1.0",
            "1.1.0\n",
            "1.1.0\x00",
            "18446744073709551616.0.0",
            "10000000000000.10000000000000.1000",
            100,
            None,
        ]
        for raw in invalid_versions:
            with self.subTest(raw=raw):
                self.assertIsInstance(parse_stable_version(raw), str)

    def test_version_range_parses_canonical_intervals_and_detects_broadening(self) -> None:
        expected = parse_version_range(">=1.0.0,<2.0.0")
        assert not isinstance(expected, str)

        wick_ok = parse_stable_version("1.0.0")
        wick_high = parse_stable_version("1.9.9")
        wick_too_high = parse_stable_version("2.0.0")
        wick_too_low = parse_stable_version("0.9.9")
        assert not isinstance(wick_ok, str)
        assert not isinstance(wick_high, str)
        assert not isinstance(wick_too_high, str)
        assert not isinstance(wick_too_low, str)

        self.assertTrue(expected.contains(wick_ok))
        self.assertTrue(expected.contains(wick_high))
        self.assertFalse(expected.contains(wick_too_high))
        self.assertFalse(expected.contains(wick_too_low))

        for broader_raw in (">=1.0.0,<3.0.0", ">=0.9.0,<2.0.0", ">=1.0.0", "<2.0.0", "*"):
            with self.subTest(broader=broader_raw):
                broader = parse_version_range(broader_raw)
                assert not isinstance(broader, str)
                self.assertTrue(broader.is_broader_than(expected))

        narrower = parse_version_range("=1.0.0")
        assert not isinstance(narrower, str)
        self.assertFalse(narrower.is_broader_than(expected))
        self.assertFalse(expected.is_broader_than(expected))

    def test_version_range_rejects_malformed_sugar_inverted_and_noncanonical_forms(self) -> None:
        invalid_ranges: list[object] = [
            "",
            " ",
            "^1.0.0",
            "~1.0.0",
            "1.0.0",
            ">=1.0.0 || <2.0.0",
            ">=1.0.0, <2.0.0",
            "<2.0.0,>=1.0.0",
            ">=2.0.0,<1.0.0",
            ">=1.0.0,<1.0.0",
            ">1.0.0,<=1.0.0",
            "<0.0.0",
            "*,>=1.0.0",
            "=1.0.0,<2.0.0",
            ">=1.0.0,>=1.1.0",
            ">=1.0.0-alpha.1,<2.0.0",
            ">=1.0.0+b1,<2.0.0",
            ">=1.0.0,<2.0.0\x00",
            ">=1.0.0,<2.0.0 ",
            None,
        ]
        for raw in invalid_ranges:
            with self.subTest(raw=raw):
                self.assertIsInstance(parse_version_range(raw), str)

    def test_derive_required_features_emits_exact_content_format_for_supported_versions(self) -> None:
        self.assertEqual(("content.format.1",), derive_required_features(1))
        self.assertEqual(("content.format.2",), derive_required_features(2))
        self.assertEqual(("content.format.3",), derive_required_features(3))
        self.assertEqual((), derive_required_features(0))
        self.assertEqual((), derive_required_features(4))
        self.assertEqual((), derive_required_features(True))


class SubmissionReviewTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.git_dir = self.root / "reviewed.git"
        self.git("init", "--bare", "--template=", "--object-format=sha1")
        self.sources = {REPOSITORY: self.git_dir}

        self.wick_commit = self.pin(self.tree({"mod.json": WICK_MOD_JSON}))
        self.lantern_commit = self.pin(self.tree({"mod.json": LANTERN_MOD_JSON}))
        self.wick_origin = ReviewedOrigin(repository=REPOSITORY, commit=self.wick_commit)
        self.lantern_origin = ReviewedOrigin(repository=REPOSITORY, commit=self.lantern_commit)

        self.wick_author_path = write_json_file(
            self.root / "wick-staging" / "hub-submission.json",
            {
                "engine_min": "0.1.0",
                "requires": [],
                "required_features": ["content.format.3"],
            },
        )
        self.wick_submission_path = write_json_file(
            self.root / "wick-staging" / "submission.json",
            json.loads(WICK_CANONICAL_SUBMISSION),
        )
        self.lantern_author_path = write_json_file(
            self.root / "lantern-staging" / "hub-submission.json",
            {
                "engine_min": "0.1.0",
                "requires": [{"id": "wick", "range": ">=1.0.0,<2.0.0"}],
                "required_features": ["content.format.3"],
            },
        )
        self.lantern_submission_path = write_json_file(
            self.root / "lantern-staging" / "submission.json",
            json.loads(LANTERN_CANONICAL_SUBMISSION),
        )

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

    def pin(self, tree: str) -> str:
        author = "Fixture <fixture@example.invalid> 1000000000 +0000"
        raw = f"tree {tree}\nauthor {author}\ncommitter {author}\n\nSynthetic\n"
        return self.git("hash-object", "-t", "commit", "-w", "--stdin", data=raw.encode("ascii"))

    def test_ac01_reviewed_lantern_and_wick_fixture_validate_and_build_provisional_sample(self) -> None:
        wick_result = check_submission(
            self.wick_submission_path,
            self.wick_author_path,
            self.wick_origin,
            self.sources,
        )
        lantern_result = check_submission(
            self.lantern_submission_path,
            self.lantern_author_path,
            self.lantern_origin,
            self.sources,
        )

        self.assertTrue(wick_result.is_valid, [error.format_line() for error in wick_result.errors])
        self.assertTrue(lantern_result.is_valid, [error.format_line() for error in lantern_result.errors])
        assert wick_result.record is not None
        assert lantern_result.record is not None

        self.assertEqual(WICK_HASH, wick_result.record.submission.sha256)
        self.assertEqual(LANTERN_HASH, lantern_result.record.submission.sha256)
        self.assertEqual(WICK_CANONICAL_SUBMISSION, wick_result.record.submission.to_canonical_json())
        self.assertEqual(
            LANTERN_CANONICAL_SUBMISSION,
            lantern_result.record.submission.to_canonical_json(),
        )

        sample, sample_errors = build_provisional_catalog_sample(
            (lantern_result.record, wick_result.record)
        )
        self.assertEqual((), sample_errors)
        assert sample is not None

        self.assertEqual("gen3-mod-hub-submission-sample", sample["format"])
        self.assertEqual(1, sample["format_version"])
        entries = sample["entries"]
        assert isinstance(entries, list)
        self.assertEqual(["lantern", "wick"], [entry["id"] for entry in entries])

        lantern_entry = entries[0]
        self.assertEqual("1.1.0", lantern_entry["version"])
        self.assertEqual("0.1.0", lantern_entry["engine_min"])
        self.assertEqual([{"id": "wick", "range": ">=1.0.0,<2.0.0"}], lantern_entry["requires"])
        self.assertEqual(["content.format.3"], lantern_entry["required_features"])
        self.assertEqual(LANTERN_HASH, lantern_entry["sha256"])
        self.assertEqual(REPOSITORY, lantern_entry["repository"])
        self.assertEqual(self.lantern_commit, lantern_entry["commit"])

        serialized_sample = render_canonical_json(sample)
        self.assertNotIn("pokemon:game/firered", serialized_sample)
        self.assertNotIn("wick:flag/lit", serialized_sample)
        self.assertNotIn("trainers", serialized_sample)
        self.assertNotIn("official", serialized_sample)
        self.assertNotIn("trusted", serialized_sample)

    def test_ac01_subdir_and_jsonc_validate_against_raw_blobs_regardless_of_autocrlf(self) -> None:
        jsonc_bytes = (
            b'{\n'
            b'  // Synthetic JSONC Lantern\n'
            b'  "format": "gen3-content-mod",\n'
            b'  "format_version": 3,\n'
            b'  "mod": {\n'
            b'    "id": "lantern",\n'
            b'    "version": "1.1.0",\n'
            b'    "name": {"en": "Lantern"},\n'
            b'    "game": "pokemon:game/firered",\n'
            b'    "requires": ["wick",],\n'
            b'  },\n'
            b'  "trainers": [],\n'
            b'}\n'
        )
        subtree = self.tree({"mod.jsonc": jsonc_bytes})
        commit = self.pin(self.tree({"mods": self.tree({"lantern": subtree})}))
        origin = ReviewedOrigin(repository=REPOSITORY, commit=commit, subdir="mods/lantern")

        expected, build_errors = build_expected_submission(
            origin,
            self.sources,
            self.lantern_author_path,
        )
        self.assertEqual((), build_errors)
        assert expected is not None

        claim_path = write_json_file(self.root / "jsonc-claim.json", expected.to_dict())
        for autocrlf in ("true", "false"):
            self.git("config", "core.autocrlf", autocrlf)
            result = check_submission(claim_path, self.lantern_author_path, origin, self.sources)
            self.assertTrue(result.is_valid, [error.format_line() for error in result.errors])
            assert result.record is not None
            self.assertEqual(expected.sha256, result.record.submission.sha256)

    def test_ac02_broadened_dependency_range_is_rejected_and_identifies_altered_claim(self) -> None:
        for broadened_range in (">=1.0.0,<3.0.0", ">=0.9.0,<2.0.0", "*"):
            with self.subTest(range=broadened_range):
                altered = json.loads(LANTERN_CANONICAL_SUBMISSION)
                altered["requires"] = [{"id": "wick", "range": broadened_range}]
                claim_path = write_json_file(self.root / "broadened.json", altered)

                result = check_submission(
                    claim_path,
                    self.lantern_author_path,
                    self.lantern_origin,
                    self.sources,
                )

                self.assertFalse(result.is_valid)
                self.assertIsNone(result.record)
                codes = {error.code for error in result.errors}
                self.assertIn("altered_requirement_range", codes)
                diagnostics = "\n".join(error.format_line() for error in result.errors)
                self.assertIn("wick", diagnostics)
                self.assertIn("broadened", diagnostics)

    def test_ac02_omitted_required_feature_is_rejected_and_identifies_altered_claim(self) -> None:
        altered = json.loads(LANTERN_CANONICAL_SUBMISSION)
        altered["required_features"] = []
        claim_path = write_json_file(self.root / "missing-feature.json", altered)

        result = check_submission(
            claim_path,
            self.lantern_author_path,
            self.lantern_origin,
            self.sources,
        )

        self.assertFalse(result.is_valid)
        self.assertIsNone(result.record)
        codes = {error.code for error in result.errors}
        self.assertIn("omitted_required_feature", codes)
        diagnostics = "\n".join(error.format_line() for error in result.errors)
        self.assertIn("content.format.3", diagnostics)

    def test_ac02_omitted_feature_in_author_input_is_rejected_for_format_3(self) -> None:
        author_path = write_json_file(
            self.root / "author-omitted-feature.json",
            {
                "engine_min": "0.1.0",
                "requires": [{"id": "wick", "range": ">=1.0.0,<2.0.0"}],
                "required_features": [],
            },
        )

        result = check_submission(
            self.lantern_submission_path,
            author_path,
            self.lantern_origin,
            self.sources,
        )

        self.assertFalse(result.is_valid)
        self.assertIsNone(result.record)
        self.assertIn("omitted_required_feature", {error.code for error in result.errors})

    def test_alternate_hub5_payloads_missing_trainers_and_non_array_trainers_are_rejected(self) -> None:
        missing_trainers_cases = (
            (
                "alternate-wick",
                ALTERNATE_HUB5_WICK_MOD_JSON,
                self.wick_author_path,
                {
                    "format": "gen3-mod-submission",
                    "format_version": 1,
                    "id": "wick",
                    "version": "1.0.0",
                    "engine_min": "0.1.0",
                    "requires": [],
                    "required_features": ["content.format.3"],
                    "sha256": ALTERNATE_HUB5_WICK_HASH,
                },
            ),
            (
                "alternate-lantern",
                ALTERNATE_HUB5_LANTERN_MOD_JSON,
                self.lantern_author_path,
                {
                    "format": "gen3-mod-submission",
                    "format_version": 1,
                    "id": "lantern",
                    "version": "1.1.0",
                    "engine_min": "0.1.0",
                    "requires": [{"id": "wick", "range": ">=1.0.0,<2.0.0"}],
                    "required_features": ["content.format.3"],
                    "sha256": ALTERNATE_HUB5_LANTERN_HASH,
                },
            ),
        )
        for label, payload_bytes, author_path, submission_doc in missing_trainers_cases:
            with self.subTest(case=label):
                origin = ReviewedOrigin(
                    repository=REPOSITORY,
                    commit=self.pin(self.tree({"mod.json": payload_bytes})),
                )
                claim_path = write_json_file(self.root / f"{label}-claim.json", submission_doc)

                result = check_submission(claim_path, author_path, origin, self.sources)

                self.assertFalse(result.is_valid)
                self.assertIsNone(result.record)
                self.assertIn("missing_field", {error.code for error in result.errors})
                diagnostics = "\n".join(error.format_line() for error in result.errors)
                self.assertIn("trainers", diagnostics)

        for label, bad_trainers in (("object", {}), ("null", None), ("string", "[]")):
            with self.subTest(bad_trainers=label):
                bad_doc = json.loads(WICK_MOD_JSON.decode("utf-8"))
                bad_doc["trainers"] = bad_trainers
                bad_bytes = (json.dumps(bad_doc) + "\n").encode("utf-8")
                origin = ReviewedOrigin(
                    repository=REPOSITORY,
                    commit=self.pin(self.tree({"mod.json": bad_bytes})),
                )

                expected, build_errors = build_expected_submission(
                    origin,
                    self.sources,
                    self.wick_author_path,
                )

                self.assertIsNone(expected)
                self.assertIn("invalid_source", {error.code for error in build_errors})
                diagnostics = "\n".join(error.format_line() for error in build_errors)
                self.assertIn("trainers", diagnostics)

    def test_multifile_section_tree_omitting_trainers_is_accepted_with_preserved_digest(self) -> None:
        move_bytes = b'{"$schema":"../schemas/move.schema.json","id":"wick:move/ember"}\n'
        species_bytes = (
            b'[\n'
            b'  // Synthetic species entry\n'
            b'  {"id": "lantern:species/ember"},\n'
            b']\n'
        )
        lantern_jsonc = (
            b'{\n'
            b'  // Multi-file JSONC Lantern without top-level trainers\n'
            b'  "format": "gen3-content-mod",\n'
            b'  "format_version": 3,\n'
            b'  "mod": {\n'
            b'    "id": "lantern",\n'
            b'    "version": "1.1.0",\n'
            b'    "name": {"en": "Lantern"},\n'
            b'    "game": "pokemon:game/firered",\n'
            b'    "requires": ["wick",],\n'
            b'  },\n'
            b'}\n'
        )
        deep_move_bytes = b'{"id":"wick:move/deep"}\n'
        depth_four_tree = self.tree({"ember.json": deep_move_bytes})
        for directory_name in ("d4", "d3", "d2", "d1"):
            depth_four_tree = self.tree({directory_name: depth_four_tree})

        cases = (
            (
                "moves-object",
                self.tree(
                    {
                        "mod.json": ALTERNATE_HUB5_WICK_MOD_JSON,
                        "moves": self.tree({"ember.json": move_bytes}),
                    }
                ),
                {
                    b"mod.json": ALTERNATE_HUB5_WICK_MOD_JSON,
                    b"moves/ember.json": move_bytes,
                },
                self.wick_author_path,
                "wick",
                "1.0.0",
            ),
            (
                "species-jsonc-array",
                self.tree(
                    {
                        "mod.jsonc": lantern_jsonc,
                        "species": self.tree({"ember.JSONC": species_bytes}),
                    }
                ),
                {
                    b"mod.jsonc": lantern_jsonc,
                    b"species/ember.JSONC": species_bytes,
                },
                self.lantern_author_path,
                "lantern",
                "1.1.0",
            ),
            (
                "nested-depth-4",
                self.tree(
                    {
                        "mod.json": ALTERNATE_HUB5_WICK_MOD_JSON,
                        "moves": depth_four_tree,
                    }
                ),
                {
                    b"mod.json": ALTERNATE_HUB5_WICK_MOD_JSON,
                    b"moves/d1/d2/d3/d4/ember.json": deep_move_bytes,
                },
                self.wick_author_path,
                "wick",
                "1.0.0",
            ),
        )

        for label, tree_oid, raw_files, author_path, expected_id, expected_version in cases:
            with self.subTest(case=label):
                origin = ReviewedOrigin(repository=REPOSITORY, commit=self.pin(tree_oid))
                expected_sha256 = compute_raw_tree_sha256(raw_files)

                expected, build_errors = build_expected_submission(
                    origin,
                    self.sources,
                    author_path,
                )

                self.assertEqual((), build_errors)
                assert expected is not None
                self.assertEqual(expected_id, expected.mod_id)
                self.assertEqual(expected_version, expected.version.canonical())
                self.assertEqual(("content.format.3",), expected.required_features)
                self.assertEqual(expected_sha256, expected.sha256)

                claim_path = write_json_file(
                    self.root / f"multifile-{label}-claim.json",
                    expected.to_dict(),
                )
                result = check_submission(claim_path, author_path, origin, self.sources)

                self.assertTrue(
                    result.is_valid,
                    [error.format_line() for error in result.errors],
                )
                assert result.record is not None
                self.assertEqual(expected_id, result.record.submission.mod_id)
                self.assertEqual(expected_version, result.record.submission.version.canonical())
                self.assertEqual(expected_sha256, result.record.submission.sha256)

    def test_non_section_siblings_do_not_bypass_missing_trainers_check(self) -> None:
        sibling_cases = (
            (
                "readme",
                self.tree(
                    {
                        "mod.json": ALTERNATE_HUB5_WICK_MOD_JSON,
                        "README.md": b"# Wick\n",
                    }
                ),
                "missing_field",
                "trainers",
            ),
            (
                "unknown-directory",
                self.tree(
                    {
                        "mod.json": ALTERNATE_HUB5_WICK_MOD_JSON,
                        "extra": self.tree({"a.json": b'{"id":"wick:extra/a"}\n'}),
                    }
                ),
                "missing_field",
                "trainers",
            ),
            (
                "non-json-in-section",
                self.tree(
                    {
                        "mod.json": ALTERNATE_HUB5_WICK_MOD_JSON,
                        "moves": self.tree({"notes.txt": b"notes\n"}),
                    }
                ),
                "missing_field",
                "trainers",
            ),
            (
                "dotfile-in-section",
                self.tree(
                    {
                        "mod.json": ALTERNATE_HUB5_WICK_MOD_JSON,
                        "moves": self.tree({".json": b'{"id":"wick:move/hidden"}\n'}),
                    }
                ),
                "missing_field",
                "trainers",
            ),
            (
                "wrong-case-section-directory",
                self.tree(
                    {
                        "mod.json": ALTERNATE_HUB5_WICK_MOD_JSON,
                        "Moves": self.tree({"ember.json": b'{"id":"wick:move/ember"}\n'}),
                    }
                ),
                "missing_field",
                "trainers",
            ),
            (
                "top-level-section-file",
                self.tree(
                    {
                        "mod.json": ALTERNATE_HUB5_WICK_MOD_JSON,
                        "moves": b'{"id":"wick:move/ember"}\n',
                    }
                ),
                "invalid_source",
                "directory",
            ),
        )

        for label, tree_oid, expected_code, expected_token in sibling_cases:
            with self.subTest(case=label):
                origin = ReviewedOrigin(repository=REPOSITORY, commit=self.pin(tree_oid))

                expected, build_errors = build_expected_submission(
                    origin,
                    self.sources,
                    self.wick_author_path,
                )

                self.assertIsNone(expected)
                self.assertIn(expected_code, {error.code for error in build_errors})
                diagnostics = "\n".join(error.format_line() for error in build_errors)
                self.assertIn(expected_token, diagnostics)

    def test_invalid_section_files_and_non_array_trainers_are_rejected_in_multifile_mods(
        self,
    ) -> None:
        depth_five_tree = self.tree({"ember.json": b'{"id":"wick:move/too-deep"}\n'})
        for directory_name in ("d5", "d4", "d3", "d2", "d1"):
            depth_five_tree = self.tree({directory_name: depth_five_tree})

        non_array_moves_doc = json.loads(ALTERNATE_HUB5_WICK_MOD_JSON.decode("utf-8"))
        non_array_moves_doc["moves"] = {}
        non_array_moves_manifest = (json.dumps(non_array_moves_doc) + "\n").encode("utf-8")

        invalid_section_cases = (
            (
                "bad-json-syntax",
                self.tree(
                    {
                        "mod.json": ALTERNATE_HUB5_WICK_MOD_JSON,
                        "moves": self.tree({"ember.json": b"{not-json\n"}),
                    }
                ),
                "moves/ember.json",
            ),
            (
                "empty-section-file",
                self.tree(
                    {
                        "mod.json": ALTERNATE_HUB5_WICK_MOD_JSON,
                        "moves": self.tree({"ember.json": b""}),
                    }
                ),
                "moves/ember.json",
            ),
            (
                "primitive-root",
                self.tree(
                    {
                        "mod.json": ALTERNATE_HUB5_WICK_MOD_JSON,
                        "moves": self.tree({"ember.json": b'"ember"\n'}),
                    }
                ),
                "object or an array",
            ),
            (
                "non-string-schema",
                self.tree(
                    {
                        "mod.json": ALTERNATE_HUB5_WICK_MOD_JSON,
                        "moves": self.tree({"ember.json": b'{"$schema": 42, "id": "wick:move/ember"}\n'}),
                    }
                ),
                "$schema",
            ),
            (
                "excessive-section-depth",
                self.tree(
                    {
                        "mod.json": ALTERNATE_HUB5_WICK_MOD_JSON,
                        "moves": depth_five_tree,
                    }
                ),
                "depth",
            ),
            (
                "non-array-manifest-section",
                self.tree(
                    {
                        "mod.json": non_array_moves_manifest,
                        "moves": self.tree({"ember.json": b'{"id":"wick:move/ember"}\n'}),
                    }
                ),
                "moves",
            ),
        )

        for label, tree_oid, expected_token in invalid_section_cases:
            with self.subTest(invalid_section=label):
                origin = ReviewedOrigin(repository=REPOSITORY, commit=self.pin(tree_oid))

                expected, build_errors = build_expected_submission(
                    origin,
                    self.sources,
                    self.wick_author_path,
                )

                self.assertIsNone(expected)
                self.assertIn("invalid_source", {error.code for error in build_errors})
                diagnostics = "\n".join(error.format_line() for error in build_errors)
                self.assertIn(expected_token, diagnostics)

        non_array_trainers_cases: tuple[tuple[str, object, str, str], ...] = (
            ("moves-object-trainers", {}, "moves", "ember.json"),
            ("moves-string-trainers", "none", "moves", "ember.json"),
            ("trainers-object-trainers", {}, "trainers", "rival.json"),
        )
        for label, bad_trainers, section_name, filename in non_array_trainers_cases:
            with self.subTest(non_array_trainers=label):
                bad_manifest = json.loads(ALTERNATE_HUB5_WICK_MOD_JSON.decode("utf-8"))
                bad_manifest["trainers"] = bad_trainers
                bad_bytes = (json.dumps(bad_manifest) + "\n").encode("utf-8")
                origin = ReviewedOrigin(
                    repository=REPOSITORY,
                    commit=self.pin(
                        self.tree(
                            {
                                "mod.json": bad_bytes,
                                section_name: self.tree({filename: b'{"id":"wick:entry/one"}\n'}),
                            }
                        )
                    ),
                )

                expected, build_errors = build_expected_submission(
                    origin,
                    self.sources,
                    self.wick_author_path,
                )

                self.assertIsNone(expected)
                self.assertIn("invalid_source", {error.code for error in build_errors})
                diagnostics = "\n".join(error.format_line() for error in build_errors)
                self.assertIn("trainers", diagnostics)

    def test_format_1_and_2_require_exact_content_format_feature_and_reject_mismatches(self) -> None:
        for format_version in (1, 2):
            expected_feature = f"content.format.{format_version}"
            with self.subTest(format_version=format_version):
                commit = self.pin(
                    self.tree(
                        {
                            "mod.json": make_mod_document(
                                "lantern",
                                "1.1.0",
                                format_version=format_version,
                                requires=["wick"],
                            )
                        }
                    )
                )
                origin = ReviewedOrigin(repository=REPOSITORY, commit=commit)

                # Claiming content.format.3 on a format 1/2 source must fail.
                rejected_v3 = check_submission(
                    self.lantern_submission_path,
                    self.lantern_author_path,
                    origin,
                    self.sources,
                )
                self.assertFalse(rejected_v3.is_valid)
                self.assertIsNone(rejected_v3.record)
                v3_codes = {error.code for error in rejected_v3.errors}
                self.assertIn("unsupported_required_feature", v3_codes)
                self.assertIn("omitted_required_feature", v3_codes)

                # Omitting content.format.N on a format 1/2 source must fail.
                author_empty = write_json_file(
                    self.root / f"author-empty-v{format_version}.json",
                    {
                        "engine_min": "0.1.0",
                        "requires": [{"id": "wick", "range": ">=1.0.0,<2.0.0"}],
                        "required_features": [],
                    },
                )
                expected_empty, empty_errors = build_expected_submission(
                    origin,
                    self.sources,
                    author_empty,
                )
                self.assertIsNone(expected_empty)
                self.assertIn("omitted_required_feature", {error.code for error in empty_errors})

                # Exact content.format.N derived from the real source format passes.
                author_exact = write_json_file(
                    self.root / f"author-v{format_version}.json",
                    {
                        "engine_min": "0.1.0",
                        "requires": [{"id": "wick", "range": ">=1.0.0,<2.0.0"}],
                        "required_features": [expected_feature],
                    },
                )
                expected, build_errors = build_expected_submission(origin, self.sources, author_exact)
                self.assertEqual((), build_errors)
                assert expected is not None
                self.assertEqual((expected_feature,), expected.required_features)
                claim_exact = write_json_file(
                    self.root / f"claim-v{format_version}.json",
                    expected.to_dict(),
                )

                accepted = check_submission(claim_exact, author_exact, origin, self.sources)
                self.assertTrue(accepted.is_valid, [error.format_line() for error in accepted.errors])

        # Claiming content.format.2 on an actual format 3 source must fail.
        author_wrong_v3 = write_json_file(
            self.root / "author-v2-on-v3.json",
            {
                "engine_min": "0.1.0",
                "requires": [{"id": "wick", "range": ">=1.0.0,<2.0.0"}],
                "required_features": ["content.format.2"],
            },
        )
        rejected_wrong = check_submission(
            self.lantern_submission_path,
            author_wrong_v3,
            self.lantern_origin,
            self.sources,
        )
        self.assertFalse(rejected_wrong.is_valid)
        self.assertIsNone(rejected_wrong.record)
        wrong_codes = {error.code for error in rejected_wrong.errors}
        self.assertIn("omitted_required_feature", wrong_codes)
        self.assertIn("unsupported_required_feature", wrong_codes)

    def test_unsupported_malformed_and_duplicate_requirements_are_rejected(self) -> None:
        cases = (
            (
                "unsupported_feature",
                {
                    "engine_min": "0.1.0",
                    "requires": [{"id": "wick", "range": ">=1.0.0,<2.0.0"}],
                    "required_features": ["content.format.3", "runtime.lua"],
                },
                "unsupported_required_feature",
            ),
            (
                "duplicate_feature",
                {
                    "engine_min": "0.1.0",
                    "requires": [{"id": "wick", "range": ">=1.0.0,<2.0.0"}],
                    "required_features": ["content.format.3", "content.format.3"],
                },
                "duplicate_required_feature",
            ),
            (
                "malformed_feature_trailing_space",
                {
                    "engine_min": "0.1.0",
                    "requires": [{"id": "wick", "range": ">=1.0.0,<2.0.0"}],
                    "required_features": ["content.format.3 "],
                },
                "invalid_required_feature",
            ),
            (
                "nul_in_feature",
                {
                    "engine_min": "0.1.0",
                    "requires": [{"id": "wick", "range": ">=1.0.0,<2.0.0"}],
                    "required_features": ["content.format.3\x00"],
                },
                "invalid_json",
            ),
            (
                "missing_target_range",
                {
                    "engine_min": "0.1.0",
                    "requires": [],
                    "required_features": ["content.format.3"],
                },
                "missing_requirement_range",
            ),
            (
                "invented_target",
                {
                    "engine_min": "0.1.0",
                    "requires": [
                        {"id": "wick", "range": ">=1.0.0,<2.0.0"},
                        {"id": "ghost", "range": ">=1.0.0,<2.0.0"},
                    ],
                    "required_features": ["content.format.3"],
                },
                "invented_requirement",
            ),
            (
                "duplicate_target",
                {
                    "engine_min": "0.1.0",
                    "requires": [
                        {"id": "wick", "range": ">=1.0.0,<2.0.0"},
                        {"id": "wick", "range": ">=1.0.0,<2.0.0"},
                    ],
                    "required_features": ["content.format.3"],
                },
                "duplicate_requirement",
            ),
        )
        for label, author_payload, expected_code in cases:
            with self.subTest(case=label):
                author_path = write_json_file(self.root / f"{label}.json", author_payload)

                result = check_submission(
                    self.lantern_submission_path,
                    author_path,
                    self.lantern_origin,
                    self.sources,
                )

                self.assertFalse(result.is_valid)
                self.assertIsNone(result.record)
                self.assertIn(expected_code, {error.code for error in result.errors})

    def test_missing_independent_author_input_cannot_self_verify(self) -> None:
        result = check_submission(
            self.lantern_submission_path,
            None,
            self.lantern_origin,
            self.sources,
        )

        self.assertFalse(result.is_valid)
        self.assertIsNone(result.record)
        self.assertIn("missing_author_input", {error.code for error in result.errors})

    def test_author_metadata_inside_payload_root_is_rejected(self) -> None:
        author_bytes = self.lantern_author_path.read_bytes()
        nested_lower = self.tree({"hub-submission.json": author_bytes})
        nested_upper = self.tree({"HUB-SUBMISSION.json": author_bytes})
        trees = (
            ("root", self.tree({"mod.json": LANTERN_MOD_JSON, "hub-submission.json": author_bytes})),
            ("root-mixed-case", self.tree({"mod.json": LANTERN_MOD_JSON, "Hub-Submission.JSON": author_bytes})),
            ("nested", self.tree({"mod.json": LANTERN_MOD_JSON, "data": nested_lower})),
            ("nested-upper-case", self.tree({"mod.json": LANTERN_MOD_JSON, "data": nested_upper})),
        )
        for location, tree_oid in trees:
            with self.subTest(location=location):
                origin = ReviewedOrigin(repository=REPOSITORY, commit=self.pin(tree_oid))

                result = check_submission(
                    self.lantern_submission_path,
                    self.lantern_author_path,
                    origin,
                    self.sources,
                )

                self.assertFalse(result.is_valid)
                self.assertIsNone(result.record)
                self.assertIn("forbidden_payload_metadata", {error.code for error in result.errors})

    def test_escaped_nul_and_duplicate_json_keys_fail_closed(self) -> None:
        bad_author_payloads = (
            b'{"engine_min":"0.1.0","engine_min":"0.2.0","requires":[],"required_features":["content.format.3"]}\n',
            b'{"engine_min":"0.1.0","requires":[],"required_features":["content.format.3\\u0000"]}\n',
        )
        for index, raw_payload in enumerate(bad_author_payloads):
            with self.subTest(case=index):
                bad_path = self.root / f"bad-author-{index}.json"
                bad_path.write_bytes(raw_payload)

                result = check_submission(
                    self.lantern_submission_path,
                    bad_path,
                    self.lantern_origin,
                    self.sources,
                )

                self.assertFalse(result.is_valid)
                self.assertIsNone(result.record)
                self.assertIn("invalid_json", {error.code for error in result.errors})

    def test_lost_requirement_narrowed_range_and_engine_mismatch_are_identified(self) -> None:
        cases = (
            ("lost_requirement", {"requires": []}, "lost_requirement", "wick"),
            (
                "extra_requirement",
                {
                    "requires": [
                        {"id": "extra", "range": "=1.0.0"},
                        {"id": "wick", "range": ">=1.0.0,<2.0.0"},
                    ]
                },
                "extra_requirement",
                "extra",
            ),
            (
                "narrowed_range",
                {"requires": [{"id": "wick", "range": "=1.0.0"}]},
                "altered_requirement_range",
                "altered",
            ),
            ("engine_mismatch", {"engine_min": "0.2.0"}, "claim_mismatch", "engine_min"),
        )
        for label, updates, expected_code, expected_token in cases:
            with self.subTest(case=label):
                altered = json.loads(LANTERN_CANONICAL_SUBMISSION)
                altered.update(updates)
                claim_path = write_json_file(self.root / f"altered-{label}.json", altered)

                result = check_submission(
                    claim_path,
                    self.lantern_author_path,
                    self.lantern_origin,
                    self.sources,
                )

                self.assertFalse(result.is_valid)
                self.assertIsNone(result.record)
                self.assertIn(expected_code, {error.code for error in result.errors})
                diagnostics = "\n".join(error.format_line() for error in result.errors)
                self.assertIn(expected_token, diagnostics)

    def test_forbidden_trust_or_origin_field_in_author_input_is_rejected(self) -> None:
        spoofed_author = write_json_file(
            self.root / "spoofed-author.json",
            {
                "engine_min": "0.1.0",
                "requires": [{"id": "wick", "range": ">=1.0.0,<2.0.0"}],
                "required_features": ["content.format.3"],
                "official": True,
            },
        )

        result = check_submission(
            self.lantern_submission_path,
            spoofed_author,
            self.lantern_origin,
            self.sources,
        )

        self.assertFalse(result.is_valid)
        self.assertIsNone(result.record)
        self.assertIn("forbidden_claim_field", {error.code for error in result.errors})

    def test_crlf_edit_and_digest_mismatch_are_rejected(self) -> None:
        crlf_mod_json = LANTERN_MOD_JSON.replace(b"\n", b"\r\n")
        crlf_commit = self.pin(self.tree({"mod.json": crlf_mod_json}))
        crlf_origin = ReviewedOrigin(repository=REPOSITORY, commit=crlf_commit)

        crlf_result = check_submission(
            self.lantern_submission_path,
            self.lantern_author_path,
            crlf_origin,
            self.sources,
        )

        self.assertFalse(crlf_result.is_valid)
        self.assertIsNone(crlf_result.record)
        self.assertIn("digest_mismatch", {error.code for error in crlf_result.errors})
        crlf_diagnostics = "\n".join(error.format_line() for error in crlf_result.errors)
        self.assertIn(LANTERN_CRLF_HASH, crlf_diagnostics)

        tampered = json.loads(LANTERN_CANONICAL_SUBMISSION)
        tampered["sha256"] = WICK_HASH
        tampered_path = write_json_file(self.root / "wrong-digest.json", tampered)

        mismatch_result = check_submission(
            tampered_path,
            self.lantern_author_path,
            self.lantern_origin,
            self.sources,
        )

        self.assertFalse(mismatch_result.is_valid)
        self.assertIsNone(mismatch_result.record)
        self.assertIn("digest_mismatch", {error.code for error in mismatch_result.errors})

    def test_ac03_self_approval_and_origin_spoof_produce_no_approved_entry(self) -> None:
        spoofed_fields: list[tuple[str, object]] = [
            ("official", True),
            ("trusted", True),
            ("approved", True),
            ("repository", REPOSITORY),
            ("commit", self.lantern_commit),
            ("path", "mods/lantern"),
            ("install", {"auto": True}),
            ("display", {"badge": "official"}),
            ("runtime", {"script": "init.lua"}),
        ]
        for field_name, field_value in spoofed_fields:
            with self.subTest(field=field_name):
                spoofed = json.loads(LANTERN_CANONICAL_SUBMISSION)
                spoofed[field_name] = field_value
                claim_path = write_json_file(self.root / f"spoof-{field_name}.json", spoofed)

                without_origin = check_submission(
                    claim_path,
                    self.lantern_author_path,
                    None,
                    {},
                )
                self.assertFalse(without_origin.is_valid)
                self.assertIsNone(without_origin.record)
                without_codes = {error.code for error in without_origin.errors}
                self.assertIn("missing_reviewed_origin", without_codes)
                self.assertIn("forbidden_claim_field", without_codes)

                with_origin = check_submission(
                    claim_path,
                    self.lantern_author_path,
                    self.lantern_origin,
                    self.sources,
                )
                self.assertFalse(with_origin.is_valid)
                self.assertIsNone(with_origin.record)
                self.assertIn("forbidden_claim_field", {error.code for error in with_origin.errors})

    def test_ac03_valid_technical_metadata_without_reviewed_origin_produces_no_entry(self) -> None:
        no_origin = check_submission(
            self.lantern_submission_path,
            self.lantern_author_path,
            None,
            self.sources,
        )
        self.assertFalse(no_origin.is_valid)
        self.assertIsNone(no_origin.record)
        self.assertIn("missing_reviewed_origin", {error.code for error in no_origin.errors})

        unbound_source = check_submission(
            self.lantern_submission_path,
            self.lantern_author_path,
            self.lantern_origin,
            {},
        )
        self.assertFalse(unbound_source.is_valid)
        self.assertIsNone(unbound_source.record)
        self.assertIn("unreviewed_origin", {error.code for error in unbound_source.errors})

    def test_unsorted_requires_or_features_in_generated_claim_are_rejected(self) -> None:
        multi_commit = self.pin(
            self.tree(
                {
                    "mod.json": make_mod_document(
                        "lantern",
                        "1.1.0",
                        requires=["zebra", "alpha"],
                    )
                }
            )
        )
        origin = ReviewedOrigin(repository=REPOSITORY, commit=multi_commit)
        author_path = write_json_file(
            self.root / "multi-author.json",
            {
                "engine_min": "0.1.0",
                "requires": [
                    {"id": "zebra", "range": ">=1.0.0,<2.0.0"},
                    {"id": "alpha", "range": "=1.0.0"},
                ],
                "required_features": ["content.format.3"],
            },
        )
        expected, build_errors = build_expected_submission(origin, self.sources, author_path)
        self.assertEqual((), build_errors)
        assert expected is not None
        self.assertEqual(["alpha", "zebra"], [item.mod_id for item in expected.requires])

        unsorted_claim = expected.to_dict()
        unsorted_claim["requires"] = list(reversed(unsorted_claim["requires"]))
        claim_path = write_json_file(self.root / "unsorted-claim.json", unsorted_claim)

        result = check_submission(claim_path, author_path, origin, self.sources)

        self.assertFalse(result.is_valid)
        self.assertIsNone(result.record)
        self.assertIn("noncanonical_order", {error.code for error in result.errors})

    def test_provisional_sample_rejects_missing_or_incompatible_provider(self) -> None:
        lantern_result = check_submission(
            self.lantern_submission_path,
            self.lantern_author_path,
            self.lantern_origin,
            self.sources,
        )
        assert lantern_result.record is not None

        missing_sample, missing_errors = build_provisional_catalog_sample((lantern_result.record,))

        self.assertIsNone(missing_sample)
        self.assertIn("missing_provider", {error.code for error in missing_errors})

        wick_v2_commit = self.pin(
            self.tree({"mod.json": make_mod_document("wick", "2.0.0", format_version=3)})
        )
        wick_v2_origin = ReviewedOrigin(repository=REPOSITORY, commit=wick_v2_commit)
        wick_v2_expected, build_errors = build_expected_submission(
            wick_v2_origin,
            self.sources,
            self.wick_author_path,
        )
        self.assertEqual((), build_errors)
        assert wick_v2_expected is not None
        wick_v2_claim = write_json_file(self.root / "wick-v2-claim.json", wick_v2_expected.to_dict())
        wick_v2_result = check_submission(
            wick_v2_claim,
            self.wick_author_path,
            wick_v2_origin,
            self.sources,
        )
        self.assertTrue(wick_v2_result.is_valid)
        assert wick_v2_result.record is not None

        incompatible_sample, incompatible_errors = build_provisional_catalog_sample(
            (lantern_result.record, wick_v2_result.record)
        )
        self.assertIsNone(incompatible_sample)
        self.assertIn("missing_provider", {error.code for error in incompatible_errors})

    def test_standalone_script_cli_validates_and_rejects_duplicate_source_bindings(self) -> None:
        script_path = Path(check_submission_module.__file__).resolve()
        output_path = self.root / "standalone" / "validated.json"
        command = [
            sys.executable,
            "-I",
            str(script_path),
            "--submission",
            str(self.lantern_submission_path),
            "--author-input",
            str(self.lantern_author_path),
            "--repository",
            REPOSITORY,
            "--commit",
            self.lantern_commit,
            "--source",
            REPOSITORY,
            str(self.git_dir),
            "--output",
            str(output_path),
        ]

        completed = subprocess.run(command, capture_output=True, check=False)

        self.assertEqual(0, completed.returncode, completed.stderr.decode("utf-8"))
        self.assertTrue(output_path.exists())

        alt_commit = self.pin(self.tree({"mod.json": ALTERNATE_HUB5_LANTERN_MOD_JSON}))
        alt_claim = write_json_file(
            self.root / "standalone" / "alt-lantern.json",
            {
                "format": "gen3-mod-submission",
                "format_version": 1,
                "id": "lantern",
                "version": "1.1.0",
                "engine_min": "0.1.0",
                "requires": [{"id": "wick", "range": ">=1.0.0,<2.0.0"}],
                "required_features": ["content.format.3"],
                "sha256": ALTERNATE_HUB5_LANTERN_HASH,
            },
        )
        alt_output = self.root / "standalone" / "alt-validated.json"
        alt_completed = subprocess.run(
            [
                sys.executable,
                "-I",
                str(script_path),
                "--submission",
                str(alt_claim),
                "--author-input",
                str(self.lantern_author_path),
                "--repository",
                REPOSITORY,
                "--commit",
                alt_commit,
                "--source",
                REPOSITORY,
                str(self.git_dir),
                "--output",
                str(alt_output),
            ],
            capture_output=True,
            check=False,
        )
        self.assertEqual(1, alt_completed.returncode)
        self.assertIn("trainers", alt_completed.stderr.decode("utf-8"))
        self.assertFalse(alt_output.exists())

        duplicate_stderr = io.StringIO()
        with redirect_stderr(duplicate_stderr):
            duplicate_status = main(
                [
                    "--submission",
                    str(self.lantern_submission_path),
                    "--author-input",
                    str(self.lantern_author_path),
                    "--repository",
                    REPOSITORY,
                    "--commit",
                    self.lantern_commit,
                    "--source",
                    REPOSITORY,
                    str(self.git_dir),
                    "--source",
                    REPOSITORY,
                    str(self.git_dir),
                ]
            )
        self.assertEqual(1, duplicate_status)
        self.assertIn("duplicate_source", duplicate_stderr.getvalue())

    def test_cli_writes_validated_record_on_success_and_preserves_existing_output_on_failure(
        self,
    ) -> None:
        output_path = self.root / "out" / "validated.json"
        stderr_buffer = io.StringIO()

        with redirect_stderr(stderr_buffer):
            status = main(
                [
                    "--submission",
                    str(self.lantern_submission_path),
                    "--author-input",
                    str(self.lantern_author_path),
                    "--repository",
                    REPOSITORY,
                    "--commit",
                    self.lantern_commit,
                    "--source",
                    REPOSITORY,
                    str(self.git_dir),
                    "--output",
                    str(output_path),
                ]
            )

        self.assertEqual(0, status, stderr_buffer.getvalue())
        written = json.loads(output_path.read_text(encoding="utf-8"))
        self.assertEqual("gen3-mod-hub-validated-submission", written["format"])
        self.assertEqual("lantern", written["id"])
        self.assertEqual(LANTERN_HASH, written["sha256"])

        previous_bytes = output_path.read_bytes()
        spoofed = json.loads(LANTERN_CANONICAL_SUBMISSION)
        spoofed["official"] = True
        spoofed_path = write_json_file(self.root / "cli-spoof.json", spoofed)

        failed_stderr = io.StringIO()
        with redirect_stderr(failed_stderr):
            failed_status = main(
                [
                    "--submission",
                    str(spoofed_path),
                    "--author-input",
                    str(self.lantern_author_path),
                    "--output",
                    str(output_path),
                ]
            )

        self.assertEqual(1, failed_status)
        self.assertIn("missing_reviewed_origin", failed_stderr.getvalue())
        self.assertIn("forbidden_claim_field", failed_stderr.getvalue())
        self.assertEqual(previous_bytes, output_path.read_bytes())


class LegacyCompatibilityTests(unittest.TestCase):
    def test_ac04_existing_hub_catalog_validates_offline_with_unchanged_legacy_bytes(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        tracked_index = repo_root / "dist" / "index.json"
        tracked_bytes = tracked_index.read_bytes()

        self.assertEqual(LEGACY_INDEX_SIZE, len(tracked_bytes))
        self.assertEqual(LEGACY_INDEX_SHA256, hashlib.sha256(tracked_bytes).hexdigest())

        with tempfile.TemporaryDirectory() as temp_dir:
            rebuilt_index = Path(temp_dir) / "index.json"
            result = build_index(repo_root, rebuilt_index)

            self.assertTrue(result.is_valid, [error.format_line() for error in result.errors])
            self.assertEqual(tracked_bytes, rebuilt_index.read_bytes())

    def test_ac04_synthetic_legacy_pointer_builds_offline_without_author_tools(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = Path(temp_dir)
            write_manifest(repo_root, "legacy-mod.json", make_manifest("legacy-mod"))
            output_path = repo_root / "dist" / "index.json"

            validation = validate_repository(repo_root)
            build_result = build_index(repo_root, output_path)

            self.assertTrue(validation.is_valid)
            self.assertTrue(build_result.is_valid)
            rendered = json.loads(output_path.read_text(encoding="utf-8"))
            self.assertEqual("gen3-mod-hub-index", rendered["format"])
            self.assertEqual(1, rendered["format_version"])
            self.assertEqual(["legacy-mod"], [entry["id"] for entry in rendered["mods"]])


if __name__ == "__main__":
    unittest.main()
