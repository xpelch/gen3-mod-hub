from __future__ import annotations

import hashlib
import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from scripts.build_index import build_index, main as build_index_main, render_v2_index_json
from scripts.validate_hub import main as validate_hub_main, validate_repository

VALID_COMMIT_A = "64610464e21adc7c17c086af2ea8c9a93384fe34"
VALID_COMMIT_B = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
VALID_SHA256_A = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
VALID_SHA256_B = "fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210"

LANTERN_REPO = "https://example.invalid/lantern.git"
LANTERN_COMMIT_100 = "1" * 40
LANTERN_COMMIT_110 = "2" * 40
LANTERN_COMMIT_120 = "3" * 40
LANTERN_SHA256_100 = "a" * 64
LANTERN_SHA256_110 = "b" * 64
LANTERN_SHA256_120 = "c" * 64
EXPECTED_REPO_V1_BYTES_LEN = 11415
EXPECTED_REPO_V1_SHA256 = "7e2f98a440f413b731561517c0bf87f18947b63f196f94a1a5ba43d2c8069eae"

# Explicit test inputs independent of the proposal and comparison history.
LANTERN_ORIGINS = {
    "lantern": {"source_kind": "git", "repository": LANTERN_REPO, "subdir": "mods/lantern"}
}
FROZEN_REPO_ORIGINS = {
    name: {"source_kind": "git", "repository": "https://github.com/xpelch/ember-reborn-mods", "subdir": f"mods/{name}"}
    for name in (
        "deep-wilds",
        "firered-deluxe",
        "frontier-isle",
        "gen4-crossgen-evos",
        "gen4-learnsets",
        "gen4-mechanics",
        "gen4-species",
        "hoenn-135",
        "johto-100",
        "kanto-151",
        "move-relearner",
        "rocket-heist",
        "sinnoh-107",
        "steal-draft",
        "the-prey",
    )
}

FROZEN_SYNTHETIC_V1_BYTES = (
    '{\n'
    '  "format": "gen3-mod-hub-index",\n'
    '  "format_version": 1,\n'
    '  "mods": [\n'
    '    {\n'
    '      "id": "alpha-core",\n'
    '      "version": "1.0.0",\n'
    '      "name": "Mod alpha-core",\n'
    '      "description": "Description for alpha-core.",\n'
    '      "repository": "https://github.com/xpelch/gen3-mods",\n'
    '      "commit": "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678",\n'
    '      "requires": [],\n'
    '      "engine_min": "0.1.0",\n'
    '      "tags": [\n'
    '        "mechanics"\n'
    '      ],\n'
    '      "sha256": "fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210"\n'
    '    },\n'
    '    {\n'
    '      "id": "beta-root",\n'
    '      "version": "1.0.0",\n'
    '      "name": "Mod beta-root",\n'
    '      "description": "Description for beta-root.",\n'
    '      "repository": "https://github.com/xpelch/gen3-mods",\n'
    '      "commit": "64610464e21adc7c17c086af2ea8c9a93384fe34",\n'
    '      "requires": [\n'
    '        "alpha-core"\n'
    '      ],\n'
    '      "engine_min": "0.1.0",\n'
    '      "tags": [\n'
    '        "mechanics"\n'
    '      ],\n'
    '      "sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"\n'
    '    },\n'
    '    {\n'
    '      "id": "zeta-pack",\n'
    '      "version": "1.1.0",\n'
    '      "name": "Mod zeta-pack",\n'
    '      "description": "Description for zeta-pack.",\n'
    '      "repository": "https://github.com/xpelch/gen3-mods",\n'
    '      "commit": "64610464e21adc7c17c086af2ea8c9a93384fe34",\n'
    '      "subdir": "mods/zeta-pack",\n'
    '      "requires": [\n'
    '        "alpha-core",\n'
    '        "beta-root"\n'
    '      ],\n'
    '      "engine_min": "0.1.0",\n'
    '      "tags": [\n'
    '        "mechanics"\n'
    '      ],\n'
    '      "sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"\n'
    '    }\n'
    '  ]\n'
    '}\n'
).encode("utf-8")


def make_active_release(
    version: str = "1.0.0",
    **overrides: object,
) -> dict[str, object]:
    release: dict[str, object] = {
        "version": version,
        "status": "active",
        "repository": LANTERN_REPO,
        "commit": LANTERN_COMMIT_100,
        "subdir": "mods/lantern",
        "requires": [],
        "engine_min": "0.1.0",
        "sha256": LANTERN_SHA256_100,
    }
    release.update(overrides)
    return release


def make_withdrawn_release(
    version: str = "1.0.0",
    sha256: str = LANTERN_SHA256_100,
    reason: str = "upstream_unavailable",
    note: str | None = "Original commit is no longer available; use 1.1.0.",
    superseded_by: str | None = "1.1.0",
) -> dict[str, object]:
    withdrawal: dict[str, object] = {"reason": reason}
    if note is not None:
        withdrawal["note"] = note
    if superseded_by is not None:
        withdrawal["superseded_by"] = superseded_by
    return {
        "version": version,
        "status": "withdrawn",
        "sha256": sha256,
        "withdrawal": withdrawal,
    }


def make_v2_manifest(
    mod_id: str = "lantern",
    releases: list[dict[str, object]] | None = None,
    **overrides: object,
) -> dict[str, object]:
    manifest: dict[str, object] = {
        "schema_version": 2,
        "id": mod_id,
        "name": "Lantern" if mod_id == "lantern" else f"Mod {mod_id}",
        "description": "Synthetic lighting palette fixture for catalog history tests.",
        "authors": ["xpelch"],
        "tags": ["lighting", "synthetic"],
        "releases": releases if releases is not None else [make_active_release()],
    }
    manifest.update(overrides)
    return manifest


def write_json(path: Path, payload: dict[str, object]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, indent=2)
        handle.write("\n")
    return path


def make_manifest(mod_id: str = "gen4-mechanics", **overrides: object) -> dict[str, object]:
    manifest: dict[str, object] = {
        "schema_version": 1,
        "id": mod_id,
        "version": "0.1.0",
        "name": f"Mod {mod_id}",
        "description": f"Description for {mod_id}.",
        "authors": ["xpelch"],
        "repository": "https://github.com/xpelch/gen3-mods",
        "commit": VALID_COMMIT_A,
        "subdir": f"mods/{mod_id}",
        "requires": [],
        "engine_min": "0.1.0",
        "tags": ["mechanics"],
        "sha256": VALID_SHA256_A,
    }
    manifest.update(overrides)
    return manifest


def write_manifest(repo_root: Path, filename: str, payload: dict[str, object]) -> Path:
    mods_dir = repo_root / "mods"
    mods_dir.mkdir(parents=True, exist_ok=True)
    target = mods_dir / filename
    with target.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, indent=2)
    return target


