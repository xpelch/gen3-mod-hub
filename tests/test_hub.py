from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from scripts.build_index import build_index
from scripts.validate_hub import validate_repository

VALID_COMMIT_A = "64610464e21adc7c17c086af2ea8c9a93384fe34"
VALID_COMMIT_B = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
VALID_SHA256_A = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
VALID_SHA256_B = "fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210"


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


if __name__ == "__main__":
    unittest.main()
