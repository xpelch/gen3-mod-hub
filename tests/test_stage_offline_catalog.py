from __future__ import annotations

from collections.abc import Mapping
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import stage_offline_catalog
from scripts.stage_offline_catalog import (
    ENGINE_OFFLINE_HANDOFF,
    STAGE_MANIFEST_FORMAT,
    STAGE_MANIFEST_FORMAT_VERSION,
    OfflineStageConfig,
    main,
    stage_offline_catalog as run_stage_offline_catalog,
)
from scripts.verify_source import TREE_HEADER


REPO_URL = "https://example.invalid/reviewed.git"
COMMIT_A = "a" * 40
COMMIT_B = "b" * 40
COMMIT_PACK = "c" * 40


def make_mod_document(
    mod_id: str,
    version: str = "1.0.0",
    requires: tuple[str, ...] = (),
    *,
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
    payload = {
        "format": "gen3-content-mod",
        "format_version": format_version,
        "mod": metadata,
    }
    return (json.dumps(payload, indent=2) + "\n").encode("utf-8")


def compute_tree_sha256(files: Mapping[str, bytes]) -> str:
    digest = hashlib.sha256(TREE_HEADER)
    for rel_posix in sorted(files, key=lambda item: item.encode("ascii")):
        content = files[rel_posix]
        digest.update(rel_posix.encode("ascii") + b"\0" + str(len(content)).encode("ascii") + b"\n")
        digest.update(content)
        digest.update(b"\n")
    return digest.hexdigest()


def write_files(root: Path, files: Mapping[str, bytes]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for rel_posix, content in files.items():
        destination = root / Path(*rel_posix.split("/"))
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)
    return root


def write_json(path: Path, payload: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((json.dumps(payload, indent=2, ensure_ascii=True) + "\n").encode("utf-8"))
    return path


def snapshot_directory(root: Path) -> dict[str, bytes]:
    snapshot: dict[str, bytes] = {}
    for item in sorted(root.rglob("*")):
        if item.is_file():
            snapshot[item.relative_to(root).as_posix()] = item.read_bytes()
    return snapshot


def make_v1_fixture(base: Path) -> dict[str, object]:
    wick_files = {
        "mod.json": make_mod_document("wick", "1.0.0", format_version=2),
        "data/wick.txt": b"wick-v1-bytes\n",
    }
    wick_sha = compute_tree_sha256(wick_files)

    spark_files = {
        "mod.json": make_mod_document("spark", "1.0.0", ("wick",), format_version=2),
        "data/spark.txt": b"spark-v1-bytes\n",
    }
    spark_sha = compute_tree_sha256(spark_files)

    retained_root = base / "retained-src"
    write_files(retained_root / "wick" / wick_sha, wick_files)
    write_files(retained_root / "spark" / spark_sha, spark_files)

    catalog = {
        "format": "gen3-mod-hub-index",
        "format_version": 1,
        "mods": [
            {
                "id": "spark",
                "version": "1.0.0",
                "name": "Spark",
                "description": "Synthetic spark mod",
                "repository": REPO_URL,
                "commit": COMMIT_A,
                "subdir": "mods/spark",
                "requires": ["wick"],
                "engine_min": "0.1.0",
                "tags": ["synthetic"],
                "sha256": spark_sha,
            },
            {
                "id": "wick",
                "version": "1.0.0",
                "name": "Wick",
                "description": "Synthetic wick mod",
                "repository": REPO_URL,
                "commit": COMMIT_A,
                "subdir": "mods/wick",
                "requires": [],
                "engine_min": "0.1.0",
                "tags": ["synthetic"],
                "sha256": wick_sha,
            },
        ],
    }
    approved_origins = {
        "wick": {"source_kind": "git", "repository": REPO_URL, "subdir": "mods/wick"},
        "spark": {"source_kind": "git", "repository": REPO_URL, "subdir": "mods/spark"},
        "spark-bundle": {"source_kind": "git", "repository": REPO_URL, "subdir": "packs"},
    }
    pack_advisory = {
        "format": "gen3-mod-hub-advisory-pack-check",
        "format_version": 1,
        "provisional": True,
        "mods": [
            {
                "kind": "mod",
                "id": "spark",
                "version": "1.0.0",
                "name": "Spark",
                "reviewed_origin": {
                    "repository": REPO_URL,
                    "commit": COMMIT_A,
                    "subdir": "mods/spark",
                },
                "requires": ["wick"],
                "sha256": spark_sha,
            },
            {
                "kind": "mod",
                "id": "wick",
                "version": "1.0.0",
                "name": "Wick",
                "reviewed_origin": {
                    "repository": REPO_URL,
                    "commit": COMMIT_A,
                    "subdir": "mods/wick",
                },
                "requires": [],
                "sha256": wick_sha,
            },
        ],
        "packs": [
            {
                "kind": "pack",
                "id": "spark-bundle",
                "version": "1.0.0",
                "name": "Spark Bundle",
                "reviewed_origin": {
                    "repository": REPO_URL,
                    "commit": COMMIT_PACK,
                    "subdir": "packs",
                },
                "members": [
                    {
                        "kind": "mod",
                        "id": "wick",
                        "version": "1.0.0",
                        "reviewed_origin": {
                            "repository": REPO_URL,
                            "commit": COMMIT_A,
                            "subdir": "mods/wick",
                        },
                        "sha256": wick_sha,
                    },
                    {
                        "kind": "mod",
                        "id": "spark",
                        "version": "1.0.0",
                        "reviewed_origin": {
                            "repository": REPO_URL,
                            "commit": COMMIT_A,
                            "subdir": "mods/spark",
                        },
                        "sha256": spark_sha,
                    },
                ],
                "presets": {"difficulty": "standard"},
            }
        ],
    }

    catalog_path = write_json(base / "inputs" / "index.json", catalog)
    origins_path = write_json(base / "inputs" / "approved-origins.json", approved_origins)
    advisory_path = write_json(base / "inputs" / "advisory-pack-check.json", pack_advisory)
    return {
        "catalog_path": catalog_path,
        "origins_path": origins_path,
        "advisory_path": advisory_path,
        "retained_root": retained_root,
        "wick_sha": wick_sha,
        "spark_sha": spark_sha,
        "wick_files": wick_files,
        "spark_files": spark_files,
    }


def make_v2_fixture(base: Path, *, include_wick_v2: bool = True) -> dict[str, object]:
    wick1_files = {
        "mod.json": make_mod_document("wick", "1.0.0", format_version=3),
        "content/wick.txt": b"wick-1.0.0\n",
    }
    wick1_sha = compute_tree_sha256(wick1_files)

    wick2_files = {
        "mod.json": make_mod_document("wick", "2.0.0", format_version=3),
        "content/wick.txt": b"wick-2.0.0\n",
    }
    wick2_sha = compute_tree_sha256(wick2_files)

    wick15_sha = "1" * 64

    lantern_files = {
        "mod.json": make_mod_document("lantern", "1.0.0", ("wick",), format_version=3),
        "content/lantern.txt": b"lantern-1.0.0\n",
    }
    lantern_sha = compute_tree_sha256(lantern_files)

    retained_root = base / "retained-src"
    write_files(retained_root / "wick" / wick1_sha, wick1_files)
    if include_wick_v2:
        write_files(retained_root / "wick" / wick2_sha, wick2_files)
    write_files(retained_root / "lantern" / lantern_sha, lantern_files)

    catalog = {
        "format": "gen3-mod-hub-index",
        "format_version": 2,
        "mods": [
            {
                "id": "lantern",
                "name": "Lantern",
                "description": "Synthetic lantern mod",
                "tags": ["synthetic"],
                "releases": [
                    {
                        "version": "1.0.0",
                        "status": "active",
                        "repository": REPO_URL,
                        "commit": COMMIT_A,
                        "subdir": "mods/lantern",
                        "requires": [{"id": "wick", "range": ">=1.0.0,<2.0.0"}],
                        "required_features": ["content.format.3"],
                        "engine_min": "0.1.0",
                        "sha256": lantern_sha,
                    }
                ],
            },
            {
                "id": "wick",
                "name": "Wick",
                "description": "Synthetic wick mod",
                "tags": ["synthetic"],
                "releases": [
                    {
                        "version": "1.0.0",
                        "status": "active",
                        "repository": REPO_URL,
                        "commit": COMMIT_A,
                        "subdir": "mods/wick",
                        "requires": [],
                        "required_features": ["content.format.3"],
                        "engine_min": "0.1.0",
                        "sha256": wick1_sha,
                    },
                    {
                        "version": "1.5.0",
                        "status": "withdrawn",
                        "sha256": wick15_sha,
                        "withdrawal": {"reason": "superseded"},
                    },
                    {
                        "version": "2.0.0",
                        "status": "active",
                        "repository": REPO_URL,
                        "commit": COMMIT_B,
                        "subdir": "mods/wick",
                        "requires": [],
                        "required_features": ["content.format.3"],
                        "engine_min": "0.1.0",
                        "sha256": wick2_sha,
                    },
                ],
            },
        ],
    }
    approved_origins = {
        "wick": {"source_kind": "git", "repository": REPO_URL, "subdir": "mods/wick"},
        "lantern": {"source_kind": "git", "repository": REPO_URL, "subdir": "mods/lantern"},
        "lantern-pack": {"source_kind": "git", "repository": REPO_URL, "subdir": "packs"},
    }
    wick1_pin = {
        "kind": "mod",
        "id": "wick",
        "version": "1.0.0",
        "reviewed_origin": {
            "repository": REPO_URL,
            "commit": COMMIT_A,
            "subdir": "mods/wick",
        },
        "sha256": wick1_sha,
    }
    lantern_pin = {
        "kind": "mod",
        "id": "lantern",
        "version": "1.0.0",
        "reviewed_origin": {
            "repository": REPO_URL,
            "commit": COMMIT_A,
            "subdir": "mods/lantern",
        },
        "sha256": lantern_sha,
    }
    pack_choices = {
        "format": "gen3-mod-hub-advisory-pack-choices",
        "format_version": 1,
        "provisional": True,
        "mods": [],
        "packs": [
            {
                "kind": "pack",
                "id": "lantern-pack",
                "version": "1.0.0",
                "name": "Lantern Pack",
                "reviewed_origin": {
                    "repository": REPO_URL,
                    "commit": COMMIT_PACK,
                    "subdir": "packs",
                },
                "default_choice": "default",
                "choices": [
                    {
                        "id": "default",
                        "members": [wick1_pin, lantern_pin],
                        "nested_pins": [],
                        "settings": {"difficulty": "standard"},
                        "nested_settings": {},
                    },
                    {
                        "id": "wick-only",
                        "members": [wick1_pin],
                        "nested_pins": [],
                        "settings": {"difficulty": "classic"},
                        "nested_settings": {},
                    },
                ],
            }
        ],
    }
    accepted_history = {
        "format": "gen3-mod-hub-advisory-pack-choices",
        "format_version": 1,
        "provisional": True,
        "approved_origins": {"lantern-pack": REPO_URL},
        "packs": pack_choices["packs"],
    }

    catalog_path = write_json(base / "inputs" / "index.v2.json", catalog)
    origins_path = write_json(base / "inputs" / "approved-origins.json", approved_origins)
    choices_path = write_json(base / "inputs" / "advisory-pack-choices.json", pack_choices)
    history_path = write_json(base / "inputs" / "accepted-history.json", accepted_history)
    return {
        "catalog_path": catalog_path,
        "origins_path": origins_path,
        "choices_path": choices_path,
        "history_path": history_path,
        "retained_root": retained_root,
        "wick1_sha": wick1_sha,
        "wick2_sha": wick2_sha,
        "wick15_sha": wick15_sha,
        "lantern_sha": lantern_sha,
    }


class StageOfflineCatalogTests(unittest.TestCase):
    def test_v1_catalog_stages_retained_packages_and_preserves_official_records_unchanged(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            fixture = make_v1_fixture(base)
            output_dir = base / "stage-v1"

            result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=output_dir,
                    retained_roots=(fixture["retained_root"],),
                    approved_origins_path=fixture["origins_path"],
                    pack_advisory_path=fixture["advisory_path"],
                )
            )

            self.assertTrue(result.is_valid, [error.format_line() for error in result.errors])
            self.assertEqual(len(result.staged_releases), 2)
            self.assertEqual(
                (output_dir / "catalog" / "index.json").read_bytes(),
                fixture["catalog_path"].read_bytes(),
            )
            self.assertEqual(
                (output_dir / "catalog" / "approved-origins.json").read_bytes(),
                fixture["origins_path"].read_bytes(),
            )
            self.assertEqual(
                (output_dir / "catalog" / "advisory-pack-check.json").read_bytes(),
                fixture["advisory_path"].read_bytes(),
            )

            manifest = json.loads((output_dir / "offline-stage-manifest.json").read_text("utf-8"))
            self.assertEqual(manifest["format"], STAGE_MANIFEST_FORMAT)
            self.assertEqual(manifest["format_version"], STAGE_MANIFEST_FORMAT_VERSION)
            self.assertIs(manifest["provisional"], True)
            self.assertIs(manifest["grants_approval"], False)
            self.assertIs(manifest["rewrote_origins"], False)
            self.assertIs(manifest["authorizes_local_source"], False)
            self.assertEqual(manifest["engine_handoff"], ENGINE_OFFLINE_HANDOFF)
            self.assertNotIn(str(base), json.dumps(manifest))

            wick_staged = output_dir / "retained" / "wick" / fixture["wick_sha"]
            self.assertTrue((wick_staged / "mod.json").is_file())
            self.assertEqual((wick_staged / "data" / "wick.txt").read_bytes(), b"wick-v1-bytes\n")

    def test_v2_catalog_skips_withdrawn_and_supports_exact_release_subset_without_newer_version(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            fixture = make_v2_fixture(base, include_wick_v2=False)
            output_dir = base / "stage-subset"

            result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=output_dir,
                    retained_roots=(fixture["retained_root"],),
                    selected_releases=(("lantern", "1.0.0"), ("wick", "1.0.0")),
                    approved_origins_path=fixture["origins_path"],
                    pack_advisory_path=fixture["choices_path"],
                    accepted_history_path=fixture["history_path"],
                )
            )

            self.assertTrue(result.is_valid, [error.format_line() for error in result.errors])
            self.assertEqual(
                [(item.mod_id, item.version) for item in result.staged_releases],
                [("lantern", "1.0.0"), ("wick", "1.0.0")],
            )
            self.assertEqual(result.skipped_withdrawn, (("wick", "1.5.0", fixture["wick15_sha"]),))
            self.assertFalse((output_dir / "retained" / "wick" / fixture["wick15_sha"]).exists())
            self.assertFalse((output_dir / "retained" / "wick" / fixture["wick2_sha"]).exists())
            self.assertEqual(
                (output_dir / "catalog" / "index.v2.json").read_bytes(),
                fixture["catalog_path"].read_bytes(),
            )
            self.assertEqual(
                (output_dir / "catalog" / "advisory-pack-choices.json").read_bytes(),
                fixture["choices_path"].read_bytes(),
            )
            self.assertEqual(
                (output_dir / "catalog" / "accepted-history.json").read_bytes(),
                fixture["history_path"].read_bytes(),
            )

            manifest = json.loads((output_dir / "offline-stage-manifest.json").read_text("utf-8"))
            self.assertEqual(manifest["selection_mode"], "explicit_releases")
            self.assertEqual(
                [entry["repository"] for entry in manifest["releases"]],
                [REPO_URL, REPO_URL],
            )

    def test_repeatability_and_round_trip_produce_byte_identical_stages(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            fixture = make_v2_fixture(base, include_wick_v2=True)
            stage_a = base / "run-a" / "offline-stage"
            stage_b = base / "run-b" / "offline-stage"
            stage_c = base / "run-c" / "offline-stage"
            stage_a.parent.mkdir(parents=True)
            stage_b.parent.mkdir(parents=True)
            stage_c.parent.mkdir(parents=True)

            for destination in (stage_a, stage_b):
                result = run_stage_offline_catalog(
                    OfflineStageConfig(
                        catalog_path=fixture["catalog_path"],
                        output_dir=destination,
                        retained_roots=(fixture["retained_root"],),
                        approved_origins_path=fixture["origins_path"],
                        pack_advisory_path=fixture["choices_path"],
                        accepted_history_path=fixture["history_path"],
                    )
                )
                self.assertTrue(result.is_valid, [error.format_line() for error in result.errors])

            snapshot_a = snapshot_directory(stage_a)
            snapshot_b = snapshot_directory(stage_b)
            self.assertEqual(snapshot_a, snapshot_b)

            round_trip = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=stage_a / "catalog" / "index.v2.json",
                    output_dir=stage_c,
                    retained_roots=(stage_a / "retained",),
                    approved_origins_path=stage_a / "catalog" / "approved-origins.json",
                    pack_advisory_path=stage_a / "catalog" / "advisory-pack-choices.json",
                    accepted_history_path=stage_a / "catalog" / "accepted-history.json",
                )
            )
            self.assertTrue(
                round_trip.is_valid, [error.format_line() for error in round_trip.errors]
            )
            self.assertEqual(snapshot_a, snapshot_directory(stage_c))

    def test_missing_pinned_release_refuses_newer_version_substitution(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            fixture = make_v2_fixture(base, include_wick_v2=True)
            wick1_dir = fixture["retained_root"] / "wick" / fixture["wick1_sha"]
            for child in list(wick1_dir.rglob("*")):
                if child.is_file():
                    child.unlink()
            for child in sorted(wick1_dir.rglob("*"), reverse=True):
                if child.is_dir():
                    child.rmdir()
            wick1_dir.rmdir()
            output_dir = base / "stage-missing"

            result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=output_dir,
                    retained_roots=(fixture["retained_root"],),
                    selected_releases=(("lantern", "1.0.0"), ("wick", "1.0.0")),
                )
            )

            self.assertFalse(result.is_valid)
            self.assertFalse(output_dir.exists())
            codes = {error.code for error in result.errors}
            self.assertIn("missing_retained_artifact", codes)
            joined = "\n".join(error.format_line() for error in result.errors)
            self.assertIn("wick@1.0.0", joined)
            self.assertIn(fixture["wick1_sha"], joined)
            self.assertIn(REPO_URL, joined)

    def test_refuses_missing_dependency_in_explicit_release_subset_and_withdrawn_target(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            fixture = make_v2_fixture(base, include_wick_v2=True)

            missing_dep = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=base / "out-missing-dep",
                    retained_roots=(fixture["retained_root"],),
                    selected_releases=(("lantern", "1.0.0"), ("wick", "2.0.0")),
                )
            )
            self.assertFalse(missing_dep.is_valid)
            self.assertIn("missing_dependency", {error.code for error in missing_dep.errors})
            self.assertFalse((base / "out-missing-dep").exists())

            withdrawn = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=base / "out-withdrawn",
                    retained_roots=(fixture["retained_root"],),
                    selected_releases=(("wick", "1.5.0"),),
                )
            )
            self.assertFalse(withdrawn.is_valid)
            self.assertIn("withdrawn_release", {error.code for error in withdrawn.errors})
            self.assertFalse((base / "out-withdrawn").exists())

    def test_refuses_tampered_bytes_and_metadata_substitution_attacks(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            fixture = make_v1_fixture(base)

            # 1-byte tamper in retained payload
            tampered_file = fixture["retained_root"] / "wick" / fixture["wick_sha"] / "data" / "wick.txt"
            original_bytes = tampered_file.read_bytes()
            tampered_file.write_bytes(original_bytes + b"!")

            tampered_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=base / "out-tampered",
                    retained_roots=(fixture["retained_root"],),
                )
            )
            self.assertFalse(tampered_result.is_valid)
            self.assertIn("digest_mismatch", {error.code for error in tampered_result.errors})
            self.assertFalse((base / "out-tampered").exists())
            tampered_file.write_bytes(original_bytes)

            # Version lie with matching SHA-256 (V1a attack)
            lie_files = {"mod.json": make_mod_document("alpha", "1.0.0", format_version=3)}
            lie_sha = compute_tree_sha256(lie_files)
            lie_dir = write_files(base / "lie-artifact", lie_files)
            lie_catalog = write_json(
                base / "lie-index.json",
                {
                    "format": "gen3-mod-hub-index",
                    "format_version": 1,
                    "mods": [
                        {
                            "id": "alpha",
                            "version": "1.0.1",
                            "name": "Alpha",
                            "description": "Version lie",
                            "repository": REPO_URL,
                            "commit": COMMIT_A,
                            "requires": [],
                            "engine_min": "0.1.0",
                            "tags": ["synthetic"],
                            "sha256": lie_sha,
                        }
                    ],
                },
            )
            lie_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=lie_catalog,
                    output_dir=base / "out-lie",
                    artifact_bindings={("alpha", "1.0.1"): lie_dir},
                )
            )
            self.assertFalse(lie_result.is_valid)
            self.assertIn("manifest_version_mismatch", {error.code for error in lie_result.errors})
            self.assertFalse((base / "out-lie").exists())

            # required_features mismatch against mod.json format_version
            feat_files = {"mod.json": make_mod_document("beta", "1.0.0", format_version=2)}
            feat_sha = compute_tree_sha256(feat_files)
            feat_dir = write_files(base / "feat-artifact", feat_files)
            feat_catalog = write_json(
                base / "feat-index.v2.json",
                {
                    "format": "gen3-mod-hub-index",
                    "format_version": 2,
                    "mods": [
                        {
                            "id": "beta",
                            "name": "Beta",
                            "description": "Feature mismatch",
                            "tags": ["synthetic"],
                            "releases": [
                                {
                                    "version": "1.0.0",
                                    "status": "active",
                                    "repository": REPO_URL,
                                    "commit": COMMIT_A,
                                    "requires": [],
                                    "required_features": ["content.format.3"],
                                    "engine_min": "0.1.0",
                                    "sha256": feat_sha,
                                }
                            ],
                        }
                    ],
                },
            )
            feat_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=feat_catalog,
                    output_dir=base / "out-feat",
                    artifact_bindings={("beta", "1.0.0"): feat_dir},
                )
            )
            self.assertFalse(feat_result.is_valid)
            self.assertIn(
                "required_features_mismatch", {error.code for error in feat_result.errors}
            )
            self.assertFalse((base / "out-feat").exists())

    def test_refuses_origin_continuity_and_local_trust_rewrite_attempts(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            fixture = make_v2_fixture(base, include_wick_v2=True)

            # Competing v2 origins within the same mod in catalog (no --approved-origins)
            competing_payload = json.loads(fixture["catalog_path"].read_text("utf-8"))
            competing_payload["mods"][1]["releases"][2]["repository"] = (
                "https://other.invalid/fork.git"
            )
            competing_path = write_json(base / "competing.v2.json", competing_payload)
            competing_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=competing_path,
                    output_dir=base / "out-competing",
                    retained_roots=(fixture["retained_root"],),
                )
            )
            self.assertFalse(competing_result.is_valid)
            self.assertIn(
                "origin_continuity_error", {error.code for error in competing_result.errors}
            )

            # Local relative repository path in catalog (refuse turning HTTPS into local source)
            local_catalog_payload = json.loads(fixture["catalog_path"].read_text("utf-8"))
            local_catalog_payload["mods"][0]["releases"][0]["repository"] = "repos/local-mods"
            local_catalog_path = write_json(base / "local-catalog.v2.json", local_catalog_payload)
            local_catalog_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=local_catalog_path,
                    output_dir=base / "out-local-cat",
                    retained_roots=(fixture["retained_root"],),
                )
            )
            self.assertFalse(local_catalog_result.is_valid)
            self.assertFalse((base / "out-local-cat").exists())

            # Local relative path in approved-origins.json
            local_origins = write_json(
                base / "local-origins.json",
                {
                    "wick": {"source_kind": "git", "repository": "repos/local", "subdir": "mods/wick"},
                    "lantern": {
                        "source_kind": "git",
                        "repository": "repos/local",
                        "subdir": "mods/lantern",
                    },
                },
            )
            local_origins_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=base / "out-local-orig",
                    retained_roots=(fixture["retained_root"],),
                    approved_origins_path=local_origins,
                )
            )
            self.assertFalse(local_origins_result.is_valid)
            self.assertIn(
                "invalid_repository", {error.code for error in local_origins_result.errors}
            )

            # Unapproved mod in approved-origins.json
            incomplete_origins = write_json(
                base / "incomplete-origins.json",
                {"wick": {"source_kind": "git", "repository": REPO_URL, "subdir": "mods/wick"}},
            )
            incomplete_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=base / "out-unapproved",
                    retained_roots=(fixture["retained_root"],),
                    approved_origins_path=incomplete_origins,
                )
            )
            self.assertFalse(incomplete_result.is_valid)
            self.assertIn("unapproved_origin", {error.code for error in incomplete_result.errors})

    def test_refuses_tampered_advisory_self_claimed_authority_and_ambiguous_pack_id(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            fixture = make_v2_fixture(base, include_wick_v2=True)

            # Self-claimed authority key in advisory
            self_claim_payload = json.loads(fixture["choices_path"].read_text("utf-8"))
            self_claim_payload["packs"][0]["official"] = True
            self_claim_path = write_json(base / "self-claim.json", self_claim_payload)
            self_claim_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=base / "out-self-claim",
                    retained_roots=(fixture["retained_root"],),
                    pack_advisory_path=self_claim_path,
                )
            )
            self.assertFalse(self_claim_result.is_valid)
            self.assertIn(
                "self_claimed_authority", {error.code for error in self_claim_result.errors}
            )

            # Tampered member SHA-256 in advisory
            tampered_advisory = json.loads(fixture["choices_path"].read_text("utf-8"))
            tampered_advisory["packs"][0]["choices"][0]["members"][0]["sha256"] = "0" * 64
            tampered_advisory_path = write_json(base / "tampered-adv.json", tampered_advisory)
            tampered_advisory_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=base / "out-tampered-adv",
                    retained_roots=(fixture["retained_root"],),
                    pack_advisory_path=tampered_advisory_path,
                )
            )
            self.assertFalse(tampered_advisory_result.is_valid)
            self.assertIn(
                "advisory_catalog_mismatch",
                {error.code for error in tampered_advisory_result.errors},
            )

            # Pack ID colliding with mod ID
            colliding_advisory = json.loads(fixture["choices_path"].read_text("utf-8"))
            colliding_advisory["packs"][0]["id"] = "wick"
            colliding_advisory_path = write_json(base / "colliding-adv.json", colliding_advisory)
            colliding_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=base / "out-colliding",
                    retained_roots=(fixture["retained_root"],),
                    pack_advisory_path=colliding_advisory_path,
                )
            )
            self.assertFalse(colliding_result.is_valid)
            self.assertIn("ambiguous_pack_id", {error.code for error in colliding_result.errors})

            # Pack origin mismatch against approved-origins.json
            mismatched_origins = json.loads(fixture["origins_path"].read_text("utf-8"))
            mismatched_origins["lantern-pack"]["subdir"] = "other-packs"
            mismatched_origins_path = write_json(
                base / "mismatched-pack-origins.json", mismatched_origins
            )
            mismatched_pack_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=base / "out-pack-origin",
                    retained_roots=(fixture["retained_root"],),
                    approved_origins_path=mismatched_origins_path,
                    pack_advisory_path=fixture["choices_path"],
                )
            )
            self.assertFalse(mismatched_pack_result.is_valid)
            self.assertIn(
                "origin_mismatch", {error.code for error in mismatched_pack_result.errors}
            )

            # Tampered member pin inside accepted-history.json
            tampered_history = json.loads(fixture["history_path"].read_text("utf-8"))
            tampered_history["packs"][0]["choices"][0]["members"][0]["sha256"] = "f" * 64
            tampered_history_path = write_json(base / "tampered-history.json", tampered_history)
            tampered_history_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=base / "out-tampered-history",
                    retained_roots=(fixture["retained_root"],),
                    accepted_history_path=tampered_history_path,
                )
            )
            self.assertFalse(tampered_history_result.is_valid)
            self.assertIn(
                "advisory_catalog_mismatch",
                {error.code for error in tampered_history_result.errors},
            )

    def test_refuses_unsafe_paths_symlinks_overlap_and_non_empty_output(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            fixture = make_v1_fixture(base)

            # Unsafe .git inside artifact
            git_dir = fixture["retained_root"] / "wick" / fixture["wick_sha"] / ".git"
            git_dir.mkdir()
            (git_dir / "HEAD").write_bytes(b"ref: refs/heads/main\n")
            git_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=base / "out-git",
                    retained_roots=(fixture["retained_root"],),
                )
            )
            self.assertFalse(git_result.is_valid)
            self.assertIn("unsafe_path", {error.code for error in git_result.errors})
            (git_dir / "HEAD").unlink()
            git_dir.rmdir()

            # Unsafe hub-submission.json inside artifact
            submission_file = (
                fixture["retained_root"] / "wick" / fixture["wick_sha"] / "hub-submission.json"
            )
            submission_file.write_bytes(b"{}\n")
            submission_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=base / "out-sub",
                    retained_roots=(fixture["retained_root"],),
                )
            )
            self.assertFalse(submission_result.is_valid)
            self.assertIn("unsafe_path", {error.code for error in submission_result.errors})
            submission_file.unlink()

            # Unsafe filename with space
            space_file = fixture["retained_root"] / "wick" / fixture["wick_sha"] / "bad name.txt"
            space_file.write_bytes(b"nope\n")
            space_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=base / "out-space",
                    retained_roots=(fixture["retained_root"],),
                )
            )
            self.assertFalse(space_result.is_valid)
            self.assertIn("unsafe_path", {error.code for error in space_result.errors})
            space_file.unlink()

            # Reparse point / symlink refusal (platform-independent guard test)
            wick_mod_json = fixture["retained_root"] / "wick" / fixture["wick_sha"] / "mod.json"
            real_check = stage_offline_catalog._is_symlink_or_reparse_point
            with patch.object(
                stage_offline_catalog,
                "_is_symlink_or_reparse_point",
                side_effect=lambda path: path == wick_mod_json or real_check(path),
            ):
                symlink_result = run_stage_offline_catalog(
                    OfflineStageConfig(
                        catalog_path=fixture["catalog_path"],
                        output_dir=base / "out-symlink",
                        retained_roots=(fixture["retained_root"],),
                    )
                )
            self.assertFalse(symlink_result.is_valid)
            self.assertIn("unsafe_path", {error.code for error in symlink_result.errors})
            self.assertFalse((base / "out-symlink").exists())

            # Output overlapping input
            overlap_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=fixture["retained_root"] / "nested-out",
                    retained_roots=(fixture["retained_root"],),
                )
            )
            self.assertFalse(overlap_result.is_valid)
            self.assertIn("output_aliases_input", {error.code for error in overlap_result.errors})

            # Non-empty output directory preserved untouched
            existing_out = base / "existing-non-empty"
            existing_out.mkdir()
            sentinel = existing_out / "keep.txt"
            sentinel.write_bytes(b"sentinel-bytes\n")
            non_empty_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=existing_out,
                    retained_roots=(fixture["retained_root"],),
                )
            )
            self.assertFalse(non_empty_result.is_valid)
            self.assertIn("output_not_empty", {error.code for error in non_empty_result.errors})
            self.assertEqual(sentinel.read_bytes(), b"sentinel-bytes\n")
            self.assertEqual([item.name for item in existing_out.iterdir()], ["keep.txt"])

    def test_refuses_missing_source_ambiguous_roots_and_manifest_id_or_requires_drift(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            fixture = make_v1_fixture(base)

            missing_source = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=base / "out-no-source",
                )
            )
            self.assertFalse(missing_source.is_valid)
            self.assertIn(
                "missing_artifact_source", {error.code for error in missing_source.errors}
            )

            # Ambiguous duplicate retained roots containing the same mod/sha256
            ambiguous_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=base / "out-ambiguous",
                    retained_roots=(fixture["retained_root"], fixture["retained_root"]),
                )
            )
            self.assertFalse(ambiguous_result.is_valid)
            self.assertIn(
                "ambiguous_retained_artifact",
                {error.code for error in ambiguous_result.errors},
            )

            # Both mod.json and mod.jsonc simultaneously
            dual_doc_files = {
                "mod.json": make_mod_document("alpha", "1.0.0", format_version=2),
                "mod.jsonc": make_mod_document("alpha", "1.0.0", format_version=2),
            }
            dual_sha = compute_tree_sha256(dual_doc_files)
            dual_dir = write_files(base / "dual-artifact", dual_doc_files)
            dual_catalog = write_json(
                base / "dual-index.json",
                {
                    "format": "gen3-mod-hub-index",
                    "format_version": 1,
                    "mods": [
                        {
                            "id": "alpha",
                            "version": "1.0.0",
                            "name": "Alpha",
                            "description": "Dual root doc",
                            "repository": REPO_URL,
                            "commit": COMMIT_A,
                            "requires": [],
                            "engine_min": "0.1.0",
                            "tags": ["synthetic"],
                            "sha256": dual_sha,
                        }
                    ],
                },
            )
            dual_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=dual_catalog,
                    output_dir=base / "out-dual",
                    artifact_bindings={("alpha", "1.0.0"): dual_dir},
                )
            )
            self.assertFalse(dual_result.is_valid)
            self.assertIn("invalid_artifact", {error.code for error in dual_result.errors})

            # Mod ID mismatch with matching SHA-256
            wrong_id_files = {"mod.json": make_mod_document("impostor", "1.0.0", format_version=2)}
            wrong_id_sha = compute_tree_sha256(wrong_id_files)
            wrong_id_dir = write_files(base / "wrong-id-artifact", wrong_id_files)
            wrong_id_catalog = write_json(
                base / "wrong-id-index.json",
                {
                    "format": "gen3-mod-hub-index",
                    "format_version": 1,
                    "mods": [
                        {
                            "id": "alpha",
                            "version": "1.0.0",
                            "name": "Alpha",
                            "description": "Wrong id",
                            "repository": REPO_URL,
                            "commit": COMMIT_A,
                            "requires": [],
                            "engine_min": "0.1.0",
                            "tags": ["synthetic"],
                            "sha256": wrong_id_sha,
                        }
                    ],
                },
            )
            wrong_id_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=wrong_id_catalog,
                    output_dir=base / "out-wrong-id",
                    artifact_bindings={("alpha", "1.0.0"): wrong_id_dir},
                )
            )
            self.assertFalse(wrong_id_result.is_valid)
            self.assertIn(
                "manifest_id_mismatch", {error.code for error in wrong_id_result.errors}
            )

            # Unused explicit --artifact outside selected --release subset
            unused_binding_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=base / "out-unused",
                    retained_roots=(fixture["retained_root"],),
                    selected_releases=(("wick", "1.0.0"),),
                    artifact_bindings={
                        ("spark", "1.0.0"): fixture["retained_root"] / "spark" / fixture["spark_sha"]
                    },
                )
            )
            self.assertFalse(unused_binding_result.is_valid)
            self.assertIn(
                "unused_artifact_binding",
                {error.code for error in unused_binding_result.errors},
            )

    def test_cli_entrypoint_succeeds_and_fails_closed_on_invalid_arguments(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            fixture = make_v2_fixture(base, include_wick_v2=False)
            output_dir = base / "cli-stage"

            stdout_ok = io.StringIO()
            stderr_ok = io.StringIO()
            with redirect_stdout(stdout_ok), redirect_stderr(stderr_ok):
                exit_code = main(
                    [
                        "--catalog",
                        str(fixture["catalog_path"]),
                        "--output",
                        str(output_dir),
                        "--retained-root",
                        str(fixture["retained_root"]),
                        "--release",
                        "wick@1.0.0",
                        "--release",
                        "lantern@1.0.0",
                        "--approved-origins",
                        str(fixture["origins_path"]),
                        "--pack-advisory",
                        str(fixture["choices_path"]),
                        "--accepted-history",
                        str(fixture["history_path"]),
                    ]
                )
            self.assertEqual(exit_code, 0, stderr_ok.getvalue())
            self.assertIn("Staged 2 verified release(s)", stdout_ok.getvalue())
            self.assertTrue((output_dir / "offline-stage-manifest.json").is_file())

            stdout_bad = io.StringIO()
            stderr_bad = io.StringIO()
            with redirect_stdout(stdout_bad), redirect_stderr(stderr_bad):
                bad_exit = main(
                    [
                        "--catalog",
                        str(fixture["catalog_path"]),
                        "--output",
                        str(base / "cli-bad"),
                        "--artifact",
                        "wick@1.0.0",
                        str(fixture["retained_root"]),
                        "--artifact",
                        "wick@1.0.0",
                        str(fixture["retained_root"]),
                    ]
                )
            self.assertEqual(bad_exit, 1)
            self.assertIn("duplicate_artifact_binding", stderr_bad.getvalue())
            self.assertFalse((base / "cli-bad").exists())

    def test_refuses_existing_empty_output_missing_parent_file_ancestor_and_commit_races(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            fixture = make_v1_fixture(base)

            # Pre-existing empty output directory is refused and preserved untouched
            existing_empty = base / "existing-empty"
            existing_empty.mkdir()
            if os.name == "posix":
                os.chmod(existing_empty, 0o700)
            before_stat = os.lstat(existing_empty)

            empty_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=existing_empty,
                    retained_roots=(fixture["retained_root"],),
                )
            )
            self.assertFalse(empty_result.is_valid)
            self.assertIn("output_exists", {error.code for error in empty_result.errors})
            after_stat = os.lstat(existing_empty)
            self.assertEqual(after_stat.st_ino, before_stat.st_ino)
            self.assertEqual(stat.S_IMODE(after_stat.st_mode), stat.S_IMODE(before_stat.st_mode))
            self.assertEqual(list(existing_empty.iterdir()), [])

            # Missing parent directory is refused without creating intermediate directories
            missing_parent_root = base / "absent-parent"
            missing_parent_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=missing_parent_root / "nested" / "stage",
                    retained_roots=(fixture["retained_root"],),
                )
            )
            self.assertFalse(missing_parent_result.is_valid)
            self.assertIn(
                "missing_output_parent", {error.code for error in missing_parent_result.errors}
            )
            self.assertFalse(missing_parent_root.exists())

            # Regular file as ancestor returns ValidationError instead of raising OSError
            blocker = base / "blocker.txt"
            blocker.write_bytes(b"file-not-dir\n")
            file_ancestor_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=blocker / "sub" / "stage",
                    retained_roots=(fixture["retained_root"],),
                )
            )
            self.assertFalse(file_ancestor_result.is_valid)
            self.assertIn(
                "unsafe_output_path", {error.code for error in file_ancestor_result.errors}
            )
            self.assertEqual(blocker.read_bytes(), b"file-not-dir\n")

            # OSError during sibling temp dir creation is caught and returned cleanly
            real_mkdir = Path.mkdir

            def fail_temp_mkdir(
                path_self: Path,
                mode: int = 0o777,
                parents: bool = False,
                exist_ok: bool = False,
            ) -> None:
                if path_self.name.startswith(".gen3-offline-stage-"):
                    raise PermissionError("simulated read-only parent")
                real_mkdir(path_self, mode=mode, parents=parents, exist_ok=exist_ok)

            with patch.object(Path, "mkdir", autospec=True, side_effect=fail_temp_mkdir):
                mkdir_fail_result = run_stage_offline_catalog(
                    OfflineStageConfig(
                        catalog_path=fixture["catalog_path"],
                        output_dir=base / "out-mkdir-fail",
                        retained_roots=(fixture["retained_root"],),
                    )
                )
            self.assertFalse(mkdir_fail_result.is_valid)
            self.assertIn("io_error", {error.code for error in mkdir_fail_result.errors})
            self.assertFalse((base / "out-mkdir-fail").exists())
            self.assertEqual(list(base.glob(".gen3-offline-stage-*")), [])

            # Concurrent FileExistsError on rename cleans up temp dir and preserves target
            concurrent_out = base / "out-race"
            real_rename = Path.rename

            def create_target_then_fail_rename(path_self: Path, target: Path) -> Path:
                if target == concurrent_out:
                    concurrent_out.mkdir(exist_ok=True)
                    (concurrent_out / "owner.txt").write_bytes(b"concurrent\n")
                    raise FileExistsError("target appeared concurrently")
                return real_rename(path_self, target)

            with patch.object(Path, "rename", autospec=True, side_effect=create_target_then_fail_rename):
                race_result = run_stage_offline_catalog(
                    OfflineStageConfig(
                        catalog_path=fixture["catalog_path"],
                        output_dir=concurrent_out,
                        retained_roots=(fixture["retained_root"],),
                    )
                )
            self.assertFalse(race_result.is_valid)
            self.assertIn("output_exists", {error.code for error in race_result.errors})
            self.assertEqual((concurrent_out / "owner.txt").read_bytes(), b"concurrent\n")
            self.assertEqual(list(base.glob(".gen3-offline-stage-*")), [])

    def test_refuses_dotdot_traversal_and_symlink_or_junction_ancestors_on_output_and_inputs(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            fixture = make_v1_fixture(base)

            # '..' traversal segments refused on output and inputs
            dotdot_out = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=base / "inputs" / ".." / "out-dotdot",
                    retained_roots=(fixture["retained_root"],),
                )
            )
            self.assertFalse(dotdot_out.is_valid)
            self.assertIn("unsafe_output_path", {error.code for error in dotdot_out.errors})
            self.assertFalse((base / "out-dotdot").exists())

            dotdot_cat = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=base / "retained-src" / ".." / "inputs" / "index.json",
                    output_dir=base / "out-dotdot-cat",
                    retained_roots=(fixture["retained_root"],),
                )
            )
            self.assertFalse(dotdot_cat.is_valid)
            self.assertIn("unsafe_path", {error.code for error in dotdot_cat.errors})
            self.assertFalse((base / "out-dotdot-cat").exists())

            # Create a real OS directory link (POSIX symlink or Windows NTFS directory junction)
            outside = base / "outside-target"
            outside.mkdir()
            link_parent = base / "link-parent"
            link_created = False
            if os.name == "nt":
                completed = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(link_parent), str(outside)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                link_created = completed.returncode == 0
            else:
                os.symlink(outside, link_parent, target_is_directory=True)
                link_created = True
            self.assertTrue(link_created, "expected OS directory symlink or NTFS junction support")

            # Ancestor link on --output
            linked_output_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=link_parent / "stage",
                    retained_roots=(fixture["retained_root"],),
                )
            )
            self.assertFalse(linked_output_result.is_valid)
            self.assertIn(
                "unsafe_output_path", {error.code for error in linked_output_result.errors}
            )
            self.assertEqual(list(outside.iterdir()), [])

            # Ancestor link on --catalog, --retained-root, and --artifact
            outside_inputs = outside / "inputs"
            outside_inputs.mkdir()
            (outside_inputs / "index.json").write_bytes(fixture["catalog_path"].read_bytes())
            outside_retained = outside / "retained-src"
            write_files(outside_retained / "wick" / fixture["wick_sha"], fixture["wick_files"])
            write_files(outside_retained / "spark" / fixture["spark_sha"], fixture["spark_files"])

            linked_catalog_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=link_parent / "inputs" / "index.json",
                    output_dir=base / "out-linked-cat",
                    retained_roots=(fixture["retained_root"],),
                )
            )
            self.assertFalse(linked_catalog_result.is_valid)
            self.assertIn("unsafe_path", {error.code for error in linked_catalog_result.errors})
            self.assertFalse((base / "out-linked-cat").exists())

            linked_root_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=base / "out-linked-root",
                    retained_roots=(link_parent / "retained-src",),
                )
            )
            self.assertFalse(linked_root_result.is_valid)
            self.assertIn("unsafe_path", {error.code for error in linked_root_result.errors})
            self.assertFalse((base / "out-linked-root").exists())

            linked_artifact_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=base / "out-linked-art",
                    artifact_bindings={
                        ("wick", "1.0.0"): link_parent / "retained-src" / "wick" / fixture["wick_sha"],
                        ("spark", "1.0.0"): fixture["retained_root"] / "spark" / fixture["spark_sha"],
                    },
                )
            )
            self.assertFalse(linked_artifact_result.is_valid)
            self.assertIn("unsafe_path", {error.code for error in linked_artifact_result.errors})
            self.assertFalse((base / "out-linked-art").exists())

            # POSIX symlink cases (always exercised in Linux/WSL)
            if os.name == "posix":
                dangling_output = base / "dangling-out"
                os.symlink(base / "does-not-exist", dangling_output)
                dangling_result = run_stage_offline_catalog(
                    OfflineStageConfig(
                        catalog_path=fixture["catalog_path"],
                        output_dir=dangling_output,
                        retained_roots=(fixture["retained_root"],),
                    )
                )
                self.assertFalse(dangling_result.is_valid)
                self.assertIn(
                    "unsafe_output_path", {error.code for error in dangling_result.errors}
                )
                self.assertTrue(dangling_output.is_symlink())

                # Real dangling symlink created right before commit is rejected cleanly
                late_dangling = base / "late-dangling-out"
                real_validate_out = stage_offline_catalog._validate_output_dir_path
                validate_calls = 0

                def create_dangling_before_commit(path: Path, errs: list[object]) -> bool:
                    nonlocal validate_calls
                    validate_calls += 1
                    if path == late_dangling and validate_calls == 3:
                        os.symlink(base / "nowhere-target", late_dangling)
                    return real_validate_out(path, errs)

                with patch.object(
                    stage_offline_catalog,
                    "_validate_output_dir_path",
                    side_effect=create_dangling_before_commit,
                ):
                    late_dangling_result = run_stage_offline_catalog(
                        OfflineStageConfig(
                            catalog_path=fixture["catalog_path"],
                            output_dir=late_dangling,
                            retained_roots=(fixture["retained_root"],),
                        )
                    )
                self.assertFalse(late_dangling_result.is_valid)
                self.assertIn(
                    "unsafe_output_path", {error.code for error in late_dangling_result.errors}
                )
                self.assertTrue(late_dangling.is_symlink())
                self.assertEqual(list(base.glob(".gen3-offline-stage-*")), [])

                # Real file symlink inside artifact
                extra_link = fixture["retained_root"] / "wick" / fixture["wick_sha"] / "data" / "link.txt"
                os.symlink(fixture["catalog_path"], extra_link)
                file_link_result = run_stage_offline_catalog(
                    OfflineStageConfig(
                        catalog_path=fixture["catalog_path"],
                        output_dir=base / "out-file-link",
                        retained_roots=(fixture["retained_root"],),
                    )
                )
                extra_link.unlink()
                self.assertFalse(file_link_result.is_valid)
                self.assertIn("unsafe_path", {error.code for error in file_link_result.errors})
                self.assertFalse((base / "out-file-link").exists())

    def test_refuses_source_mutation_or_symlink_swap_during_copy_consistency(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            fixture = make_v1_fixture(base)
            wick_data = fixture["retained_root"] / "wick" / fixture["wick_sha"] / "data" / "wick.txt"
            original_bytes = wick_data.read_bytes()

            # Source file grows between scan/hash verification and copy
            real_materialize = stage_offline_catalog._materialize_stage_atomically

            def mutate_before_materialize(*args: object, **kwargs: object) -> bool:
                wick_data.write_bytes(original_bytes + b"extra-bytes-after-hash")
                return real_materialize(*args, **kwargs)

            with patch.object(
                stage_offline_catalog,
                "_materialize_stage_atomically",
                side_effect=mutate_before_materialize,
            ):
                mutated_result = run_stage_offline_catalog(
                    OfflineStageConfig(
                        catalog_path=fixture["catalog_path"],
                        output_dir=base / "out-mutated-copy",
                        retained_roots=(fixture["retained_root"],),
                    )
                )
            wick_data.write_bytes(original_bytes)
            self.assertFalse(mutated_result.is_valid)
            self.assertIn(
                "stage_verification_failed", {error.code for error in mutated_result.errors}
            )
            self.assertFalse((base / "out-mutated-copy").exists())
            self.assertEqual(list(base.glob(".gen3-offline-stage-*")), [])

            # Source file flips to symlink/reparse point right before copy (after hash check passed)
            real_check = stage_offline_catalog._is_symlink_or_reparse_point
            in_materialize = False

            def wrapped_materialize(*args: object, **kwargs: object) -> bool:
                nonlocal in_materialize
                in_materialize = True
                try:
                    return real_materialize(*args, **kwargs)
                finally:
                    in_materialize = False

            def flag_during_copy(path: Path) -> bool:
                if in_materialize and path == wick_data:
                    return True
                return real_check(path)

            with (
                patch.object(
                    stage_offline_catalog,
                    "_materialize_stage_atomically",
                    side_effect=wrapped_materialize,
                ),
                patch.object(
                    stage_offline_catalog,
                    "_is_symlink_or_reparse_point",
                    side_effect=flag_during_copy,
                ),
            ):
                swap_result = run_stage_offline_catalog(
                    OfflineStageConfig(
                        catalog_path=fixture["catalog_path"],
                        output_dir=base / "out-swap-copy",
                        retained_roots=(fixture["retained_root"],),
                    )
                )
            self.assertFalse(swap_result.is_valid)
            self.assertIn("unsafe_path", {error.code for error in swap_result.errors})
            self.assertFalse((base / "out-swap-copy").exists())
            self.assertEqual(list(base.glob(".gen3-offline-stage-*")), [])

    def test_enforces_pack_origin_attestation_across_approved_origins_and_accepted_history(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            v2_fixture = make_v2_fixture(base / "v2", include_wick_v2=True)
            v1_fixture = make_v1_fixture(base / "v1")

            # Pack omitted from --approved-origins with no --accepted-history -> unapproved_origin
            mods_only_v2 = {
                "wick": {"source_kind": "git", "repository": REPO_URL, "subdir": "mods/wick"},
                "lantern": {"source_kind": "git", "repository": REPO_URL, "subdir": "mods/lantern"},
            }
            mods_only_v2_path = write_json(base / "v2-mods-only-origins.json", mods_only_v2)
            unapproved_choices = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=v2_fixture["catalog_path"],
                    output_dir=base / "out-unapproved-choices",
                    retained_roots=(v2_fixture["retained_root"],),
                    approved_origins_path=mods_only_v2_path,
                    pack_advisory_path=v2_fixture["choices_path"],
                )
            )
            self.assertFalse(unapproved_choices.is_valid)
            self.assertIn(
                "unapproved_origin", {error.code for error in unapproved_choices.errors}
            )
            self.assertFalse((base / "out-unapproved-choices").exists())

            # Same for flat pack advisory when pack omitted from --approved-origins
            mods_only_v1 = {
                "wick": {"source_kind": "git", "repository": REPO_URL, "subdir": "mods/wick"},
                "spark": {"source_kind": "git", "repository": REPO_URL, "subdir": "mods/spark"},
            }
            mods_only_v1_path = write_json(base / "v1-mods-only-origins.json", mods_only_v1)
            unapproved_flat = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=v1_fixture["catalog_path"],
                    output_dir=base / "out-unapproved-flat",
                    retained_roots=(v1_fixture["retained_root"],),
                    approved_origins_path=mods_only_v1_path,
                    pack_advisory_path=v1_fixture["advisory_path"],
                )
            )
            self.assertFalse(unapproved_flat.is_valid)
            self.assertIn("unapproved_origin", {error.code for error in unapproved_flat.errors})
            self.assertFalse((base / "out-unapproved-flat").exists())

            # Pack omitted from --approved-origins but attested by --accepted-history -> allowed
            attested_by_history = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=v2_fixture["catalog_path"],
                    output_dir=base / "out-history-attested",
                    retained_roots=(v2_fixture["retained_root"],),
                    approved_origins_path=mods_only_v2_path,
                    pack_advisory_path=v2_fixture["choices_path"],
                    accepted_history_path=v2_fixture["history_path"],
                )
            )
            self.assertTrue(
                attested_by_history.is_valid,
                [error.format_line() for error in attested_by_history.errors],
            )

            # Conflicting pack repository between --approved-origins and --accepted-history
            fork_repo = "https://other.invalid/fork.git"
            fork_history_payload = json.loads(v2_fixture["history_path"].read_text("utf-8"))
            fork_history_payload["approved_origins"]["lantern-pack"] = fork_repo
            fork_history_payload["packs"][0]["reviewed_origin"]["repository"] = fork_repo
            fork_history_path = write_json(base / "fork-history.json", fork_history_payload)

            conflict_history_only = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=v2_fixture["catalog_path"],
                    output_dir=base / "out-conflict-hist-only",
                    retained_roots=(v2_fixture["retained_root"],),
                    approved_origins_path=v2_fixture["origins_path"],
                    accepted_history_path=fork_history_path,
                )
            )
            self.assertFalse(conflict_history_only.is_valid)
            self.assertIn(
                "origin_mismatch", {error.code for error in conflict_history_only.errors}
            )
            self.assertFalse((base / "out-conflict-hist-only").exists())

            # Conflicting pack subdir between --approved-origins and --accepted-history
            subdir_history_payload = json.loads(v2_fixture["history_path"].read_text("utf-8"))
            subdir_history_payload["packs"][0]["reviewed_origin"]["subdir"] = "other-packs"
            subdir_history_path = write_json(base / "subdir-history.json", subdir_history_payload)
            conflict_subdir = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=v2_fixture["catalog_path"],
                    output_dir=base / "out-conflict-subdir",
                    retained_roots=(v2_fixture["retained_root"],),
                    approved_origins_path=v2_fixture["origins_path"],
                    accepted_history_path=subdir_history_path,
                )
            )
            self.assertFalse(conflict_subdir.is_valid)
            self.assertIn("origin_mismatch", {error.code for error in conflict_subdir.errors})

            # Advisory pack origin conflicting with --accepted-history (without --approved-origins)
            fork_advisory_payload = json.loads(v2_fixture["choices_path"].read_text("utf-8"))
            fork_advisory_payload["packs"][0]["reviewed_origin"]["repository"] = fork_repo
            fork_advisory_path = write_json(base / "fork-advisory.json", fork_advisory_payload)
            conflict_adv_hist = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=v2_fixture["catalog_path"],
                    output_dir=base / "out-conflict-adv-hist",
                    retained_roots=(v2_fixture["retained_root"],),
                    pack_advisory_path=fork_advisory_path,
                    accepted_history_path=v2_fixture["history_path"],
                )
            )
            self.assertFalse(conflict_adv_hist.is_valid)
            self.assertIn("origin_mismatch", {error.code for error in conflict_adv_hist.errors})

            # Advisory alters default_choice of an already accepted pack release
            mutated_default = json.loads(v2_fixture["choices_path"].read_text("utf-8"))
            mutated_default["packs"][0]["default_choice"] = "wick-only"
            mutated_default_path = write_json(base / "mutated-default.json", mutated_default)
            mutated_default_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=v2_fixture["catalog_path"],
                    output_dir=base / "out-mutated-default",
                    retained_roots=(v2_fixture["retained_root"],),
                    approved_origins_path=v2_fixture["origins_path"],
                    pack_advisory_path=mutated_default_path,
                    accepted_history_path=v2_fixture["history_path"],
                )
            )
            self.assertFalse(mutated_default_result.is_valid)
            self.assertIn(
                "advisory_catalog_mismatch",
                {error.code for error in mutated_default_result.errors},
            )

    def test_refuses_boolean_format_version_empty_members_duplicates_and_strict_nested_violations(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            v2_fixture = make_v2_fixture(base / "v2", include_wick_v2=True)
            v1_fixture = make_v1_fixture(base / "v1")

            # Boolean format_version: true in nested choices advisory and flat pack advisory
            bool_choices = json.loads(v2_fixture["choices_path"].read_text("utf-8"))
            bool_choices["format_version"] = True
            bool_choices_path = write_json(base / "bool-choices.json", bool_choices)
            bool_choices_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=v2_fixture["catalog_path"],
                    output_dir=base / "out-bool-choices",
                    retained_roots=(v2_fixture["retained_root"],),
                    pack_advisory_path=bool_choices_path,
                )
            )
            self.assertFalse(bool_choices_result.is_valid)
            self.assertIn("invalid_advisory", {error.code for error in bool_choices_result.errors})

            bool_flat = json.loads(v1_fixture["advisory_path"].read_text("utf-8"))
            bool_flat["format_version"] = True
            bool_flat_path = write_json(base / "bool-flat.json", bool_flat)
            bool_flat_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=v1_fixture["catalog_path"],
                    output_dir=base / "out-bool-flat",
                    retained_roots=(v1_fixture["retained_root"],),
                    pack_advisory_path=bool_flat_path,
                )
            )
            self.assertFalse(bool_flat_result.is_valid)
            self.assertIn("invalid_advisory", {error.code for error in bool_flat_result.errors})

            # Empty choice members
            empty_members = json.loads(v2_fixture["choices_path"].read_text("utf-8"))
            empty_members["packs"][0]["choices"][1]["members"] = []
            empty_members_path = write_json(base / "empty-members.json", empty_members)
            empty_members_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=v2_fixture["catalog_path"],
                    output_dir=base / "out-empty-members",
                    retained_roots=(v2_fixture["retained_root"],),
                    pack_advisory_path=empty_members_path,
                )
            )
            self.assertFalse(empty_members_result.is_valid)
            self.assertIn(
                "invalid_advisory", {error.code for error in empty_members_result.errors}
            )

            # Duplicate (pack_id, version)
            dup_pack = json.loads(v2_fixture["choices_path"].read_text("utf-8"))
            dup_pack["packs"].append(json.loads(json.dumps(dup_pack["packs"][0])))
            dup_pack_path = write_json(base / "dup-pack.json", dup_pack)
            dup_pack_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=v2_fixture["catalog_path"],
                    output_dir=base / "out-dup-pack",
                    retained_roots=(v2_fixture["retained_root"],),
                    pack_advisory_path=dup_pack_path,
                )
            )
            self.assertFalse(dup_pack_result.is_valid)
            self.assertIn(
                "duplicate_pack_release", {error.code for error in dup_pack_result.errors}
            )

            # Competing reviewed_origin across releases of the same pack_id
            competing_pack = json.loads(v2_fixture["choices_path"].read_text("utf-8"))
            second_release = json.loads(json.dumps(competing_pack["packs"][0]))
            second_release["version"] = "1.1.0"
            second_release["reviewed_origin"]["repository"] = "https://other.invalid/fork.git"
            competing_pack["packs"].append(second_release)
            competing_pack_path = write_json(base / "competing-pack.json", competing_pack)
            competing_pack_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=v2_fixture["catalog_path"],
                    output_dir=base / "out-competing-pack",
                    retained_roots=(v2_fixture["retained_root"],),
                    pack_advisory_path=competing_pack_path,
                )
            )
            self.assertFalse(competing_pack_result.is_valid)
            self.assertIn(
                "origin_continuity_error", {error.code for error in competing_pack_result.errors}
            )

            # Orphan nested_settings for unselected pack
            orphan_settings = json.loads(v2_fixture["choices_path"].read_text("utf-8"))
            orphan_settings["packs"][0]["choices"][0]["nested_settings"] = {
                "ghost-pack": {"difficulty": "hard"}
            }
            orphan_settings_path = write_json(base / "orphan-settings.json", orphan_settings)
            orphan_settings_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=v2_fixture["catalog_path"],
                    output_dir=base / "out-orphan-settings",
                    retained_roots=(v2_fixture["retained_root"],),
                    pack_advisory_path=orphan_settings_path,
                )
            )
            self.assertFalse(orphan_settings_result.is_valid)
            self.assertIn(
                "invalid_advisory", {error.code for error in orphan_settings_result.errors}
            )

            # Missing required settings field on choice
            no_settings = json.loads(v2_fixture["choices_path"].read_text("utf-8"))
            del no_settings["packs"][0]["choices"][0]["settings"]
            no_settings_path = write_json(base / "no-settings.json", no_settings)
            no_settings_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=v2_fixture["catalog_path"],
                    output_dir=base / "out-no-settings",
                    retained_roots=(v2_fixture["retained_root"],),
                    pack_advisory_path=no_settings_path,
                )
            )
            self.assertFalse(no_settings_result.is_valid)
            self.assertIn("invalid_advisory", {error.code for error in no_settings_result.errors})

            # Dynamic choice key forbidden in nested advisory choice
            dynamic_choice = json.loads(v2_fixture["choices_path"].read_text("utf-8"))
            dynamic_choice["packs"][0]["choices"][0]["optional_members"] = []
            dynamic_choice_path = write_json(base / "dynamic-choice.json", dynamic_choice)
            dynamic_choice_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=v2_fixture["catalog_path"],
                    output_dir=base / "out-dynamic-choice",
                    retained_roots=(v2_fixture["retained_root"],),
                    pack_advisory_path=dynamic_choice_path,
                )
            )
            self.assertFalse(dynamic_choice_result.is_valid)
            self.assertIn(
                "invalid_advisory", {error.code for error in dynamic_choice_result.errors}
            )

            # Conflicting duplicate member pin for the same mod id in a choice
            conflict_member = json.loads(v2_fixture["choices_path"].read_text("utf-8"))
            wick2_pin = {
                "kind": "mod",
                "id": "wick",
                "version": "2.0.0",
                "reviewed_origin": {
                    "repository": REPO_URL,
                    "commit": COMMIT_B,
                    "subdir": "mods/wick",
                },
                "sha256": v2_fixture["wick2_sha"],
            }
            conflict_member["packs"][0]["choices"][0]["members"].append(wick2_pin)
            conflict_member_path = write_json(base / "conflict-member.json", conflict_member)
            conflict_member_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=v2_fixture["catalog_path"],
                    output_dir=base / "out-conflict-member",
                    retained_roots=(v2_fixture["retained_root"],),
                    pack_advisory_path=conflict_member_path,
                )
            )
            self.assertFalse(conflict_member_result.is_valid)
            self.assertIn(
                "version_conflict", {error.code for error in conflict_member_result.errors}
            )

            # Non-flat-representable v2 mod in advisory-pack-choices mods table
            non_flat_mod = json.loads(v2_fixture["choices_path"].read_text("utf-8"))
            non_flat_mod["mods"] = [
                {
                    "kind": "mod",
                    "id": "wick",
                    "version": "1.0.0",
                    "name": "Wick",
                    "reviewed_origin": {
                        "repository": REPO_URL,
                        "commit": COMMIT_A,
                        "subdir": "mods/wick",
                    },
                    "requires": [],
                    "sha256": v2_fixture["wick1_sha"],
                }
            ]
            non_flat_mod_path = write_json(base / "non-flat-mod.json", non_flat_mod)
            non_flat_mod_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=v2_fixture["catalog_path"],
                    output_dir=base / "out-non-flat-mod",
                    retained_roots=(v2_fixture["retained_root"],),
                    pack_advisory_path=non_flat_mod_path,
                )
            )
            self.assertFalse(non_flat_mod_result.is_valid)
            self.assertIn(
                "advisory_catalog_mismatch",
                {error.code for error in non_flat_mod_result.errors},
            )

    def test_validates_nested_pins_structure_origin_attestation_and_graph_consistency(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            fixture = make_v2_fixture(base, include_wick_v2=True)
            base_choices = json.loads(fixture["choices_path"].read_text("utf-8"))
            wick1_pin = base_choices["packs"][0]["choices"][1]["members"][0]

            sub_pack = {
                "kind": "pack",
                "id": "sub-pack",
                "version": "1.0.0",
                "name": "Sub Pack",
                "reviewed_origin": {
                    "repository": REPO_URL,
                    "commit": COMMIT_PACK,
                    "subdir": "packs",
                },
                "default_choice": "base",
                "choices": [
                    {
                        "id": "base",
                        "members": [wick1_pin],
                        "nested_pins": [],
                        "settings": {"sub_mode": "classic"},
                        "nested_settings": {},
                    }
                ],
            }
            valid_nested_pin = {
                "kind": "pack",
                "id": "sub-pack",
                "version": "1.0.0",
                "choice": "base",
                "reviewed_origin": {
                    "repository": REPO_URL,
                    "commit": COMMIT_PACK,
                    "subdir": "packs",
                },
            }

            # Valid nested pack hierarchy with matching approved origins succeeds
            nested_advisory = json.loads(json.dumps(base_choices))
            nested_advisory["packs"][0]["choices"][0]["nested_pins"] = [valid_nested_pin]
            nested_advisory["packs"][0]["choices"][0]["nested_settings"] = {
                "sub-pack": {"sub_mode": "classic"}
            }
            nested_advisory["packs"].append(sub_pack)
            nested_advisory_path = write_json(base / "valid-nested.json", nested_advisory)

            nested_origins = json.loads(fixture["origins_path"].read_text("utf-8"))
            nested_origins["sub-pack"] = {
                "source_kind": "git",
                "repository": REPO_URL,
                "subdir": "packs",
            }
            nested_origins_path = write_json(base / "nested-origins.json", nested_origins)

            ok_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=base / "out-valid-nested",
                    retained_roots=(fixture["retained_root"],),
                    approved_origins_path=nested_origins_path,
                    pack_advisory_path=nested_advisory_path,
                )
            )
            self.assertTrue(ok_result.is_valid, [error.format_line() for error in ok_result.errors])

            # Tampered nested_pin with local relative repository and unpinned commit
            local_nested = json.loads(json.dumps(base_choices))
            local_nested["packs"][0]["choices"][0]["nested_pins"] = [
                {
                    "kind": "pack",
                    "id": "sub-pack",
                    "version": "1.0.0",
                    "choice": "base",
                    "reviewed_origin": {"repository": "repos/local", "commit": "not-a-sha"},
                }
            ]
            local_nested_path = write_json(base / "local-nested.json", local_nested)
            local_nested_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=base / "out-local-nested",
                    retained_roots=(fixture["retained_root"],),
                    pack_advisory_path=local_nested_path,
                )
            )
            self.assertFalse(local_nested_result.is_valid)
            self.assertIn(
                "invalid_repository", {error.code for error in local_nested_result.errors}
            )

            # Nested pin omitted from --approved-origins -> unapproved_origin
            unapproved_nested_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=base / "out-unapproved-nested",
                    retained_roots=(fixture["retained_root"],),
                    approved_origins_path=fixture["origins_path"],
                    pack_advisory_path=nested_advisory_path,
                )
            )
            self.assertFalse(unapproved_nested_result.is_valid)
            self.assertIn(
                "unapproved_origin", {error.code for error in unapproved_nested_result.errors}
            )

            # Nested pin missing required 'kind'
            no_kind_nested = json.loads(json.dumps(nested_advisory))
            del no_kind_nested["packs"][0]["choices"][0]["nested_pins"][0]["kind"]
            no_kind_path = write_json(base / "no-kind-nested.json", no_kind_nested)
            no_kind_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=base / "out-no-kind-nested",
                    retained_roots=(fixture["retained_root"],),
                    approved_origins_path=nested_origins_path,
                    pack_advisory_path=no_kind_path,
                )
            )
            self.assertFalse(no_kind_result.is_valid)
            self.assertIn("invalid_advisory", {error.code for error in no_kind_result.errors})

            # Self-referential nested pin -> dependency_cycle
            self_cycle = json.loads(json.dumps(base_choices))
            self_cycle["packs"][0]["choices"][0]["nested_pins"] = [
                {
                    "kind": "pack",
                    "id": "lantern-pack",
                    "version": "1.0.0",
                    "choice": "wick-only",
                    "reviewed_origin": {
                        "repository": REPO_URL,
                        "commit": COMMIT_PACK,
                        "subdir": "packs",
                    },
                }
            ]
            self_cycle_path = write_json(base / "self-cycle.json", self_cycle)
            self_cycle_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=base / "out-self-cycle",
                    retained_roots=(fixture["retained_root"],),
                    approved_origins_path=fixture["origins_path"],
                    pack_advisory_path=self_cycle_path,
                )
            )
            self.assertFalse(self_cycle_result.is_valid)
            self.assertIn("dependency_cycle", {error.code for error in self_cycle_result.errors})

            # Nested pin contradicts target pack settings
            bad_nested_settings = json.loads(json.dumps(nested_advisory))
            bad_nested_settings["packs"][0]["choices"][0]["nested_settings"] = {
                "sub-pack": {"sub_mode": "altered"}
            }
            bad_nested_settings_path = write_json(
                base / "bad-nested-settings.json", bad_nested_settings
            )
            bad_nested_settings_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=base / "out-bad-nested-settings",
                    retained_roots=(fixture["retained_root"],),
                    approved_origins_path=nested_origins_path,
                    pack_advisory_path=bad_nested_settings_path,
                )
            )
            self.assertFalse(bad_nested_settings_result.is_valid)
            self.assertIn(
                "invalid_advisory",
                {error.code for error in bad_nested_settings_result.errors},
            )

            # Nested pin id colliding with catalog mod id -> ambiguous_pack_id
            colliding_nested = json.loads(json.dumps(base_choices))
            colliding_nested["packs"][0]["choices"][0]["nested_pins"] = [
                {
                    "kind": "pack",
                    "id": "wick",
                    "version": "1.0.0",
                    "choice": "base",
                    "reviewed_origin": {
                        "repository": REPO_URL,
                        "commit": COMMIT_PACK,
                        "subdir": "packs",
                    },
                }
            ]
            colliding_nested_path = write_json(base / "colliding-nested.json", colliding_nested)
            colliding_nested_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=base / "out-colliding-nested",
                    retained_roots=(fixture["retained_root"],),
                    pack_advisory_path=colliding_nested_path,
                )
            )
            self.assertFalse(colliding_nested_result.is_valid)
            self.assertIn(
                "ambiguous_pack_id", {error.code for error in colliding_nested_result.errors}
            )

            # Two-pack nested cycle (lantern-pack -> sub-pack -> lantern-pack) -> dependency_cycle
            two_cycle = json.loads(json.dumps(nested_advisory))
            two_cycle["packs"][1]["choices"][0]["nested_pins"] = [
                {
                    "kind": "pack",
                    "id": "lantern-pack",
                    "version": "1.0.0",
                    "choice": "default",
                    "reviewed_origin": {
                        "repository": REPO_URL,
                        "commit": COMMIT_PACK,
                        "subdir": "packs",
                    },
                }
            ]
            two_cycle_path = write_json(base / "two-cycle.json", two_cycle)
            two_cycle_result = run_stage_offline_catalog(
                OfflineStageConfig(
                    catalog_path=fixture["catalog_path"],
                    output_dir=base / "out-two-cycle",
                    retained_roots=(fixture["retained_root"],),
                    approved_origins_path=nested_origins_path,
                    pack_advisory_path=two_cycle_path,
                )
            )
            self.assertFalse(two_cycle_result.is_valid)
            self.assertIn("dependency_cycle", {error.code for error in two_cycle_result.errors})


if __name__ == "__main__":
    unittest.main()
