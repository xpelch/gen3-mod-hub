from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from scripts.build_index import build_index
from scripts.legacy_projection import project_legacy
from scripts.validate_hub import (
    INDEX_FORMAT,
    MAX_CYCLE_DIAGNOSTIC_NODES,
    V2_FORMAT_VERSION,
    ValidationError,
    validate_manifest_file,
    validate_mod_manifest_file,
    validate_release_requires,
    validate_repository,
    validate_required_features,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
COMMIT_A = "1" * 40
COMMIT_B = "2" * 40
COMMIT_C = "3" * 40
SHA256_A = "a" * 64
SHA256_B = "b" * 64
SHA256_C = "c" * 64


def make_repo_url(mod_id: str) -> str:
    return f"https://example.invalid/{mod_id}.git"


def make_v1_manifest(mod_id: str, **overrides: object) -> dict[str, object]:
    manifest: dict[str, object] = {
        "schema_version": 1,
        "id": mod_id,
        "version": "1.0.0",
        "name": f"Mod {mod_id}",
        "description": f"Synthetic fixture for {mod_id}.",
        "authors": ["tester"],
        "repository": make_repo_url(mod_id),
        "commit": COMMIT_A,
        "subdir": f"mods/{mod_id}",
        "requires": [],
        "engine_min": "0.1.0",
        "tags": ["synthetic"],
        "sha256": SHA256_A,
    }
    manifest.update(overrides)
    return manifest


def make_active_release(
    mod_id: str,
    version: str = "1.0.0",
    **overrides: object,
) -> dict[str, object]:
    release: dict[str, object] = {
        "version": version,
        "status": "active",
        "repository": make_repo_url(mod_id),
        "commit": COMMIT_A,
        "subdir": f"mods/{mod_id}",
        "requires": [],
        "engine_min": "0.1.0",
        "sha256": SHA256_A,
    }
    release.update(overrides)
    return release


def make_withdrawn_release(
    version: str = "1.0.0",
    sha256: str = SHA256_A,
    **overrides: object,
) -> dict[str, object]:
    release: dict[str, object] = {
        "version": version,
        "status": "withdrawn",
        "sha256": sha256,
        "withdrawal": {
            "reason": "upstream_unavailable",
            "note": "Withdrawn for synthetic test.",
        },
    }
    release.update(overrides)
    return release


def make_v2_manifest(
    mod_id: str,
    releases: list[dict[str, object]],
    **overrides: object,
) -> dict[str, object]:
    manifest: dict[str, object] = {
        "schema_version": 2,
        "id": mod_id,
        "name": f"Mod {mod_id}",
        "description": f"Synthetic v2 fixture for {mod_id}.",
        "authors": ["tester"],
        "tags": ["synthetic"],
        "releases": releases,
    }
    manifest.update(overrides)
    return manifest


def write_json(path: Path, payload: dict[str, object]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, indent=2)
        handle.write("\n")
    return path


def write_manifest(repo_root: Path, mod_id: str, payload: dict[str, object]) -> Path:
    return write_json(repo_root / "mods" / f"{mod_id}.json", payload)


def make_approved_origins(*mod_ids: str) -> dict[str, dict[str, object]]:
    return {
        mod_id: {
            "source_kind": "git",
            "repository": make_repo_url(mod_id),
            "subdir": f"mods/{mod_id}",
        }
        for mod_id in mod_ids
    }


class CatalogVersionGraphFeasibilityTests(unittest.TestCase):
    def test_partial_release_cycle_is_rejected_even_when_unrelated_release_is_reachable(
        self,
    ) -> None:
        origins = make_approved_origins("mod-a", "mod-b")
        mod_a_payload = make_v2_manifest(
            "mod-a",
            [
                make_active_release(
                    "mod-a",
                    "1.0.0",
                    requires=[{"id": "mod-b", "range": ">=1.0.0"}],
                )
            ],
        )
        mod_b_payload = make_v2_manifest(
            "mod-b",
            [
                make_active_release(
                    "mod-b",
                    "0.9.0",
                    commit=COMMIT_A,
                    sha256=SHA256_A,
                    requires=[],
                ),
                make_active_release(
                    "mod-b",
                    "1.0.0",
                    commit=COMMIT_B,
                    sha256=SHA256_B,
                    requires=["mod-a"],
                ),
            ],
        )

        with tempfile.TemporaryDirectory() as outer_dir:
            outer = Path(outer_dir)
            origins_path = write_json(outer / "trusted" / "origins.json", origins)

            repo_forward = outer / "repo-forward"
            write_manifest(repo_forward, "mod-a", mod_a_payload)
            write_manifest(repo_forward, "mod-b", mod_b_payload)

            v1_out = outer / "out" / "index.json"
            v2_out = outer / "out" / "index.v2.json"
            result_forward = build_index(
                repo_forward,
                v1_out,
                v2_output_path=v2_out,
                approved_origins_path=origins_path,
            )

            self.assertFalse(result_forward.is_valid)
            self.assertEqual(
                [(error.path, error.code) for error in result_forward.errors],
                [("mods/mod-a.json", "dependency_cycle")],
            )
            self.assertIn("mod-a@1.0.0 -> mod-b@1.0.0 -> mod-a@1.0.0", result_forward.errors[0].message)
            self.assertFalse(v1_out.exists())
            self.assertFalse(v2_out.exists())

            repo_reverse = outer / "repo-reverse"
            write_manifest(repo_reverse, "mod-b", mod_b_payload)
            write_manifest(repo_reverse, "mod-a", mod_a_payload)
            result_reverse = validate_repository(
                repo_reverse,
                approved_origins_path=origins_path,
            )

            self.assertEqual(
                [error.format_line() for error in result_reverse.errors],
                [error.format_line() for error in result_forward.errors],
            )

    def test_indirect_dependency_into_partial_release_cycle_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as outer_dir:
            outer = Path(outer_dir)
            repo_root = outer / "repo"
            origins_path = write_json(
                outer / "trusted" / "origins.json",
                make_approved_origins("mod-a", "mod-b", "mod-c"),
            )
            write_manifest(
                repo_root,
                "mod-a",
                make_v2_manifest(
                    "mod-a",
                    [
                        make_active_release(
                            "mod-a",
                            "1.0.0",
                            requires=[{"id": "mod-b", "range": ">=1.0.0"}],
                        )
                    ],
                ),
            )
            write_manifest(
                repo_root,
                "mod-b",
                make_v2_manifest(
                    "mod-b",
                    [
                        make_active_release("mod-b", "0.9.0", requires=[]),
                        make_active_release(
                            "mod-b",
                            "1.0.0",
                            commit=COMMIT_B,
                            sha256=SHA256_B,
                            requires=[{"id": "mod-c", "range": ">=1.0.0"}],
                        ),
                    ],
                ),
            )
            write_manifest(
                repo_root,
                "mod-c",
                make_v2_manifest(
                    "mod-c",
                    [
                        make_active_release("mod-c", "0.9.0", requires=[]),
                        make_active_release(
                            "mod-c",
                            "1.0.0",
                            commit=COMMIT_C,
                            sha256=SHA256_C,
                            requires=[{"id": "mod-b", "range": ">=1.0.0"}],
                        ),
                    ],
                ),
            )

            result = validate_repository(repo_root, approved_origins_path=origins_path)

            self.assertFalse(result.is_valid)
            self.assertEqual(
                [(error.path, error.code) for error in result.errors],
                [("mods/mod-a.json", "dependency_cycle")],
            )
            self.assertIn("mod-b@1.0.0 -> mod-c@1.0.0 -> mod-b@1.0.0", result.errors[0].message)

    def test_unsatisfiable_transitive_release_chain_is_rejected_not_hidden_by_v1_exclusions(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as outer_dir:
            outer = Path(outer_dir)
            repo_root = outer / "repo"
            origins_path = write_json(
                outer / "trusted" / "origins.json",
                make_approved_origins("app", "mid", "leaf"),
            )
            write_manifest(
                repo_root,
                "app",
                make_v2_manifest(
                    "app",
                    [
                        make_active_release(
                            "app",
                            "1.0.0",
                            requires=[{"id": "mid", "range": ">=2.0.0"}],
                        )
                    ],
                ),
            )
            write_manifest(
                repo_root,
                "mid",
                make_v2_manifest(
                    "mid",
                    [
                        make_active_release("mid", "1.0.0", requires=[]),
                        make_active_release(
                            "mid",
                            "2.0.0",
                            commit=COMMIT_B,
                            sha256=SHA256_B,
                            requires=[{"id": "leaf", "range": ">=2.0.0"}],
                        ),
                    ],
                ),
            )
            write_manifest(
                repo_root,
                "leaf",
                make_v2_manifest("leaf", [make_active_release("leaf", "1.0.0", requires=[])]),
            )

            v1_out = outer / "out" / "index.json"
            v2_out = outer / "out" / "index.v2.json"
            result = build_index(
                repo_root,
                v1_out,
                v2_output_path=v2_out,
                approved_origins_path=origins_path,
            )

            self.assertFalse(result.is_valid)
            self.assertEqual(
                [(error.path, error.code) for error in result.errors],
                [("mods/app.json", "dangling_dependency")],
            )
            self.assertIn("mid >=2.0.0", result.errors[0].message)
            self.assertFalse(v1_out.exists())
            self.assertFalse(v2_out.exists())

    def test_mixed_per_release_unfeasibility_across_withdrawn_and_range_is_rejected(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as outer_dir:
            outer = Path(outer_dir)
            repo_root = outer / "repo"
            origins_path = write_json(
                outer / "trusted" / "origins.json",
                make_approved_origins("app", "mid", "retired"),
            )
            write_manifest(
                repo_root,
                "retired",
                make_v2_manifest("retired", [make_withdrawn_release("1.0.0")]),
            )
            write_manifest(
                repo_root,
                "mid",
                make_v2_manifest("mid", [make_active_release("mid", "1.0.0", requires=[])]),
            )
            write_manifest(
                repo_root,
                "app",
                make_v2_manifest(
                    "app",
                    [
                        make_active_release("app", "1.0.0", requires=["retired"]),
                        make_active_release(
                            "app",
                            "2.0.0",
                            commit=COMMIT_B,
                            sha256=SHA256_B,
                            requires=[{"id": "mid", "range": ">=2.0.0"}],
                        ),
                    ],
                ),
            )

            result = validate_repository(repo_root, approved_origins_path=origins_path)

            self.assertFalse(result.is_valid)
            self.assertEqual(
                [(error.path, error.code) for error in result.errors],
                [("mods/app.json", "dangling_dependency")],
            )

    def test_genuine_alternative_satisfying_dependency_release_is_permitted(self) -> None:
        with tempfile.TemporaryDirectory() as outer_dir:
            outer = Path(outer_dir)
            repo_root = outer / "repo"
            origins_path = write_json(
                outer / "trusted" / "origins.json",
                make_approved_origins("app", "mid", "leaf"),
            )
            write_manifest(
                repo_root,
                "app",
                make_v2_manifest(
                    "app",
                    [
                        make_active_release(
                            "app",
                            "1.0.0",
                            requires=[{"id": "mid", "range": ">=1.0.0"}],
                        )
                    ],
                ),
            )
            write_manifest(
                repo_root,
                "mid",
                make_v2_manifest(
                    "mid",
                    [
                        make_active_release("mid", "1.0.0", requires=[]),
                        make_active_release(
                            "mid",
                            "2.0.0",
                            commit=COMMIT_B,
                            sha256=SHA256_B,
                            requires=[{"id": "leaf", "range": ">=2.0.0"}],
                        ),
                    ],
                ),
            )
            write_manifest(
                repo_root,
                "leaf",
                make_v2_manifest("leaf", [make_active_release("leaf", "1.0.0", requires=[])]),
            )

            result = validate_repository(repo_root, approved_origins_path=origins_path)

            self.assertTrue(result.is_valid, [error.format_line() for error in result.errors])

    def test_genuine_alternative_release_on_requester_breaks_partial_cycle(self) -> None:
        with tempfile.TemporaryDirectory() as outer_dir:
            outer = Path(outer_dir)
            repo_root = outer / "repo"
            origins_path = write_json(
                outer / "trusted" / "origins.json",
                make_approved_origins("app", "mid"),
            )
            write_manifest(
                repo_root,
                "app",
                make_v2_manifest(
                    "app",
                    [
                        make_active_release(
                            "app",
                            "1.0.0",
                            requires=[{"id": "mid", "range": ">=2.0.0"}],
                        ),
                        make_active_release(
                            "app",
                            "2.0.0",
                            commit=COMMIT_B,
                            sha256=SHA256_B,
                            requires=[{"id": "mid", "range": ">=1.0.0,<2.0.0"}],
                        ),
                    ],
                ),
            )
            write_manifest(
                repo_root,
                "mid",
                make_v2_manifest(
                    "mid",
                    [
                        make_active_release("mid", "1.0.0", requires=[]),
                        make_active_release(
                            "mid",
                            "2.0.0",
                            commit=COMMIT_B,
                            sha256=SHA256_B,
                            requires=["app"],
                        ),
                    ],
                ),
            )

            result = validate_repository(repo_root, approved_origins_path=origins_path)

            self.assertTrue(result.is_valid, [error.format_line() for error in result.errors])

    def test_long_unavoidable_cycle_diagnostic_is_bounded_and_stable(self) -> None:
        cycle_size = MAX_CYCLE_DIAGNOSTIC_NODES + 3
        mod_ids = [f"ring-{index:02d}" for index in range(cycle_size)]
        with tempfile.TemporaryDirectory() as outer_dir:
            outer = Path(outer_dir)
            repo_root = outer / "repo"
            origins_path = write_json(
                outer / "trusted" / "origins.json",
                make_approved_origins(*mod_ids),
            )
            for index, mod_id in enumerate(mod_ids):
                next_id = mod_ids[(index + 1) % cycle_size]
                write_manifest(
                    repo_root,
                    mod_id,
                    make_v2_manifest(
                        mod_id,
                        [
                            make_active_release(
                                mod_id,
                                "1.0.0",
                                requires=[{"id": next_id, "range": ">=1.0.0"}],
                            )
                        ],
                    ),
                )

            result = validate_repository(repo_root, approved_origins_path=origins_path)

            self.assertFalse(result.is_valid)
            cycle_errors = [error for error in result.errors if error.code == "dependency_cycle"]
            self.assertEqual(len(cycle_errors), cycle_size)
            self.assertTrue(all("... (" in error.message for error in cycle_errors))


class V2SourceKindContractTests(unittest.TestCase):
    def test_v2_schema_allows_optional_git_source_kind_and_omits_permissions_and_conflicts(
        self,
    ) -> None:
        schema_path = REPO_ROOT / "schemas" / "hub-mod.v2.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))

        defs = schema["$defs"]
        self.assertEqual(defs["sourceKind"]["enum"], ["git"])

        active_release = defs["activeRelease"]
        self.assertIn("source_kind", active_release["properties"])
        self.assertEqual(active_release["properties"]["source_kind"], {"$ref": "#/$defs/sourceKind"})
        self.assertNotIn("source_kind", active_release["required"])
        self.assertNotIn("permissions", active_release["properties"])
        self.assertNotIn("conflicts", active_release["properties"])

        withdrawn_release = defs["withdrawnRelease"]
        self.assertNotIn("source_kind", withdrawn_release["properties"])

    def test_explicit_git_source_kind_matches_absent_and_preserves_immutability(self) -> None:
        with tempfile.TemporaryDirectory() as outer_dir:
            outer = Path(outer_dir)
            origins_path = write_json(
                outer / "trusted" / "origins.json",
                make_approved_origins("lantern"),
            )

            repo_implicit = outer / "repo-implicit"
            write_manifest(
                repo_implicit,
                "lantern",
                make_v2_manifest("lantern", [make_active_release("lantern", "1.0.0")]),
            )
            v1_implicit = outer / "out-implicit" / "index.json"
            v2_implicit = outer / "out-implicit" / "index.v2.json"
            result_implicit = build_index(
                repo_implicit,
                v1_implicit,
                v2_output_path=v2_implicit,
                approved_origins_path=origins_path,
            )
            self.assertTrue(
                result_implicit.is_valid,
                [error.format_line() for error in result_implicit.errors],
            )

            repo_explicit = outer / "repo-explicit"
            write_manifest(
                repo_explicit,
                "lantern",
                make_v2_manifest(
                    "lantern",
                    [make_active_release("lantern", "1.0.0", source_kind="git")],
                ),
            )
            v1_explicit = outer / "out-explicit" / "index.json"
            v2_explicit = outer / "out-explicit" / "index.v2.json"
            result_explicit = build_index(
                repo_explicit,
                v1_explicit,
                v2_output_path=v2_explicit,
                baseline_path=v2_implicit,
                approved_origins_path=origins_path,
            )
            self.assertTrue(
                result_explicit.is_valid,
                [error.format_line() for error in result_explicit.errors],
            )
            self.assertEqual(v2_explicit.read_bytes(), v2_implicit.read_bytes())
            self.assertEqual(v1_explicit.read_bytes(), v1_implicit.read_bytes())

            repo_tampered = outer / "repo-tampered"
            write_manifest(
                repo_tampered,
                "lantern",
                make_v2_manifest(
                    "lantern",
                    [
                        make_active_release(
                            "lantern",
                            "1.0.0",
                            source_kind="git",
                            sha256=SHA256_B,
                        )
                    ],
                ),
            )
            result_tampered = validate_repository(
                repo_tampered,
                baseline_path=v2_implicit,
                approved_origins_path=origins_path,
            )
            self.assertFalse(result_tampered.is_valid)
            self.assertIn("rewritten_history", {error.code for error in result_tampered.errors})

    def test_unsupported_source_kind_is_rejected_with_specific_error_code(self) -> None:
        for bad_kind in ("tarball", "archive", "", 123):
            with self.subTest(source_kind=bad_kind):
                with tempfile.TemporaryDirectory() as outer_dir:
                    outer = Path(outer_dir)
                    repo_root = outer / "repo"
                    origins_path = write_json(
                        outer / "trusted" / "origins.json",
                        make_approved_origins("lantern"),
                    )
                    write_manifest(
                        repo_root,
                        "lantern",
                        make_v2_manifest(
                            "lantern",
                            [make_active_release("lantern", "1.0.0", source_kind=bad_kind)],
                        ),
                    )
                    result = validate_repository(repo_root, approved_origins_path=origins_path)
                    codes = {error.code for error in result.errors}
                    self.assertFalse(result.is_valid)
                    self.assertIn("unsupported_source_kind", codes)
                    self.assertNotIn("unknown_field", codes)

    def test_withdrawn_source_kind_and_active_permissions_or_conflicts_remain_rejected(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as outer_dir:
            outer = Path(outer_dir)
            origins_path = write_json(
                outer / "trusted" / "origins.json",
                make_approved_origins("lantern"),
            )

            repo_withdrawn = outer / "repo-withdrawn"
            write_manifest(
                repo_withdrawn,
                "lantern",
                make_v2_manifest(
                    "lantern",
                    [make_withdrawn_release("1.0.0", source_kind="git")],
                ),
            )
            result_withdrawn = validate_repository(
                repo_withdrawn, approved_origins_path=origins_path
            )
            self.assertFalse(result_withdrawn.is_valid)
            self.assertIn(
                "withdrawn_live_locator",
                {error.code for error in result_withdrawn.errors},
            )

            for forbidden_field, forbidden_value in (
                ("permissions", ["network"]),
                ("conflicts", ["other-mod"]),
            ):
                with self.subTest(field=forbidden_field):
                    repo_extra = outer / f"repo-{forbidden_field}"
                    write_manifest(
                        repo_extra,
                        "lantern",
                        make_v2_manifest(
                            "lantern",
                            [
                                make_active_release(
                                    "lantern",
                                    "1.0.0",
                                    **{forbidden_field: forbidden_value},
                                )
                            ],
                        ),
                    )
                    result_extra = validate_repository(
                        repo_extra, approved_origins_path=origins_path
                    )
                    self.assertFalse(result_extra.is_valid)
                    self.assertIn("unknown_field", {error.code for error in result_extra.errors})


class LegacyV1CompatibilityTests(unittest.TestCase):
    def test_standalone_v1_accepts_legacy_semver_and_does_not_emit_v2_prereleases(self) -> None:
        valid_legacy_cases = (
            ("1.1.0-rc.1", "0.1.0"),
            ("1.0.0+b1", "0.1.0+build.1"),
            ("1.0.0-alpha.1+build.42", "0.2.0-beta.1"),
        )
        for version_text, engine_min_text in valid_legacy_cases:
            with self.subTest(version=version_text, engine_min=engine_min_text):
                with tempfile.TemporaryDirectory() as temp_dir:
                    repo_root = Path(temp_dir)
                    manifest_path = write_manifest(
                        repo_root,
                        "legacy-mod",
                        make_v1_manifest(
                            "legacy-mod",
                            version=version_text,
                            engine_min=engine_min_text,
                        ),
                    )

                    parsed_manifest, file_errors = validate_manifest_file(manifest_path, repo_root)
                    self.assertEqual(file_errors, [])
                    self.assertIsNotNone(parsed_manifest)
                    assert parsed_manifest is not None
                    self.assertEqual(parsed_manifest.version, version_text)
                    self.assertEqual(parsed_manifest.engine_min, engine_min_text)

                    repo_result = validate_repository(repo_root)
                    self.assertTrue(
                        repo_result.is_valid,
                        [error.format_line() for error in repo_result.errors],
                    )
                    self.assertEqual(len(repo_result.manifests), 1)
                    self.assertEqual(repo_result.manifests[0].version, version_text)
                    self.assertEqual(repo_result.history.mods, ())

        for invalid_semver in ("01.0.0", "1.0.0\n", "1.0.\u0660", "1.0.0-" + ("a" * 60)):
            with self.subTest(invalid_semver=invalid_semver):
                with tempfile.TemporaryDirectory() as temp_dir:
                    repo_root = Path(temp_dir)
                    write_manifest(
                        repo_root,
                        "legacy-bad",
                        make_v1_manifest("legacy-bad", version=invalid_semver),
                    )
                    result_bad = validate_repository(repo_root)
                    self.assertFalse(result_bad.is_valid)
                    self.assertIn("invalid_version", {error.code for error in result_bad.errors})

    def test_v2_mode_and_v2_emission_still_reject_prerelease_and_noncanonical_engine_min(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as outer_dir:
            outer = Path(outer_dir)
            origins_path = write_json(
                outer / "trusted" / "origins.json",
                make_approved_origins("legacy-pre", "legacy-eng", "v2-mod"),
            )

            repo_pre = outer / "repo-pre"
            manifest_pre = write_manifest(
                repo_pre,
                "legacy-pre",
                make_v1_manifest("legacy-pre", version="1.1.0-rc.1"),
            )
            mod_history, mod_errors = validate_mod_manifest_file(manifest_pre, repo_pre)
            self.assertIsNone(mod_history)
            self.assertIn("invalid_version", {error.code for error in mod_errors})

            v1_out = outer / "out-pre" / "index.json"
            v2_out = outer / "out-pre" / "index.v2.json"
            build_pre = build_index(
                repo_pre,
                v1_out,
                v2_output_path=v2_out,
                approved_origins_path=origins_path,
            )
            self.assertFalse(build_pre.is_valid)
            self.assertIn("invalid_version", {error.code for error in build_pre.errors})
            self.assertFalse(v1_out.exists())
            self.assertFalse(v2_out.exists())

            repo_eng = outer / "repo-eng"
            write_manifest(
                repo_eng,
                "legacy-eng",
                make_v1_manifest("legacy-eng", version="1.0.0", engine_min="0.1.0+b1"),
            )
            result_eng_v2 = validate_repository(
                repo_eng,
                require_v2=True,
                approved_origins_path=origins_path,
            )
            self.assertFalse(result_eng_v2.is_valid)
            self.assertIn("invalid_engine_min", {error.code for error in result_eng_v2.errors})

            repo_mixed = outer / "repo-mixed"
            write_manifest(
                repo_mixed,
                "legacy-pre",
                make_v1_manifest("legacy-pre", version="1.1.0-rc.1"),
            )
            write_manifest(
                repo_mixed,
                "v2-mod",
                make_v2_manifest("v2-mod", [make_active_release("v2-mod", "1.0.0")]),
            )
            result_mixed = validate_repository(repo_mixed, approved_origins_path=origins_path)
            self.assertFalse(result_mixed.is_valid)
            self.assertIn("invalid_version", {error.code for error in result_mixed.errors})

            repo_v2_pre = outer / "repo-v2-pre"
            write_manifest(
                repo_v2_pre,
                "v2-mod",
                make_v2_manifest(
                    "v2-mod",
                    [make_active_release("v2-mod", "1.1.0-rc.1", engine_min="0.1.0+b1")],
                ),
            )
            result_v2_pre = validate_repository(repo_v2_pre, approved_origins_path=origins_path)
            codes_v2_pre = {error.code for error in result_v2_pre.errors}
            self.assertFalse(result_v2_pre.is_valid)
            self.assertIn("invalid_version", codes_v2_pre)
            self.assertIn("invalid_engine_min", codes_v2_pre)

    def test_canonical_v1_manifest_populates_history_and_passes_v2_emission(self) -> None:
        with tempfile.TemporaryDirectory() as outer_dir:
            outer = Path(outer_dir)
            repo_root = outer / "repo"
            origins_path = write_json(
                outer / "trusted" / "origins.json",
                make_approved_origins("canon-mod"),
            )
            write_manifest(
                repo_root,
                "canon-mod",
                make_v1_manifest("canon-mod", version="1.0.0", engine_min="0.1.0"),
            )

            standalone = validate_repository(repo_root)
            self.assertTrue(
                standalone.is_valid,
                [error.format_line() for error in standalone.errors],
            )
            self.assertEqual(len(standalone.history.mods), 1)
            self.assertEqual(standalone.history.mods[0].releases[0].version, "1.0.0")

            v1_out = outer / "out" / "index.json"
            v2_out = outer / "out" / "index.v2.json"
            built = build_index(
                repo_root,
                v1_out,
                v2_output_path=v2_out,
                approved_origins_path=origins_path,
            )
            self.assertTrue(built.is_valid, [error.format_line() for error in built.errors])
            self.assertTrue(v1_out.exists())
            self.assertTrue(v2_out.exists())


class V2RequirementsAndLegacyProjectionTests(unittest.TestCase):
    def test_ranged_requires_validation_accepts_valid_and_rejects_invalid_entries(self) -> None:
        valid_errors: list[ValidationError] = []
        parsed = validate_release_requires(
            [
                "core-lib",
                {"id": "wick", "range": ">=1.0.0,<2.0.0"},
                {"id": "spark", "range": "=1.2.3"},
                {"id": "glow", "range": "*"},
            ],
            "lantern",
            "mods/lantern.json",
            valid_errors,
        )
        self.assertEqual(valid_errors, [])
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(len(parsed), 4)

        invalid_cases: list[tuple[list[object], str]] = [
            ([{"id": "wick", "range": ">1.0.0,<1.0.1"}], "invalid_range"),
            ([{"id": "wick", "range": ">=2.0.0,<1.0.0"}], "invalid_range"),
            (["wick", {"id": "wick", "range": ">=1.0.0"}], "duplicate_entry"),
            ([{"id": "lantern", "range": ">=1.0.0"}], "self_dependency"),
            ([{"id": "wick"}], "missing_field"),
            ([{"id": "wick", "range": ">=1.0.0", "extra": True}], "unknown_field"),
            ([{"id": "pokemon", "range": ">=1.0.0"}], "reserved_id"),
            (
                [{"id": "wick", "range": ", ".join([">=1.0.0"] * 9)}],
                "invalid_range",
            ),
            ([{"id": "wick", "range": ">=1.0.\u0660"}], "invalid_range"),
        ]
        for raw_requires, expected_code in invalid_cases:
            with self.subTest(raw_requires=raw_requires, expected_code=expected_code):
                case_errors: list[ValidationError] = []
                validate_release_requires(
                    raw_requires,
                    "lantern",
                    "mods/lantern.json",
                    case_errors,
                )
                self.assertIn(expected_code, {error.code for error in case_errors})

    def test_required_features_validation_accepts_empty_and_supported_and_rejects_bad(
        self,
    ) -> None:
        empty_errors: list[ValidationError] = []
        self.assertEqual(
            validate_required_features([], "mods/lantern.json", empty_errors),
            (),
        )
        self.assertEqual(empty_errors, [])

        supported_errors: list[ValidationError] = []
        self.assertEqual(
            validate_required_features(
                ["content.format.1", "content.format.3"],
                "mods/lantern.json",
                supported_errors,
            ),
            ("content.format.1", "content.format.3"),
        )
        self.assertEqual(supported_errors, [])

        bad_cases: list[tuple[object, str]] = [
            (["content.format.4"], "unsupported_required_feature"),
            (["lua.combat.v2"], "unsupported_required_feature"),
            (["content.format.3", "content.format.3"], "duplicate_entry"),
            (["Content.Format.3"], "invalid_required_feature"),
            ([f"feat.{index}" for index in range(17)], "too_many_items"),
        ]
        for raw_features, expected_code in bad_cases:
            with self.subTest(raw_features=raw_features, expected_code=expected_code):
                case_errors: list[ValidationError] = []
                validate_required_features(raw_features, "mods/lantern.json", case_errors)
                self.assertIn(expected_code, {error.code for error in case_errors})

    def test_legacy_projection_handles_required_features_and_structured_requires(self) -> None:
        v2_history: dict[str, object] = {
            "format": INDEX_FORMAT,
            "format_version": V2_FORMAT_VERSION,
            "mods": [
                {
                    "id": "compat-empty",
                    "name": "Compat Empty",
                    "description": "Empty required_features stays v1-representable.",
                    "tags": ["synthetic"],
                    "releases": [
                        make_active_release(
                            "compat-empty",
                            "1.0.0",
                            required_features=[],
                        )
                    ],
                },
                {
                    "id": "feature-only",
                    "name": "Feature Only",
                    "description": "Requires content.format.3.",
                    "tags": ["synthetic"],
                    "releases": [
                        make_active_release(
                            "feature-only",
                            "1.0.0",
                            required_features=["content.format.3"],
                        )
                    ],
                },
                {
                    "id": "feature-invalid",
                    "name": "Feature Invalid",
                    "description": "Malformed and duplicate required_features.",
                    "tags": ["synthetic"],
                    "releases": [
                        make_active_release(
                            "feature-invalid",
                            "1.0.0",
                            required_features=["Bad!", "content.format.3", "content.format.3"],
                        )
                    ],
                },
                {
                    "id": "ranged-app",
                    "name": "Ranged App",
                    "description": "Uses v2 ranged requires.",
                    "tags": ["synthetic"],
                    "releases": [
                        make_active_release(
                            "ranged-app",
                            "1.0.0",
                            requires=[{"id": "compat-empty", "range": ">=1.0.0,<2.0.0"}],
                        )
                    ],
                },
                {
                    "id": "ranged-consumer",
                    "name": "Ranged Consumer",
                    "description": "Depends on ranged-app.",
                    "tags": ["synthetic"],
                    "releases": [
                        make_active_release(
                            "ranged-consumer",
                            "1.0.0",
                            requires=["ranged-app"],
                        )
                    ],
                },
                {
                    "id": "malformed-req",
                    "name": "Malformed Req",
                    "description": "Malformed structured requires objects.",
                    "tags": ["synthetic"],
                    "releases": [
                        make_active_release(
                            "malformed-req",
                            "1.0.0",
                            requires=[
                                {"id": "compat-empty"},
                                {"id": "compat-empty", "range": ">=1.0.0", "extra": True},
                            ],
                        )
                    ],
                },
            ],
        }

        v1_index, exclusions = project_legacy(v2_history)
        projected_ids = [entry["id"] for entry in v1_index["mods"]]  # type: ignore[index]

        self.assertEqual(projected_ids, ["compat-empty"])
        self.assertTrue(
            any(
                "feature-only@1.0.0 [unrepresentable_required_feature]" in item
                for item in exclusions
            )
        )
        self.assertTrue(
            any(
                "feature-invalid@1.0.0 [invalid_required_feature]" in item
                for item in exclusions
            )
        )
        self.assertTrue(
            any("feature-invalid@1.0.0 [duplicate_entry]" in item for item in exclusions)
        )
        self.assertTrue(
            any(
                "ranged-app@1.0.0 [unrepresentable_version_constraint]" in item
                for item in exclusions
            )
        )
        self.assertTrue(
            any("ranged-consumer@1.0.0 [excluded_dependency]" in item for item in exclusions)
        )
        self.assertTrue(
            any("malformed-req@1.0.0 [invalid_requires]" in item for item in exclusions)
        )
        self.assertTrue(
            any("malformed-req@1.0.0 [unrepresentable_field]" in item for item in exclusions)
        )


if __name__ == "__main__":
    unittest.main()