class HubValidationTests(unittest.TestCase):
    def test_valid_stacked_manifests_and_dot_subdir_pass(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = Path(temp_dir)
            write_manifest(
                repo_root,
                "gen4-mechanics.json",
                make_manifest(
                    "gen4-mechanics",
                    subdir=".",
                    requires=[],
                    tags=["mechanics", "gen4"],
                ),
            )
            write_manifest(
                repo_root,
                "gen4-crossgen-evos.json",
                make_manifest(
                    "gen4-crossgen-evos",
                    subdir="mods/gen4-crossgen-evos",
                    commit=VALID_COMMIT_B,
                    sha256=VALID_SHA256_B,
                    requires=["gen4-mechanics"],
                ),
            )

            result = validate_repository(repo_root)

            self.assertTrue(result.is_valid, [error.format_line() for error in result.errors])
            self.assertEqual([manifest.mod_id for manifest in result.manifests], [
                "gen4-crossgen-evos",
                "gen4-mechanics",
            ])

    def test_manifest_without_subdir_passes(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = Path(temp_dir)
            manifest = make_manifest("single-repo-mod")
            manifest.pop("subdir")
            write_manifest(repo_root, "single-repo-mod.json", manifest)

            result = validate_repository(repo_root)

            self.assertTrue(result.is_valid, [error.format_line() for error in result.errors])
            self.assertIsNone(result.manifests[0].subdir)

    def test_subdir_traversal_and_absolute_paths_are_rejected(self) -> None:
        bad_subdirs = [
            "../escape",
            "mods/../escape",
            "/etc/passwd",
            "mods/gen4/",
            "mods\\gen4",
            "C:/mods/gen4",
            "",
            "mods//gen4",
            "./mods/gen4",
        ]
        for bad_subdir in bad_subdirs:
            with self.subTest(subdir=bad_subdir):
                with tempfile.TemporaryDirectory() as temp_dir:
                    repo_root = Path(temp_dir)
                    write_manifest(
                        repo_root,
                        "bad-subdir.json",
                        make_manifest("bad-subdir", subdir=bad_subdir),
                    )

                    result = validate_repository(repo_root)

                    self.assertFalse(result.is_valid)
                    self.assertIn("invalid_subdir", {error.code for error in result.errors})

    def test_unpinned_commits_are_rejected(self) -> None:
        bad_commits = [
            "main",
            "refs/heads/main",
            "v1.0.0",
            "64610464e",
            VALID_COMMIT_A.upper(),
            "z" * 40,
        ]
        for bad_commit in bad_commits:
            with self.subTest(commit=bad_commit):
                with tempfile.TemporaryDirectory() as temp_dir:
                    repo_root = Path(temp_dir)
                    write_manifest(
                        repo_root,
                        "unpinned-mod.json",
                        make_manifest("unpinned-mod", commit=bad_commit),
                    )

                    result = validate_repository(repo_root)

                    self.assertFalse(result.is_valid)
                    self.assertIn("unpinned_commit", {error.code for error in result.errors})

    def test_invalid_sha256_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = Path(temp_dir)
            write_manifest(
                repo_root,
                "bad-digest.json",
                make_manifest("bad-digest", sha256="deadbeef"),
            )

            result = validate_repository(repo_root)

            self.assertFalse(result.is_valid)
            self.assertIn("invalid_sha256", {error.code for error in result.errors})

    def test_filename_mismatch_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = Path(temp_dir)
            write_manifest(
                repo_root,
                "wrong-name.json",
                make_manifest("actual-mod"),
            )

            result = validate_repository(repo_root)

            self.assertFalse(result.is_valid)
            self.assertIn("filename_mismatch", {error.code for error in result.errors})

    def test_dangling_requires_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = Path(temp_dir)
            write_manifest(
                repo_root,
                "firered-deluxe.json",
                make_manifest("firered-deluxe", requires=["missing-base"]),
            )

            result = validate_repository(repo_root)

            self.assertFalse(result.is_valid)
            self.assertIn("dangling_dependency", {error.code for error in result.errors})

    def test_dependency_cycle_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = Path(temp_dir)
            write_manifest(
                repo_root,
                "mod-alpha.json",
                make_manifest("mod-alpha", requires=["mod-beta"]),
            )
            write_manifest(
                repo_root,
                "mod-beta.json",
                make_manifest("mod-beta", requires=["mod-gamma"]),
            )
            write_manifest(
                repo_root,
                "mod-gamma.json",
                make_manifest("mod-gamma", requires=["mod-alpha"]),
            )

            result = validate_repository(repo_root)

            self.assertFalse(result.is_valid)
            self.assertIn("dependency_cycle", {error.code for error in result.errors})

    def test_self_dependency_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = Path(temp_dir)
            write_manifest(
                repo_root,
                "loop-mod.json",
                make_manifest("loop-mod", requires=["loop-mod"]),
            )

            result = validate_repository(repo_root)

            self.assertFalse(result.is_valid)
            self.assertIn("self_dependency", {error.code for error in result.errors})

    def test_binary_and_rom_assets_in_repo_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = Path(temp_dir)
            (repo_root / "mods").mkdir()
            (repo_root / "sprites").mkdir()
            (repo_root / "sprites" / "pikachu.png").write_bytes(b"\x89PNG")
            (repo_root / "firered.gba").write_bytes(b"ROM")

            result = validate_repository(repo_root)

            self.assertFalse(result.is_valid)
            forbidden = [error for error in result.errors if error.code == "forbidden_asset"]
            self.assertEqual(len(forbidden), 2)

    def test_build_index_is_deterministic_and_sorted(self) -> None:
        with tempfile.TemporaryDirectory() as temp_a, tempfile.TemporaryDirectory() as temp_b:
            root_a = Path(temp_a)
            root_b = Path(temp_b)

            manifest_z = make_manifest(
                "zeta-pack",
                **{"$schema": "../schemas/hub-mod.v1.schema.json"},
                requires=["alpha-core"],
            )
            manifest_a = make_manifest("alpha-core", commit=VALID_COMMIT_B, sha256=VALID_SHA256_B)

            write_manifest(root_a, "zeta-pack.json", manifest_z)
            write_manifest(root_a, "alpha-core.json", manifest_a)

            write_manifest(root_b, "alpha-core.json", manifest_a)
            write_manifest(root_b, "zeta-pack.json", manifest_z)

            output_a = root_a / "dist" / "index.json"
            output_b = root_b / "dist" / "index.json"

            result_a = build_index(root_a, output_a)
            result_b = build_index(root_b, output_b)

            self.assertTrue(result_a.is_valid)
            self.assertTrue(result_b.is_valid)

            bytes_a = output_a.read_bytes()
            bytes_b = output_b.read_bytes()
            self.assertEqual(bytes_a, bytes_b)

            index_data = json.loads(bytes_a.decode("utf-8"))
            self.assertEqual(index_data["format"], "gen3-mod-hub-index")
            self.assertEqual(index_data["format_version"], 1)
            self.assertEqual([entry["id"] for entry in index_data["mods"]], [
                "alpha-core",
                "zeta-pack",
            ])
            self.assertNotIn("$schema", index_data["mods"][1])
            self.assertNotIn("schema_version", index_data["mods"][1])
            self.assertNotIn("authors", index_data["mods"][1])

    def test_schema_file_matches_required_fields(self) -> None:
        schema_path = Path(__file__).resolve().parent.parent / "schemas" / "hub-mod.v1.schema.json"
        with schema_path.open("r", encoding="utf-8") as handle:
            schema = json.load(handle)

        self.assertEqual(schema["properties"]["schema_version"]["const"], 1)
        self.assertIn("subdir", schema["properties"])
        self.assertNotIn("subdir", schema["required"])
        self.assertIn("commit", schema["required"])
        self.assertIn("sha256", schema["required"])

    def test_v2_schema_file_matches_history_and_tombstone_contract(self) -> None:
        schema_path = Path(__file__).resolve().parent.parent / "schemas" / "hub-mod.v2.schema.json"
        with schema_path.open("r", encoding="utf-8") as handle:
            schema = json.load(handle)

        self.assertEqual(schema["properties"]["schema_version"]["const"], 2)
        self.assertIn("releases", schema["required"])
        defs = schema["$defs"]
        self.assertEqual(defs["canonicalVersion"]["maxLength"], 32)
        self.assertEqual(defs["activeRelease"]["properties"]["status"]["const"], "active")
        self.assertEqual(defs["withdrawnRelease"]["properties"]["status"]["const"], "withdrawn")
        for forbidden_locator in ("repository", "commit", "subdir", "requires", "engine_min"):
            self.assertNotIn(forbidden_locator, defs["withdrawnRelease"]["properties"])


class ReleaseHistoryAcceptanceTests(unittest.TestCase):
    def _build_lantern_v1_baseline(self, baseline_path: Path) -> Path:
        payload: dict[str, object] = {
            "format": "gen3-mod-hub-index",
            "format_version": 1,
            "mods": [
                {
                    "id": "lantern",
                    "version": "1.0.0",
                    "name": "Lantern",
                    "description": "Synthetic lighting palette fixture for catalog history tests.",
                    "repository": LANTERN_REPO,
                    "commit": LANTERN_COMMIT_100,
                    "subdir": "mods/lantern",
                    "requires": [],
                    "engine_min": "0.1.0",
                    "tags": ["lighting", "synthetic"],
                    "sha256": LANTERN_SHA256_100,
                }
            ],
        }
        return write_json(baseline_path, payload)

    def _build_lantern_v2_baseline(self, baseline_path: Path) -> Path:
        payload: dict[str, object] = {
            "format": "gen3-mod-hub-index",
            "format_version": 2,
            "mods": [
                {
                    "id": "lantern",
                    "name": "Lantern",
                    "description": "Synthetic lighting palette fixture for catalog history tests.",
                    "tags": ["lighting", "synthetic"],
                    "releases": [
                        make_active_release("1.0.0"),
                        make_active_release(
                            "1.1.0",
                            commit=LANTERN_COMMIT_110,
                            sha256=LANTERN_SHA256_110,
                        ),
                    ],
                }
            ],
        }
        return write_json(baseline_path, payload)

    def test_ac01_append_lantern_release_is_byte_identical_across_shuffled_inputs(self) -> None:
        release_100 = make_active_release("1.0.0")
        release_110 = make_active_release(
            "1.1.0",
            commit=LANTERN_COMMIT_110,
            sha256=LANTERN_SHA256_110,
        )
        companion = make_manifest(
            "companion-core",
            version="1.0.0",
            commit=VALID_COMMIT_B,
            sha256=VALID_SHA256_B,
            requires=["lantern"],
        )

        with tempfile.TemporaryDirectory() as outer_dir:
            outer = Path(outer_dir)
            baseline = self._build_lantern_v1_baseline(outer / "accepted" / "baseline.json")
            root_a = outer / "cand-a"
            root_b = outer / "cand-b"

            write_manifest(
                root_a,
                "lantern.json",
                make_v2_manifest("lantern", [release_100, release_110]),
            )
            write_manifest(root_a, "companion-core.json", companion)

            write_manifest(root_b, "companion-core.json", companion)
            write_manifest(
                root_b,
                "lantern.json",
                make_v2_manifest("lantern", [release_110, release_100]),
            )

            v1_a, v2_a = outer / "out-a" / "index.json", outer / "out-a" / "index.v2.json"
            v1_b, v2_b = outer / "out-b" / "index.json", outer / "out-b" / "index.v2.json"

            approved_origins = {
                "lantern": {
                    "source_kind": "git",
                    "repository": LANTERN_REPO,
                    "subdir": "mods/lantern",
                },
                "companion-core": {
                    "source_kind": "git",
                    "repository": "https://github.com/xpelch/gen3-mods",
                    "subdir": "mods/companion-core",
                },
            }
            result_a = build_index(
                root_a,
                v1_a,
                v2_output_path=v2_a,
                baseline_path=baseline,
                approved_origins=approved_origins,
            )
            result_b = build_index(
                root_b,
                v1_b,
                v2_output_path=v2_b,
                baseline_path=baseline,
                approved_origins=approved_origins,
            )

            self.assertTrue(result_a.is_valid, [error.format_line() for error in result_a.errors])
            self.assertTrue(result_b.is_valid, [error.format_line() for error in result_b.errors])
            self.assertEqual(v1_a.read_bytes(), v1_b.read_bytes())
            self.assertEqual(v2_a.read_bytes(), v2_b.read_bytes())
            self.assertNotIn(b"\r", v1_a.read_bytes())
            self.assertNotIn(b"\r", v2_a.read_bytes())

            v2_data = json.loads(v2_a.read_text(encoding="utf-8"))
            self.assertEqual(v2_data["format"], "gen3-mod-hub-index")
            self.assertEqual(v2_data["format_version"], 2)
            lantern_entry = next(entry for entry in v2_data["mods"] if entry["id"] == "lantern")
            self.assertEqual([release["version"] for release in lantern_entry["releases"]], ["1.0.0", "1.1.0"])
            self.assertEqual(lantern_entry["releases"][0]["commit"], LANTERN_COMMIT_100)
            self.assertEqual(lantern_entry["releases"][0]["sha256"], LANTERN_SHA256_100)
            self.assertEqual(lantern_entry["releases"][1]["commit"], LANTERN_COMMIT_110)
            self.assertEqual(lantern_entry["releases"][1]["sha256"], LANTERN_SHA256_110)

            v1_data = json.loads(v1_a.read_text(encoding="utf-8"))
            v1_lantern = next(entry for entry in v1_data["mods"] if entry["id"] == "lantern")
            self.assertEqual(v1_lantern["version"], "1.1.0")
            self.assertEqual(v1_lantern["sha256"], LANTERN_SHA256_110)

    def test_ac02_rejects_digest_rewrite_and_preserves_existing_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as outer_dir:
            outer = Path(outer_dir)
            baseline = self._build_lantern_v1_baseline(outer / "accepted" / "baseline.json")
            candidate = outer / "candidate"
            write_manifest(
                candidate,
                "lantern.json",
                make_v2_manifest(
                    "lantern",
                    [
                        make_active_release("1.0.0", sha256=LANTERN_SHA256_120),
                        make_active_release(
                            "1.1.0",
                            commit=LANTERN_COMMIT_110,
                            sha256=LANTERN_SHA256_110,
                        ),
                    ],
                ),
            )
            v1_out = outer / "out" / "index.json"
            v2_out = outer / "out" / "index.v2.json"
            v1_out.parent.mkdir(parents=True, exist_ok=True)
            v1_out.write_bytes(b"prior-v1\n")
            v2_out.write_bytes(b"prior-v2\n")

            result = build_index(candidate, v1_out, v2_output_path=v2_out, baseline_path=baseline)

            self.assertFalse(result.is_valid)
            rewrite_errors = [error for error in result.errors if error.code == "rewritten_history"]
            self.assertEqual(len(rewrite_errors), 1)
            self.assertIn("lantern@1.0.0", rewrite_errors[0].message)
            self.assertIn("sha256", rewrite_errors[0].message)
            self.assertEqual(v1_out.read_bytes(), b"prior-v1\n")
            self.assertEqual(v2_out.read_bytes(), b"prior-v2\n")

    def test_ac02_rejects_frozen_technical_field_rewrite_with_same_sha256(self) -> None:
        cases = [
            ("commit", {"commit": LANTERN_COMMIT_120}),
            ("repository", {"repository": "https://example.invalid/other-lantern.git"}),
            ("subdir", {"subdir": "mods/renamed-lantern"}),
            ("engine_min", {"engine_min": "0.2.0"}),
            ("requires", {"requires": ["base-lib"]}),
        ]
        for field_name, override in cases:
            with self.subTest(field=field_name):
                with tempfile.TemporaryDirectory() as outer_dir:
                    outer = Path(outer_dir)
                    baseline = self._build_lantern_v1_baseline(outer / "accepted" / "baseline.json")
                    candidate = outer / "candidate"
                    write_manifest(
                        candidate,
                        "base-lib.json",
                        make_manifest("base-lib", version="1.0.0"),
                    )
                    write_manifest(
                        candidate,
                        "lantern.json",
                        make_v2_manifest("lantern", [make_active_release("1.0.0", **override)]),
                    )

                    result = validate_repository(candidate, baseline_path=baseline)

                    self.assertFalse(result.is_valid)
                    rewrite_errors = [
                        error for error in result.errors if error.code == "rewritten_history"
                    ]
                    self.assertTrue(rewrite_errors, [error.format_line() for error in result.errors])
                    self.assertIn("lantern@1.0.0", rewrite_errors[0].message)

    def test_ac02_rejects_duplicate_version_claim_within_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as outer_dir:
            outer = Path(outer_dir)
            candidate = outer / "candidate"
            write_manifest(
                candidate,
                "lantern.json",
                make_v2_manifest(
                    "lantern",
                    [
                        make_active_release("1.0.0"),
                        make_active_release(
                            "1.0.0",
                            commit=LANTERN_COMMIT_110,
                            sha256=LANTERN_SHA256_110,
                        ),
                    ],
                ),
            )
            v1_out = outer / "out" / "index.json"
            v2_out = outer / "out" / "index.v2.json"

            result = build_index(candidate, v1_out, v2_output_path=v2_out)

            self.assertFalse(result.is_valid)
            dup_errors = [error for error in result.errors if error.code == "duplicate_version"]
            self.assertEqual(len(dup_errors), 1)
            self.assertIn("lantern", dup_errors[0].message)
            self.assertIn("1.0.0", dup_errors[0].message)
            self.assertFalse(v1_out.exists())
            self.assertFalse(v2_out.exists())

    def test_ac03_rejects_omitted_accepted_release_and_omitted_mod(self) -> None:
        with tempfile.TemporaryDirectory() as outer_dir:
            outer = Path(outer_dir)
            baseline = self._build_lantern_v2_baseline(outer / "accepted" / "baseline.json")

            cand_missing_ver = outer / "cand-missing-ver"
            write_manifest(
                cand_missing_ver,
                "lantern.json",
                make_v2_manifest(
                    "lantern",
                    [
                        make_active_release(
                            "1.1.0",
                            commit=LANTERN_COMMIT_110,
                            sha256=LANTERN_SHA256_110,
                        )
                    ],
                ),
            )
            res_ver = validate_repository(cand_missing_ver, baseline_path=baseline)
            self.assertFalse(res_ver.is_valid)
            missing_ver = [error for error in res_ver.errors if error.code == "missing_history"]
            self.assertEqual(len(missing_ver), 1)
            self.assertIn("lantern@1.0.0", missing_ver[0].message)

            # Even with --allow-withdrawal, omitting the release instead of keeping a tombstone fails.
            res_hard_delete = validate_repository(
                cand_missing_ver,
                baseline_path=baseline,
                allowed_withdrawals=("lantern@1.0.0",),
            )
            self.assertFalse(res_hard_delete.is_valid)
            self.assertIn("missing_history", {error.code for error in res_hard_delete.errors})

            cand_missing_mod = outer / "cand-missing-mod"
            (cand_missing_mod / "mods").mkdir(parents=True)
            res_mod = validate_repository(cand_missing_mod, baseline_path=baseline)
            self.assertFalse(res_mod.is_valid)
            missing_ids = [error.message for error in res_mod.errors if error.code == "missing_history"]
            self.assertTrue(any("lantern@1.0.0" in message for message in missing_ids))
            self.assertTrue(any("lantern@1.1.0" in message for message in missing_ids))

    def test_lantern_authorized_withdrawal_tombstone_and_subsequent_continuity(self) -> None:
        with tempfile.TemporaryDirectory() as outer_dir:
            outer = Path(outer_dir)
            baseline = self._build_lantern_v2_baseline(outer / "accepted" / "baseline.v2.json")
            candidate = outer / "candidate"
            write_manifest(
                candidate,
                "lantern.json",
                make_v2_manifest(
                    "lantern",
                    [
                        make_withdrawn_release("1.0.0"),
                        make_active_release(
                            "1.1.0",
                            commit=LANTERN_COMMIT_110,
                            sha256=LANTERN_SHA256_110,
                        ),
                    ],
                ),
            )

            # Without explicit maintainer authorization, withdrawal is rejected.
            unauthorized = validate_repository(candidate, baseline_path=baseline, approved_origins=LANTERN_ORIGINS)
            self.assertFalse(unauthorized.is_valid)
            unauth_errors = [error for error in unauthorized.errors if error.code == "unauthorized_withdrawal"]
            self.assertEqual(len(unauth_errors), 1)
            self.assertIn("lantern@1.0.0", unauth_errors[0].message)

            # With explicit authorization, Option 2A-ii tombstone succeeds.
            v1_out = outer / "out" / "index.json"
            v2_out = outer / "out" / "index.v2.json"
            authorized = build_index(
                candidate,
                v1_out,
                v2_output_path=v2_out,
                baseline_path=baseline,
                approved_origins=LANTERN_ORIGINS,
                allowed_withdrawals=("lantern@1.0.0",),
            )
            self.assertTrue(authorized.is_valid, [error.format_line() for error in authorized.errors])

            v2_data = json.loads(v2_out.read_text(encoding="utf-8"))
            releases = v2_data["mods"][0]["releases"]
            self.assertEqual([release["version"] for release in releases], ["1.0.0", "1.1.0"])
            tombstone = releases[0]
            self.assertEqual(tombstone["status"], "withdrawn")
            self.assertEqual(tombstone["sha256"], LANTERN_SHA256_100)
            self.assertEqual(
                tombstone["withdrawal"],
                {
                    "reason": "upstream_unavailable",
                    "note": "Original commit is no longer available; use 1.1.0.",
                    "superseded_by": "1.1.0",
                },
            )
            for forbidden in ("repository", "commit", "subdir", "requires", "engine_min"):
                self.assertNotIn(forbidden, tombstone)

            v1_data = json.loads(v1_out.read_text(encoding="utf-8"))
            self.assertEqual(len(v1_data["mods"]), 1)
            self.assertEqual(v1_data["mods"][0]["id"], "lantern")
            self.assertEqual(v1_data["mods"][0]["version"], "1.1.0")
            self.assertEqual(v1_data["mods"][0]["sha256"], LANTERN_SHA256_110)

            # Subsequent build against the accepted v2 baseline with tombstone needs no re-authorization.
            followup_baseline = outer / "accepted" / "after-withdrawal.v2.json"
            followup_baseline.write_bytes(v2_out.read_bytes())
            followup = validate_repository(candidate, baseline_path=followup_baseline, approved_origins=LANTERN_ORIGINS)
            self.assertTrue(followup.is_valid, [error.format_line() for error in followup.errors])

            # Reactivating the withdrawn tombstone is rejected.
            reactivated = outer / "reactivated"
            write_manifest(
                reactivated,
                "lantern.json",
                make_v2_manifest(
                    "lantern",
                    [
                        make_active_release("1.0.0"),
                        make_active_release(
                            "1.1.0",
                            commit=LANTERN_COMMIT_110,
                            sha256=LANTERN_SHA256_110,
                        ),
                    ],
                ),
            )
            res_react = validate_repository(reactivated, baseline_path=followup_baseline, approved_origins=LANTERN_ORIGINS)
            self.assertFalse(res_react.is_valid)
            self.assertIn("withdrawn_reactivation", {error.code for error in res_react.errors})

    def test_withdrawn_tombstone_rejects_live_locators(self) -> None:
        with tempfile.TemporaryDirectory() as outer_dir:
            candidate = Path(outer_dir) / "candidate"
            bad_tombstone = make_withdrawn_release("1.0.0")
            bad_tombstone["repository"] = LANTERN_REPO
            bad_tombstone["commit"] = LANTERN_COMMIT_100
            write_manifest(
                candidate,
                "lantern.json",
                make_v2_manifest(
                    "lantern",
                    [
                        bad_tombstone,
                        make_active_release(
                            "1.1.0",
                            commit=LANTERN_COMMIT_110,
                            sha256=LANTERN_SHA256_110,
                        ),
                    ],
                ),
            )

            result = validate_repository(candidate)

            self.assertFalse(result.is_valid)
            self.assertIn("withdrawn_live_locator", {error.code for error in result.errors})

    def test_all_releases_withdrawn_omits_from_v1_and_guards_dependents(self) -> None:
        with tempfile.TemporaryDirectory() as outer_dir:
            outer = Path(outer_dir)
            cand_only_lantern = outer / "only-lantern"
            write_manifest(
                cand_only_lantern,
                "lantern.json",
                make_v2_manifest(
                    "lantern",
                    [
                        make_withdrawn_release("1.0.0", superseded_by="1.1.0"),
                        make_withdrawn_release(
                            "1.1.0",
                            sha256=LANTERN_SHA256_110,
                            note="Superseded release also recalled.",
                            superseded_by=None,
                        ),
                    ],
                ),
            )
            approved_origins = {
                "lantern": {
                    "source_kind": "git",
                    "repository": LANTERN_REPO,
                    "subdir": "mods/lantern",
                },
                "app": {
                    "source_kind": "git",
                    "repository": LANTERN_REPO,
                    "subdir": "mods/lantern",
                },
            }
            v1_out = outer / "out" / "index.json"
            v2_out = outer / "out" / "index.v2.json"
            res_ok = build_index(
                cand_only_lantern,
                v1_out,
                v2_output_path=v2_out,
                approved_origins=approved_origins,
            )
            self.assertTrue(res_ok.is_valid, [error.format_line() for error in res_ok.errors])
            self.assertEqual(json.loads(v1_out.read_text(encoding="utf-8"))["mods"], [])
            v2_mods = json.loads(v2_out.read_text(encoding="utf-8"))["mods"]
            self.assertEqual(len(v2_mods), 1)
            self.assertEqual([release["version"] for release in v2_mods[0]["releases"]], ["1.0.0", "1.1.0"])

            # Active dependent with no fallback fails closed.
            write_manifest(
                cand_only_lantern,
                "app.json",
                make_manifest("app", version="1.0.0", requires=["lantern"]),
            )
            res_dangling = validate_repository(
                cand_only_lantern,
                approved_origins=approved_origins,
            )
            self.assertFalse(res_dangling.is_valid)
            self.assertIn("dangling_dependency", {error.code for error in res_dangling.errors})

            # Dependent with a compatible older release falls back cleanly to 1.0.0 in v1.
            write_manifest(
                cand_only_lantern,
                "app.json",
                make_v2_manifest(
                    "app",
                    [
                        make_active_release("1.0.0", requires=[]),
                        make_active_release(
                            "2.0.0",
                            commit=LANTERN_COMMIT_110,
                            sha256=LANTERN_SHA256_110,
                            requires=["lantern"],
                        ),
                    ],
                ),
            )
            res_fallback = validate_repository(
                cand_only_lantern,
                approved_origins=approved_origins,
            )
            self.assertTrue(res_fallback.is_valid, [error.format_line() for error in res_fallback.errors])
            self.assertEqual(
                [(manifest.mod_id, manifest.version) for manifest in res_fallback.manifests],
                [("app", "1.0.0")],
            )

    def test_ac04_frozen_synthetic_v1_byte_equivalence_across_shuffled_inputs(self) -> None:
        alpha = make_manifest(
            "alpha-core",
            version="1.0.0",
            commit=VALID_COMMIT_B,
            sha256=VALID_SHA256_B,
            requires=[],
        )
        alpha.pop("subdir")
        beta = make_manifest(
            "beta-root",
            version="1.0.0",
            subdir=".",
            requires=["alpha-core"],
        )
        zeta = make_manifest(
            "zeta-pack",
            version="1.1.0",
            **{"$schema": "../schemas/hub-mod.v1.schema.json"},
            subdir="mods/zeta-pack",
            requires=["alpha-core", "beta-root"],
        )

        with tempfile.TemporaryDirectory() as outer_dir:
            outer = Path(outer_dir)
            root_a, root_b = outer / "a", outer / "b"
            for name, payload in [("zeta-pack.json", zeta), ("beta-root.json", beta), ("alpha-core.json", alpha)]:
                write_manifest(root_a, name, payload)
            for name, payload in [("alpha-core.json", alpha), ("beta-root.json", beta), ("zeta-pack.json", zeta)]:
                write_manifest(root_b, name, payload)

            external_baseline = outer / "trusted" / "frozen-v1.json"
            external_baseline.parent.mkdir(parents=True, exist_ok=True)
            external_baseline.write_bytes(FROZEN_SYNTHETIC_V1_BYTES)

            v1_a, v2_a = outer / "out-a" / "index.json", outer / "out-a" / "index.v2.json"
            v1_b, v2_b = outer / "out-b" / "index.json", outer / "out-b" / "index.v2.json"

            origins = {
                name: {"source_kind": "git", "repository": "https://github.com/xpelch/gen3-mods"}
                for name in ("alpha-core", "beta-root", "zeta-pack")
            }
            origins["zeta-pack"]["subdir"] = "mods/zeta-pack"
            res_a = build_index(
                root_a,
                v1_a,
                v2_output_path=v2_a,
                baseline_path=external_baseline,
                approved_origins=origins,
            )
            res_b = build_index(
                root_b,
                v1_b,
                v2_output_path=v2_b,
                baseline_path=external_baseline,
                approved_origins=origins,
            )

            self.assertTrue(res_a.is_valid, [error.format_line() for error in res_a.errors])
            self.assertTrue(res_b.is_valid, [error.format_line() for error in res_b.errors])
            self.assertEqual(v1_a.read_bytes(), FROZEN_SYNTHETIC_V1_BYTES)
            self.assertEqual(v1_b.read_bytes(), FROZEN_SYNTHETIC_V1_BYTES)
            self.assertEqual(v2_a.read_bytes(), v2_b.read_bytes())

    def test_ac04_real_repo_manifests_reproduce_exact_frozen_v1_bytes_and_build_v2(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        frozen_v1_path = repo_root / "dist" / "index.json"
        frozen_bytes = frozen_v1_path.read_bytes().replace(b"\r\n", b"\n")
        self.assertEqual(len(frozen_bytes), EXPECTED_REPO_V1_BYTES_LEN)
        self.assertEqual(hashlib.sha256(frozen_bytes).hexdigest(), EXPECTED_REPO_V1_SHA256)

        with tempfile.TemporaryDirectory() as outer_dir:
            outer = Path(outer_dir)
            external_baseline = outer / "trusted-baseline-v1.json"
            external_baseline.write_bytes(frozen_bytes)
            v1_output = outer / "index.json"
            v2_output = outer / "index.v2.json"

            result = build_index(
                repo_root,
                v1_output,
                v2_output_path=v2_output,
                baseline_path=external_baseline,
                approved_origins=FROZEN_REPO_ORIGINS,
            )

            self.assertTrue(result.is_valid, [error.format_line() for error in result.errors])
            built_v1 = v1_output.read_bytes()
            self.assertNotIn(b"\r", built_v1)
            self.assertEqual(built_v1, frozen_bytes)
            self.assertEqual(len(built_v1), EXPECTED_REPO_V1_BYTES_LEN)
            self.assertEqual(hashlib.sha256(built_v1).hexdigest(), EXPECTED_REPO_V1_SHA256)

            v2_data = json.loads(v2_output.read_text(encoding="utf-8"))
            self.assertEqual(v2_data["format_version"], 2)
            self.assertEqual(
                [
                    (mod_entry["id"], [release["version"] for release in mod_entry["releases"]])
                    for mod_entry in v2_data["mods"]
                ],
                [
                    ("deep-wilds", ["0.1.0"]),
                    ("firered-deluxe", ["1.4.0"]),
                    ("frontier-isle", ["0.1.0"]),
                    ("gen4-crossgen-evos", ["1.4.0"]),
                    ("gen4-learnsets", ["1.0.0"]),
                    ("gen4-mechanics", ["1.2.0"]),
                    ("gen4-species", ["1.0.0"]),
                    ("hoenn-135", ["1.0.0"]),
                    ("johto-100", ["1.0.0"]),
                    ("kanto-151", ["1.0.0"]),
                    ("move-relearner", ["1.0.0"]),
                    ("rocket-heist", ["0.1.0"]),
                    ("sinnoh-107", ["1.0.0"]),
                    ("steal-draft", ["0.1.0"]),
                    ("the-prey", ["0.1.0"]),
                ],
            )
            self.assertEqual(
                v2_output.read_text(encoding="utf-8"),
                render_v2_index_json(result.history),
            )

    def test_external_baseline_guardrail_rejects_baseline_inside_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as outer_dir:
            candidate = Path(outer_dir) / "candidate"
            write_manifest(candidate, "lantern.json", make_v2_manifest("lantern"))
            inside_baseline = self._build_lantern_v1_baseline(candidate / "dist" / "index.json")

            result = validate_repository(candidate, baseline_path=inside_baseline)

            self.assertFalse(result.is_valid)
            self.assertIn("baseline_inside_candidate", {error.code for error in result.errors})

    def test_v2_output_cannot_overwrite_legacy_v1_output(self) -> None:
        with tempfile.TemporaryDirectory() as outer_dir:
            outer = Path(outer_dir)
            candidate = outer / "candidate"
            write_manifest(candidate, "lantern.json", make_v2_manifest("lantern"))
            shared_output = outer / "out" / "index.json"

            result = build_index(candidate, shared_output, v2_output_path=shared_output)

            self.assertFalse(result.is_valid)
            self.assertIn("v2_output_matches_v1", {error.code for error in result.errors})
            self.assertFalse(shared_output.exists())

    def test_cli_validate_and_build_with_external_baseline_and_withdrawal(self) -> None:
        with tempfile.TemporaryDirectory() as outer_dir:
            outer = Path(outer_dir)
            baseline = self._build_lantern_v2_baseline(outer / "trusted" / "baseline.v2.json")
            candidate = outer / "candidate"
            write_manifest(
                candidate,
                "lantern.json",
                make_v2_manifest(
                    "lantern",
                    [
                        make_withdrawn_release("1.0.0"),
                        make_active_release(
                            "1.1.0",
                            commit=LANTERN_COMMIT_110,
                            sha256=LANTERN_SHA256_110,
                        ),
                    ],
                ),
            )
            v1_out = outer / "out" / "index.json"
            v2_out = outer / "out" / "index.v2.json"

            origins = write_json(outer / "origins.json", LANTERN_ORIGINS)
            stderr_fail = io.StringIO()
            with redirect_stderr(stderr_fail):
                fail_code = validate_hub_main(
                    ["--repo-root", str(candidate), "--baseline", str(baseline), "--approved-origins", str(origins)]
                )
            self.assertEqual(fail_code, 1)
            self.assertIn("unauthorized_withdrawal", stderr_fail.getvalue())

            stdout_ok = io.StringIO()
            with redirect_stdout(stdout_ok):
                ok_code = build_index_main(
                    [
                        "--repo-root",
                        str(candidate),
                        "--baseline",
                        str(baseline),
                        "--approved-origins",
                        str(origins),
                        "--allow-withdrawal",
                        "lantern@1.0.0",
                        "--output",
                        str(v1_out),
                        "--v2-output",
                        str(v2_out),
                    ]
                )
            self.assertEqual(ok_code, 0)
            self.assertTrue(v1_out.is_file())
            self.assertTrue(v2_out.is_file())



class JointHistoryOriginProjectionTests(unittest.TestCase):
    def _write_origins(
        self,
        origins_path: Path,
        origins: dict[str, dict[str, object]],
    ) -> Path:
        return write_json(origins_path, origins)

    def _make_lantern_and_wick_origins(self, origins_path: Path) -> Path:
        return self._write_origins(
            origins_path,
            {
                "lantern": {
                    "source_kind": "git",
                    "repository": LANTERN_REPO,
                    "subdir": "mods/lantern",
                },
                "wick": {
                    "source_kind": "git",
                    "repository": "https://example.invalid/wick.git",
                    "subdir": "mods/wick",
                },
            },
        )

    def test_exact_synthetic_accepted_case_wires_history_origin_and_legacy_projection(
        self,
    ) -> None:
        wick_repo = "https://example.invalid/wick.git"
        wick_commit = "4" * 40
        wick_sha = "d" * 64

        baseline_payload: dict[str, object] = {
            "format": "gen3-mod-hub-index",
            "format_version": 2,
            "mods": [
                {
                    "id": "lantern",
                    "name": "Lantern",
                    "description": "Synthetic lighting fixture.",
                    "tags": ["lighting", "synthetic"],
                    "releases": [make_active_release("1.0.0")],
                },
                {
                    "id": "wick",
                    "name": "Wick",
                    "description": "Synthetic support fixture.",
                    "tags": ["synthetic"],
                    "releases": [
                        make_active_release(
                            "1.0.0",
                            repository=wick_repo,
                            commit=wick_commit,
                            subdir="mods/wick",
                            sha256=wick_sha,
                        )
                    ],
                },
            ],
        }

        lantern_v2_a = make_v2_manifest(
            "lantern",
            [
                make_withdrawn_release("1.0.0", superseded_by="1.1.0"),
                make_active_release(
                    "1.1.0",
                    commit=LANTERN_COMMIT_110,
                    sha256=LANTERN_SHA256_110,
                    requires=["wick"],
                ),
            ],
            description="Synthetic lighting fixture.",
        )
        lantern_v2_b = make_v2_manifest(
            "lantern",
            list(reversed(lantern_v2_a["releases"])),  # type: ignore[arg-type]
            description="Synthetic lighting fixture.",
        )
        wick_v2 = make_v2_manifest(
            "wick",
            [
                make_active_release(
                    "1.0.0",
                    repository=wick_repo,
                    commit=wick_commit,
                    subdir="mods/wick",
                    sha256=wick_sha,
                )
            ],
            name="Wick",
            description="Synthetic support fixture.",
            tags=["synthetic"],
        )

        with tempfile.TemporaryDirectory() as outer_dir:
            outer = Path(outer_dir)
            baseline = write_json(outer / "trusted" / "baseline.v2.json", baseline_payload)
            origins = self._make_lantern_and_wick_origins(outer / "trusted" / "origins.json")

            cand_a, cand_b = outer / "cand-a", outer / "cand-b"
            write_manifest(cand_a, "lantern.json", lantern_v2_a)
            write_manifest(cand_a, "wick.json", wick_v2)
            write_manifest(cand_b, "wick.json", wick_v2)
            write_manifest(cand_b, "lantern.json", lantern_v2_b)

            v1_a, v2_a = outer / "out-a" / "index.json", outer / "out-a" / "index.v2.json"
            v1_b, v2_b = outer / "out-b" / "index.json", outer / "out-b" / "index.v2.json"

            res_a = build_index(
                cand_a,
                v1_a,
                v2_output_path=v2_a,
                baseline_path=baseline,
                approved_origins_path=origins,
                allowed_withdrawals=("lantern@1.0.0",),
            )
            res_b = build_index(
                cand_b,
                v1_b,
                v2_output_path=v2_b,
                baseline_path=baseline,
                approved_origins_path=origins,
                allowed_withdrawals=("lantern@1.0.0",),
            )

            self.assertTrue(res_a.is_valid, [error.format_line() for error in res_a.errors])
            self.assertTrue(res_b.is_valid, [error.format_line() for error in res_b.errors])
            self.assertEqual(v1_a.read_bytes(), v1_b.read_bytes())
            self.assertEqual(v2_a.read_bytes(), v2_b.read_bytes())
            self.assertNotIn(b"\r", v1_a.read_bytes())
            self.assertNotIn(b"\r", v2_a.read_bytes())

            v1_data = json.loads(v1_a.read_text(encoding="utf-8"))
            self.assertEqual(
                [(mod["id"], mod["version"], mod["requires"]) for mod in v1_data["mods"]],
                [("lantern", "1.1.0", ["wick"]), ("wick", "1.0.0", [])],
            )
            self.assertNotIn("exclusions", v1_data)
            self.assertTrue(
                any("lantern@1.0.0 [withdrawn]" in item for item in res_a.legacy_exclusions)
            )

            v2_data = json.loads(v2_a.read_text(encoding="utf-8"))
            self.assertEqual(
                [rel["status"] for rel in v2_data["mods"][0]["releases"]],
                ["withdrawn", "active"],
            )

            cli_v1 = outer / "cli" / "index.json"
            cli_v2 = outer / "cli" / "index.v2.json"
            stdout_buf, stderr_buf = io.StringIO(), io.StringIO()
            with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
                val_rc = validate_hub_main(
                    [
                        "--repo-root",
                        str(cand_a),
                        "--baseline",
                        str(baseline),
                        "--approved-origins",
                        str(origins),
                        "--allow-withdrawal",
                        "lantern@1.0.0",
                    ]
                )
                build_rc = build_index_main(
                    [
                        "--repo-root",
                        str(cand_a),
                        "--baseline",
                        str(baseline),
                        "--approved-origins",
                        str(origins),
                        "--allow-withdrawal",
                        "lantern@1.0.0",
                        "--output",
                        str(cli_v1),
                        "--v2-output",
                        str(cli_v2),
                    ]
                )
            self.assertEqual(val_rc, 0)
            self.assertEqual(build_rc, 0)
            self.assertEqual(cli_v1.read_bytes(), v1_a.read_bytes())
            self.assertEqual(cli_v2.read_bytes(), v2_a.read_bytes())

    def test_rejects_competing_origin_including_same_digest_and_no_writes(self) -> None:
        competing_cases = [
            (
                "different_repo_same_digest",
                "https://evil.invalid/lantern.git",
                "mods/lantern",
                LANTERN_SHA256_100,
            ),
            (
                "different_subdir_same_digest",
                LANTERN_REPO,
                "mods/evil-lantern",
                LANTERN_SHA256_100,
            ),
            (
                "different_repo_new_digest",
                "https://evil.invalid/lantern.git",
                "mods/lantern",
                LANTERN_SHA256_110,
            ),
        ]
        with tempfile.TemporaryDirectory() as outer_dir:
            outer = Path(outer_dir)
            origins = self._write_origins(
                outer / "trusted" / "origins.json",
                {
                    "lantern": {
                        "source_kind": "git",
                        "repository": LANTERN_REPO,
                        "subdir": "mods/lantern",
                    }
                },
            )
            for label, bad_repo, bad_subdir, digest in competing_cases:
                for reverse_order in (False, True):
                    with self.subTest(case=label, reverse_order=reverse_order):
                        cand = outer / f"{label}-{reverse_order}"
                        releases = [
                            make_active_release("1.0.0"),
                            make_active_release(
                                "1.1.0",
                                repository=bad_repo,
                                commit=LANTERN_COMMIT_110,
                                subdir=bad_subdir,
                                sha256=digest,
                            ),
                        ]
                        if reverse_order:
                            releases.reverse()
                        write_manifest(cand, "lantern.json", make_v2_manifest("lantern", releases))
                        v1_out = outer / f"out-{label}-{reverse_order}" / "index.json"
                        v2_out = outer / f"out-{label}-{reverse_order}" / "index.v2.json"
                        v1_out.parent.mkdir(parents=True, exist_ok=True)
                        v1_out.write_bytes(b"sentinel-v1\n")
                        v2_out.write_bytes(b"sentinel-v2\n")

                        result = build_index(
                            cand,
                            v1_out,
                            v2_output_path=v2_out,
                            approved_origins_path=origins,
                        )
                        self.assertFalse(result.is_valid)
                        self.assertIn("origin_mismatch", {error.code for error in result.errors})
                        self.assertEqual(v1_out.read_bytes(), b"sentinel-v1\n")
                        self.assertEqual(v2_out.read_bytes(), b"sentinel-v2\n")

    def test_rejects_competing_origin_with_withdrawn_tombstone_and_unapproved_tombstone(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as outer_dir:
            outer = Path(outer_dir)
            active_baseline = write_json(
                outer / "trusted" / "active-baseline.v2.json",
                {
                    "format": "gen3-mod-hub-index",
                    "format_version": 2,
                    "mods": [
                        {
                            "id": "lantern",
                            "name": "Lantern",
                            "description": "Synthetic fixture.",
                            "tags": ["synthetic"],
                            "releases": [make_active_release("1.0.0")],
                        }
                    ],
                },
            )
            # Case A: authorized withdrawal of 1.0.0 + competing origin 1.1.0 with same digest.
            cand_a = outer / "cand-a"
            write_manifest(
                cand_a,
                "lantern.json",
                make_v2_manifest(
                    "lantern",
                    [
                        make_withdrawn_release("1.0.0", superseded_by="1.1.0"),
                        make_active_release(
                            "1.1.0",
                            repository="https://evil.invalid/lantern.git",
                            commit=LANTERN_COMMIT_110,
                            sha256=LANTERN_SHA256_100,
                        ),
                    ],
                ),
            )
            v1_a = outer / "out-a" / "index.json"
            v2_a = outer / "out-a" / "index.v2.json"
            res_a = build_index(
                cand_a,
                v1_a,
                v2_output_path=v2_a,
                baseline_path=active_baseline,
                approved_origins=LANTERN_ORIGINS,
                allowed_withdrawals=("lantern@1.0.0",),
            )
            self.assertFalse(res_a.is_valid)
            self.assertIn("origin_mismatch", {error.code for error in res_a.errors})
            self.assertFalse(v1_a.exists())
            self.assertFalse(v2_a.exists())

            # Case B: withdrawal history cannot authorize an active release.
            tombstone_baseline = write_json(
                outer / "trusted" / "tombstone-baseline.v2.json",
                {
                    "format": "gen3-mod-hub-index",
                    "format_version": 2,
                    "mods": [
                        {
                            "id": "lantern",
                            "name": "Lantern",
                            "description": "Synthetic fixture.",
                            "tags": ["synthetic"],
                            "releases": [make_withdrawn_release("1.0.0")],
                        }
                    ],
                },
            )
            cand_b = outer / "cand-b"
            write_manifest(
                cand_b,
                "lantern.json",
                make_v2_manifest(
                    "lantern",
                    [
                        make_withdrawn_release("1.0.0"),
                        make_active_release(
                            "1.1.0",
                            repository="https://evil.invalid/lantern.git",
                            commit=LANTERN_COMMIT_110,
                            sha256=LANTERN_SHA256_110,
                        ),
                    ],
                ),
            )
            res_b = validate_repository(cand_b, baseline_path=tombstone_baseline)
            self.assertFalse(res_b.is_valid)
            self.assertIn("unapproved_origin", {error.code for error in res_b.errors})

            # Case C: unapproved mod submitting only a withdrawn tombstone is rejected.
            origins = self._write_origins(
                outer / "trusted" / "origins.json",
                {
                    "lantern": {
                        "source_kind": "git",
                        "repository": LANTERN_REPO,
                        "subdir": "mods/lantern",
                    }
                },
            )
            cand_c = outer / "cand-c"
            write_manifest(
                cand_c,
                "rogue.json",
                make_v2_manifest("rogue", [make_withdrawn_release("1.0.0", superseded_by=None)]),
            )
            res_c = validate_repository(cand_c, approved_origins_path=origins)
            self.assertFalse(res_c.is_valid)
            self.assertIn("unapproved_origin", {error.code for error in res_c.errors})

            # Case D: withdrawn tombstone smuggling a competing live locator is rejected.
            cand_d = outer / "cand-d"
            smuggled_tombstone = make_withdrawn_release("1.0.0", superseded_by=None)
            smuggled_tombstone["repository"] = "https://evil.invalid/lantern.git"
            write_manifest(cand_d, "lantern.json", make_v2_manifest("lantern", [smuggled_tombstone]))
            res_d = validate_repository(cand_d, approved_origins_path=origins)
            self.assertFalse(res_d.is_valid)
            self.assertIn("withdrawn_live_locator", {error.code for error in res_d.errors})

            # Case E: withdrawing baseline 1.0.0 cannot transfer origin to a different explicit origin.
            competing_origins = self._write_origins(
                outer / "trusted" / "competing-origins.json",
                {
                    "lantern": {
                        "source_kind": "git",
                        "repository": "https://evil.invalid/lantern.git",
                        "subdir": "mods/lantern",
                    }
                },
            )
            res_transfer = validate_repository(
                cand_a,
                baseline_path=active_baseline,
                approved_origins_path=competing_origins,
                allowed_withdrawals=("lantern@1.0.0",),
            )
            self.assertFalse(res_transfer.is_valid)
            self.assertIn("origin_mismatch", {error.code for error in res_transfer.errors})

    def test_no_origin_inferred_from_submitted_listing_and_no_trust_self_conferral(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as outer_dir:
            outer = Path(outer_dir)
            cand = outer / "candidate"
            write_manifest(cand, "lantern.json", make_v2_manifest("lantern"))
            v1_out = outer / "out" / "index.json"
            v2_out = outer / "out" / "index.v2.json"

            # No baseline and no approved_origins -> v2 build must fail closed.
            res_missing = build_index(cand, v1_out, v2_output_path=v2_out)
            self.assertFalse(res_missing.is_valid)
            codes_missing = {error.code for error in res_missing.errors}
            self.assertTrue(
                {"missing_approved_origins", "unapproved_origin"} & codes_missing
            )
            self.assertFalse(v1_out.exists())
            self.assertFalse(v2_out.exists())

            # Approved origins file inside candidate repo is rejected.
            inside_origins = self._write_origins(
                cand / "approved-origins.json",
                {
                    "lantern": {
                        "source_kind": "git",
                        "repository": LANTERN_REPO,
                        "subdir": "mods/lantern",
                    }
                },
            )
            res_inside = validate_repository(cand, approved_origins_path=inside_origins)
            self.assertFalse(res_inside.is_valid)
            self.assertIn(
                "approved_origins_inside_candidate",
                {error.code for error in res_inside.errors},
            )

            # New mod added alongside trusted baseline mod cannot self-approve.
            trusted_baseline = write_json(
                outer / "trusted" / "baseline.v1.json",
                {
                    "format": "gen3-mod-hub-index",
                    "format_version": 1,
                    "mods": [
                        {
                            "id": "lantern",
                            "version": "1.0.0",
                            "name": "Lantern",
                            "description": "Synthetic fixture.",
                            "repository": LANTERN_REPO,
                            "commit": LANTERN_COMMIT_100,
                            "subdir": "mods/lantern",
                            "requires": [],
                            "engine_min": "0.1.0",
                            "tags": ["synthetic"],
                            "sha256": LANTERN_SHA256_100,
                        }
                    ],
                },
            )
            cand_new = outer / "cand-new"
            write_manifest(cand_new, "lantern.json", make_v2_manifest("lantern"))
            write_manifest(
                cand_new,
                "stranger.json",
                make_v2_manifest(
                    "stranger",
                    [
                        make_active_release(
                            "1.0.0",
                            repository="https://example.invalid/stranger.git",
                            subdir="mods/stranger",
                        )
                    ],
                ),
            )
            res_stranger = validate_repository(cand_new, baseline_path=trusted_baseline)
            self.assertFalse(res_stranger.is_valid)
            self.assertIn("unapproved_origin", {error.code for error in res_stranger.errors})

            # Self-conferred trust fields on manifest are rejected.
            cand_self = outer / "cand-self"
            bad_manifest = make_v2_manifest("lantern")
            bad_manifest["official"] = True
            write_manifest(cand_self, "lantern.json", bad_manifest)
            res_self = validate_repository(cand_self, baseline_path=trusted_baseline)
            self.assertFalse(res_self.is_valid)
            self.assertIn("unknown_field", {error.code for error in res_self.errors})

    def test_compatible_fallback_via_legacy_projection_without_weakening_v1(self) -> None:
        with tempfile.TemporaryDirectory() as outer_dir:
            outer = Path(outer_dir)
            origins = self._write_origins(
                outer / "trusted" / "origins.json",
                {
                    "alpha": {
                        "source_kind": "git",
                        "repository": "https://example.invalid/alpha.git",
                        "subdir": "mods/alpha",
                    },
                    "beta": {
                        "source_kind": "git",
                        "repository": "https://example.invalid/beta.git",
                        "subdir": "mods/beta",
                    },
                },
            )

            # Cycle on alpha@2.0.0 <-> beta@1.0.0 falls back cleanly to alpha@1.0.0 + beta@1.0.0.
            cand_fallback = outer / "cand-fallback"
            write_manifest(
                cand_fallback,
                "alpha.json",
                make_v2_manifest(
                    "alpha",
                    [
                        make_active_release(
                            "1.0.0",
                            repository="https://example.invalid/alpha.git",
                            subdir="mods/alpha",
                            requires=[],
                        ),
                        make_active_release(
                            "2.0.0",
                            repository="https://example.invalid/alpha.git",
                            commit=LANTERN_COMMIT_110,
                            subdir="mods/alpha",
                            requires=["beta"],
                            sha256=LANTERN_SHA256_110,
                        ),
                    ],
                ),
            )
            write_manifest(
                cand_fallback,
                "beta.json",
                make_v2_manifest(
                    "beta",
                    [
                        make_active_release(
                            "1.0.0",
                            repository="https://example.invalid/beta.git",
                            subdir="mods/beta",
                            requires=["alpha"],
                        )
                    ],
                ),
            )
            v1_out = outer / "out-fallback" / "index.json"
            v2_out = outer / "out-fallback" / "index.v2.json"
            res_ok = build_index(
                cand_fallback,
                v1_out,
                v2_output_path=v2_out,
                approved_origins_path=origins,
            )
            self.assertTrue(res_ok.is_valid, [error.format_line() for error in res_ok.errors])
            v1_data = json.loads(v1_out.read_text(encoding="utf-8"))
            self.assertEqual(
                [(mod["id"], mod["version"]) for mod in v1_data["mods"]],
                [("alpha", "1.0.0"), ("beta", "1.0.0")],
            )
            v2_data = json.loads(v2_out.read_text(encoding="utf-8"))
            self.assertEqual(
                [rel["version"] for rel in v2_data["mods"][0]["releases"]],
                ["1.0.0", "2.0.0"],
            )
            self.assertTrue(
                any("alpha@2.0.0 [dependency_cycle]" in item for item in res_ok.legacy_exclusions)
            )

            # Unavoidable cycle with no fallback fails closed and writes nothing.
            cand_cycle = outer / "cand-cycle"
            write_manifest(
                cand_cycle,
                "alpha.json",
                make_v2_manifest(
                    "alpha",
                    [
                        make_active_release(
                            "1.0.0",
                            repository="https://example.invalid/alpha.git",
                            subdir="mods/alpha",
                            requires=["beta"],
                        )
                    ],
                ),
            )
            write_manifest(
                cand_cycle,
                "beta.json",
                make_v2_manifest(
                    "beta",
                    [
                        make_active_release(
                            "1.0.0",
                            repository="https://example.invalid/beta.git",
                            subdir="mods/beta",
                            requires=["alpha"],
                        )
                    ],
                ),
            )
            v1_fail = outer / "out-cycle" / "index.json"
            v2_fail = outer / "out-cycle" / "index.v2.json"
            res_cycle = build_index(
                cand_cycle,
                v1_fail,
                v2_output_path=v2_fail,
                approved_origins_path=origins,
            )
            self.assertFalse(res_cycle.is_valid)
            self.assertIn("dependency_cycle", {error.code for error in res_cycle.errors})
            self.assertFalse(v1_fail.exists())
            self.assertFalse(v2_fail.exists())

    def test_rejects_duplicate_and_bad_history_and_bad_origins_without_writes(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as outer_dir:
            outer = Path(outer_dir)
            origins = self._write_origins(
                outer / "trusted" / "origins.json",
                {
                    "lantern": {
                        "source_kind": "git",
                        "repository": LANTERN_REPO,
                        "subdir": "mods/lantern",
                    }
                },
            )
            baseline = write_json(
                outer / "trusted" / "baseline.v2.json",
                {
                    "format": "gen3-mod-hub-index",
                    "format_version": 2,
                    "mods": [
                        {
                            "id": "lantern",
                            "name": "Lantern",
                            "description": "Synthetic fixture.",
                            "tags": ["synthetic"],
                            "releases": [
                                make_withdrawn_release("1.0.0", superseded_by="1.1.0"),
                                make_active_release(
                                    "1.1.0",
                                    commit=LANTERN_COMMIT_110,
                                    sha256=LANTERN_SHA256_110,
                                ),
                            ],
                        }
                    ],
                },
            )

            # Duplicate version in v2 manifest.
            cand_dup = outer / "cand-dup"
            write_manifest(
                cand_dup,
                "lantern.json",
                make_v2_manifest(
                    "lantern",
                    [
                        make_active_release("1.1.0", commit=LANTERN_COMMIT_110, sha256=LANTERN_SHA256_110),
                        make_active_release("1.1.0", commit=LANTERN_COMMIT_120, sha256=LANTERN_SHA256_120),
                    ],
                ),
            )
            v1_out = outer / "out" / "index.json"
            v2_out = outer / "out" / "index.v2.json"
            v1_out.parent.mkdir(parents=True, exist_ok=True)
            v1_out.write_bytes(b"keep-v1\n")
            v2_out.write_bytes(b"keep-v2\n")

            res_dup = build_index(
                cand_dup,
                v1_out,
                v2_output_path=v2_out,
                baseline_path=baseline,
                approved_origins_path=origins,
            )
            self.assertFalse(res_dup.is_valid)
            self.assertIn("duplicate_version", {error.code for error in res_dup.errors})
            self.assertEqual(v1_out.read_bytes(), b"keep-v1\n")
            self.assertEqual(v2_out.read_bytes(), b"keep-v2\n")

            # Reactivating a withdrawn tombstone fails closed without writes.
            cand_react = outer / "cand-react"
            write_manifest(
                cand_react,
                "lantern.json",
                make_v2_manifest(
                    "lantern",
                    [
                        make_active_release("1.0.0"),
                        make_active_release("1.1.0", commit=LANTERN_COMMIT_110, sha256=LANTERN_SHA256_110),
                    ],
                ),
            )
            res_react = build_index(
                cand_react,
                v1_out,
                v2_output_path=v2_out,
                baseline_path=baseline,
                approved_origins_path=origins,
            )
            self.assertFalse(res_react.is_valid)
            self.assertIn("withdrawn_reactivation", {error.code for error in res_react.errors})
            self.assertEqual(v1_out.read_bytes(), b"keep-v1\n")
            self.assertEqual(v2_out.read_bytes(), b"keep-v2\n")

            # Malformed external approved_origins (duplicate JSON keys) fails closed.
            bad_origins = outer / "trusted" / "bad-origins.json"
            bad_origins.write_text(
                '{"lantern": {"repository": "https://example.invalid/a.git"}, '
                '"lantern": {"repository": "https://example.invalid/b.git"}}\n',
                encoding="utf-8",
            )
            cand_ok = outer / "cand-ok"
            write_manifest(
                cand_ok,
                "lantern.json",
                make_v2_manifest(
                    "lantern",
                    [
                        make_withdrawn_release("1.0.0", superseded_by="1.1.0"),
                        make_active_release("1.1.0", commit=LANTERN_COMMIT_110, sha256=LANTERN_SHA256_110),
                    ],
                ),
            )
            res_bad_origins = build_index(
                cand_ok,
                v1_out,
                v2_output_path=v2_out,
                baseline_path=baseline,
                approved_origins_path=bad_origins,
            )
            self.assertFalse(res_bad_origins.is_valid)
            self.assertIn(
                "invalid_approved_origins",
                {error.code for error in res_bad_origins.errors},
            )
            self.assertEqual(v1_out.read_bytes(), b"keep-v1\n")
            self.assertEqual(v2_out.read_bytes(), b"keep-v2\n")

            # Passing both approved_origins and approved_origins_path fails closed.
            res_both = validate_repository(
                cand_ok,
                baseline_path=baseline,
                approved_origins={"lantern": {"repository": LANTERN_REPO, "subdir": "mods/lantern"}},
                approved_origins_path=origins,
            )
            self.assertFalse(res_both.is_valid)
            self.assertIn(
                "conflicting_approved_origins",
                {error.code for error in res_both.errors},
            )

    def test_ordinary_v1_workflow_untouched_and_frozen_index_unchanged(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        frozen_path = repo_root / "dist" / "index.json"
        frozen_bytes = frozen_path.read_bytes()
        self.assertEqual(len(frozen_bytes), EXPECTED_REPO_V1_BYTES_LEN)
        self.assertEqual(hashlib.sha256(frozen_bytes).hexdigest(), EXPECTED_REPO_V1_SHA256)

        with tempfile.TemporaryDirectory() as outer_dir:
            v1_only_out = Path(outer_dir) / "index.json"
            # Ordinary v1 build requires no baseline and no approved_origins.
            res_v1 = build_index(repo_root, v1_only_out)
            self.assertTrue(res_v1.is_valid, [error.format_line() for error in res_v1.errors])
            built_bytes = v1_only_out.read_bytes()
            self.assertEqual(built_bytes, frozen_bytes)
            self.assertEqual(len(built_bytes), EXPECTED_REPO_V1_BYTES_LEN)
            self.assertEqual(hashlib.sha256(built_bytes).hexdigest(), EXPECTED_REPO_V1_SHA256)
            self.assertEqual(frozen_path.read_bytes(), frozen_bytes)

    def test_accepted_history_cannot_authorize_an_identical_origin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            candidate = root / "candidate"
            write_manifest(candidate, "lantern.json", make_v2_manifest("lantern", [make_active_release()]))
            baseline = root / "accepted.json"
            v1 = root / "legacy.json"
            verified = build_index(candidate, v1, v2_output_path=baseline, approved_origins=LANTERN_ORIGINS)
            self.assertTrue(verified.is_valid, verified.errors)
            output = root / "new-history.json"
            v1.write_bytes(b"keep")
            result = build_index(candidate, v1, v2_output_path=output, baseline_path=baseline)
            self.assertIn("missing_approved_origins", {error.code for error in result.errors})
            self.assertEqual(v1.read_bytes(), b"keep")
            self.assertFalse(output.exists())

    def test_validator_entry_points_require_origins_even_with_external_baseline(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        with tempfile.TemporaryDirectory() as outer_dir:
            baseline = Path(outer_dir) / "baseline.v1.json"
            baseline.write_bytes((repo_root / "dist" / "index.json").read_bytes())
            origins = write_json(Path(outer_dir) / "origins.json", FROZEN_REPO_ORIGINS)
            common = ["--repo-root", str(repo_root), "--baseline", str(baseline)]
            for invocation, cwd in (
                (["-I", str(repo_root / "scripts" / "validate_hub.py")], outer_dir),
                (["-m", "scripts.validate_hub"], repo_root),
            ):
                for approved in (False, True):
                    with self.subTest(invocation=invocation, approved=approved):
                        authority = ["--approved-origins", str(origins)] if approved else []
                        result = subprocess.run(
                            [sys.executable, "-B", *invocation, *common, *authority],
                            cwd=cwd,
                            capture_output=True,
                            text=True,
                            timeout=30,
                        )
                        self.assertNotIn("Traceback", result.stderr)
                        if approved:
                            self.assertEqual(result.returncode, 0, result.stderr)
                            self.assertIn("Hub validation passed:", result.stdout)
                        else:
                            self.assertEqual(result.returncode, 1, result.stdout)
                            self.assertIn("missing_approved_origins", result.stderr)


if __name__ == "__main__":
    unittest.main()
