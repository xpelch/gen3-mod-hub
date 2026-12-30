from __future__ import annotations

import copy
import hashlib
import itertools
import json
from pathlib import Path
import random
import tempfile
import unittest

from scripts.build_index import build_index, render_index_json
from scripts.legacy_projection import project_legacy, render_legacy_index_json
from scripts.validate_hub import (
    HubManifest,
    _validate_dependency_graph,
    validate_repository,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
EXPECTED_FROZEN_INDEX_SIZE = 11415
EXPECTED_FROZEN_INDEX_SHA256 = (
    "7e2f98a440f413b731561517c0bf87f18947b63f196f94a1a5ba43d2c8069eae"
)

COMMIT_A = "64610464e21adc7c17c086af2ea8c9a93384fe34"
COMMIT_B = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
SHA256_A = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
SHA256_B = "fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210"
SHA256_C = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"


def make_release(
    version: str = "1.0.0",
    *,
    status: str = "active",
    requires_mods: list[object] | None = None,
    subdir: str | None = "mods/sample",
    sha256: str = SHA256_A,
    commit: str = COMMIT_A,
    engine_min: str = "0.1.0",
    **extra: object,
) -> dict[str, object]:
    release: dict[str, object] = {
        "status": status,
        "version": version,
        "sha256": sha256,
    }
    if status == "active":
        release["repository"] = "https://github.com/xpelch/gen3-mods"
        release["commit"] = commit
        if subdir is not None:
            release["subdir"] = subdir
        release["engine_min"] = engine_min
        release["requires_mods"] = [] if requires_mods is None else list(requires_mods)
    release.update(extra)
    return release


def make_mod(
    mod_id: str,
    releases: list[dict[str, object]],
    *,
    name: str | None = None,
    description: str | None = None,
    authors: list[str] | None = None,
    tags: list[str] | None = None,
    **extra: object,
) -> dict[str, object]:
    entry: dict[str, object] = {
        "id": mod_id,
        "name": name if name is not None else f"Mod {mod_id}",
        "description": (
            description if description is not None else f"Description for {mod_id}."
        ),
        "authors": ["xpelch"] if authors is None else list(authors),
        "tags": ["mechanics"] if tags is None else list(tags),
        "releases": releases,
    }
    entry.update(extra)
    return entry


def make_history(mods: list[dict[str, object]]) -> dict[str, object]:
    return {
        "format": "gen3-mod-hub-history",
        "format_version": 2,
        "mods": mods,
    }


def _v1_manifests_from_index(
    v1_index: dict[str, object],
) -> tuple[dict[str, HubManifest], dict[str, str]]:
    manifests_by_id: dict[str, HubManifest] = {}
    manifest_paths: dict[str, str] = {}
    mods = v1_index["mods"]
    assert isinstance(mods, list)
    for entry in mods:
        assert isinstance(entry, dict)
        mod_id = str(entry["id"])
        manifest = HubManifest(
            schema_version=1,
            mod_id=mod_id,
            version=str(entry["version"]),
            name=str(entry["name"]),
            description=str(entry["description"]),
            authors=("xpelch",),
            repository=str(entry["repository"]),
            commit=str(entry["commit"]),
            subdir=str(entry["subdir"]) if "subdir" in entry else None,
            requires=tuple(str(dep) for dep in entry["requires"]),
            engine_min=str(entry["engine_min"]),
            tags=tuple(str(tag) for tag in entry["tags"]),
            sha256=str(entry["sha256"]),
        )
        manifests_by_id[mod_id] = manifest
        manifest_paths[mod_id] = f"mods/{mod_id}.json"
    return manifests_by_id, manifest_paths


def _history_from_pinned_v1_manifests(mods_dir: Path) -> dict[str, object]:
    mods: list[dict[str, object]] = []
    for manifest_path in sorted(mods_dir.glob("*.json")):
        with manifest_path.open("r", encoding="utf-8") as handle:
            raw = json.load(handle)
        release: dict[str, object] = {
            "status": "active",
            "version": raw["version"],
            "sha256": raw["sha256"],
            "repository": raw["repository"],
            "commit": raw["commit"],
            "engine_min": raw["engine_min"],
            "requires_mods": list(raw["requires"]),
        }
        if "subdir" in raw:
            release["subdir"] = raw["subdir"]
        mods.append(
            {
                "id": raw["id"],
                "name": raw["name"],
                "description": raw["description"],
                "authors": list(raw["authors"]),
                "tags": list(raw["tags"]),
                "releases": [release],
            }
        )
    return make_history(mods)


class LegacyProjectionTests(unittest.TestCase):
    def test_ac04_pinned_v1_pointers_match_frozen_index_bytes_and_pass_v1_validator(
        self,
    ) -> None:
        history = _history_from_pinned_v1_manifests(REPO_ROOT / "mods")
        snapshot = copy.deepcopy(history)

        v1_index, exclusions = project_legacy(history)

        self.assertEqual(history, snapshot)
        self.assertEqual(exclusions, [])

        rendered_bytes = render_legacy_index_json(v1_index).encode("utf-8")
        frozen_bytes = (REPO_ROOT / "dist" / "index.json").read_bytes()
        self.assertEqual(len(rendered_bytes), EXPECTED_FROZEN_INDEX_SIZE)
        self.assertEqual(
            hashlib.sha256(rendered_bytes).hexdigest(),
            EXPECTED_FROZEN_INDEX_SHA256,
        )
        self.assertEqual(rendered_bytes, frozen_bytes)

        manifests_by_id, manifest_paths = _v1_manifests_from_index(v1_index)
        self.assertEqual(_validate_dependency_graph(manifests_by_id, manifest_paths), [])
        self.assertEqual(
            render_index_json(tuple(manifests_by_id.values())).encode("utf-8"),
            frozen_bytes,
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            temp_root = Path(temp_dir)
            mods_dir = temp_root / "mods"
            mods_dir.mkdir()
            for entry in v1_index["mods"]:
                manifest_payload = {
                    "schema_version": 1,
                    "id": entry["id"],
                    "version": entry["version"],
                    "name": entry["name"],
                    "description": entry["description"],
                    "authors": ["xpelch"],
                    "repository": entry["repository"],
                    "commit": entry["commit"],
                    "requires": list(entry["requires"]),
                    "engine_min": entry["engine_min"],
                    "tags": list(entry["tags"]),
                    "sha256": entry["sha256"],
                }
                if "subdir" in entry:
                    manifest_payload["subdir"] = entry["subdir"]
                target = mods_dir / f"{entry['id']}.json"
                with target.open("w", encoding="utf-8", newline="\n") as handle:
                    json.dump(manifest_payload, handle, indent=2)

            validation = validate_repository(temp_root)
            self.assertTrue(
                validation.is_valid,
                [error.format_line() for error in validation.errors],
            )
            rebuilt_path = temp_root / "dist" / "index.json"
            build_result = build_index(temp_root, rebuilt_path)
            self.assertTrue(build_result.is_valid)
            self.assertEqual(rebuilt_path.read_bytes(), frozen_bytes)

    def test_ac04_dot_subdir_and_nested_git_origin_are_projected_losslessly(
        self,
    ) -> None:
        history = make_history(
            [
                make_mod(
                    "root-mod",
                    [make_release("1.0.0", subdir=".")],
                ),
                make_mod(
                    "nested-origin-mod",
                    [
                        {
                            "status": "active",
                            "version": "1.0.0",
                            "sha256": SHA256_B,
                            "origin": {
                                "kind": "git",
                                "repository": "https://github.com/xpelch/gen3-mods",
                                "commit": COMMIT_B,
                                "subdir": "mods/nested-origin-mod",
                            },
                            "engine_min": "0.1.0",
                            "requires_mods": ["root-mod"],
                            "permissions": [],
                            "conflicts": [],
                            "engine_max": None,
                            "requires_versions": {},
                        }
                    ],
                ),
            ]
        )

        v1_index, exclusions = project_legacy(history)

        self.assertEqual(exclusions, [])
        self.assertEqual(
            [entry["id"] for entry in v1_index["mods"]],
            ["nested-origin-mod", "root-mod"],
        )
        self.assertEqual(v1_index["mods"][0]["subdir"], "mods/nested-origin-mod")
        self.assertNotIn("subdir", v1_index["mods"][1])

    def test_ac01_excludes_unrepresentable_semantics_without_mutating_history(
        self,
    ) -> None:
        cases = [
            (
                "perm-mod",
                make_release("1.0.0", permissions=["filesystem_write"]),
                "unrepresentable_permission",
            ),
            (
                "conflict-mod",
                make_release("1.0.0", conflicts=["other-mod"]),
                "unrepresentable_conflict",
            ),
            (
                "range-mod",
                make_release("1.0.0", requires_mods=["core >=1.0.0"]),
                "unrepresentable_version_constraint",
            ),
            (
                "structured-req-mod",
                make_release(
                    "1.0.0",
                    requires=[{"id": "core", "range": ">=1.0.0, <2.0.0"}],
                ),
                "unrepresentable_version_constraint",
            ),
            (
                "engine-max-mod",
                make_release("1.0.0", engine_max="0.2.0"),
                "unrepresentable_version_constraint",
            ),
            (
                "tarball-mod",
                make_release("1.0.0", source_kind="tarball"),
                "unrepresentable_source_kind",
            ),
            (
                "archive-origin-mod",
                {
                    "status": "active",
                    "version": "1.0.0",
                    "sha256": SHA256_A,
                    "origin": {
                        "kind": "archive",
                        "url": "https://example.com/mod.tar.gz",
                    },
                    "engine_min": "0.1.0",
                    "requires_mods": [],
                },
                "unrepresentable_source_kind",
            ),
            (
                "unknown-tech-mod",
                make_release("1.0.0", flag_budget=24),
                "unrepresentable_field",
            ),
            (
                "prerelease-mod",
                make_release("1.1.0-rc.1"),
                "invalid_version",
            ),
            (
                "build-meta-mod",
                make_release("1.0.0+b1"),
                "invalid_version",
            ),
            (
                "leading-zero-mod",
                make_release("01.0.0"),
                "invalid_version",
            ),
            (
                "oversized-version-mod",
                make_release("1.0." + ("9" * 30)),
                "invalid_version",
            ),
            (
                "uint64-overflow-mod",
                make_release("18446744073709551616.0.0"),
                "invalid_version",
            ),
            (
                "prerelease-engine-mod",
                make_release("1.0.0", engine_min="0.1.0-alpha.1"),
                "invalid_engine_min",
            ),
        ]
        for mod_id, release, expected_code in cases:
            with self.subTest(mod_id=mod_id, expected_code=expected_code):
                history = make_history([make_mod(mod_id, [release])])
                snapshot = copy.deepcopy(history)

                v1_index, exclusions = project_legacy(history)

                self.assertEqual(history, snapshot)
                self.assertEqual(v1_index["mods"], [])
                self.assertEqual(
                    set(v1_index.keys()),
                    {"format", "format_version", "mods"},
                )
                self.assertTrue(
                    any(
                        f"{mod_id}@" in reason and f"[{expected_code}]" in reason
                        for reason in exclusions
                    ),
                    f"Expected [{expected_code}] in {exclusions!r}",
                )

    def test_ac02_three_mod_chain_with_incompatible_leaf_excludes_all_dependents(
        self,
    ) -> None:
        history = make_history(
            [
                make_mod("top-app", [make_release("1.0.0", requires_mods=["mid-lib"])]),
                make_mod("mid-lib", [make_release("1.0.0", requires_mods=["leaf-core"])]),
                make_mod(
                    "leaf-core",
                    [make_release("1.0.0", permissions=["network"])],
                ),
                make_mod("unrelated-ok", [make_release("1.0.0")]),
            ]
        )

        v1_index, exclusions = project_legacy(history)

        self.assertEqual([entry["id"] for entry in v1_index["mods"]], ["unrelated-ok"])
        self.assertEqual(exclusions, sorted(exclusions))
        self.assertTrue(
            any("leaf-core@1.0.0 [unrepresentable_permission]" in r for r in exclusions)
        )
        self.assertTrue(
            any("mid-lib@1.0.0 [excluded_dependency]" in r for r in exclusions)
        )
        self.assertTrue(
            any("top-app@1.0.0 [excluded_dependency]" in r for r in exclusions)
        )
        manifests_by_id, manifest_paths = _v1_manifests_from_index(v1_index)
        self.assertEqual(_validate_dependency_graph(manifests_by_id, manifest_paths), [])

    def test_ac02_three_mod_chain_with_missing_or_withdrawn_leaf_excludes_chain(
        self,
    ) -> None:
        missing_history = make_history(
            [
                make_mod("top-app", [make_release("1.0.0", requires_mods=["mid-lib"])]),
                make_mod("mid-lib", [make_release("1.0.0", requires_mods=["ghost-leaf"])]),
            ]
        )
        v1_missing, missing_reasons = project_legacy(missing_history)
        self.assertEqual(v1_missing["mods"], [])
        self.assertTrue(
            any("mid-lib@1.0.0 [missing_dependency]" in r for r in missing_reasons)
        )
        self.assertTrue(
            any("top-app@1.0.0 [excluded_dependency]" in r for r in missing_reasons)
        )

        withdrawn_history = make_history(
            [
                make_mod("top-app", [make_release("1.0.0", requires_mods=["mid-lib"])]),
                make_mod("mid-lib", [make_release("1.0.0", requires_mods=["lantern"])]),
                make_mod(
                    "lantern",
                    [make_release("1.0.0", status="withdrawn", sha256=SHA256_C)],
                ),
            ]
        )
        v1_withdrawn, withdrawn_reasons = project_legacy(withdrawn_history)
        self.assertEqual(v1_withdrawn["mods"], [])
        self.assertTrue(
            any("lantern@1.0.0 [withdrawn]" in r for r in withdrawn_reasons)
        )
        self.assertTrue(
            any("mid-lib@1.0.0 [withdrawn_dependency]" in r for r in withdrawn_reasons)
        )
        self.assertTrue(
            any("top-app@1.0.0 [excluded_dependency]" in r for r in withdrawn_reasons)
        )

    def test_ac03_mixed_releases_fallback_numeric_order_and_shuffle_invariance(
        self,
    ) -> None:
        base_mods = [
            make_mod(
                "lantern",
                [
                    make_release("1.0.0", status="withdrawn", sha256=SHA256_A),
                    make_release("1.2.0", sha256=SHA256_B),
                    make_release("1.10.0", sha256=SHA256_C),
                    make_release(
                        "2.0.0",
                        sha256=SHA256_A,
                        permissions=["network"],
                    ),
                ],
            ),
            make_mod(
                "client-pack",
                [
                    make_release(
                        "1.0.0",
                        requires_mods=["lantern"],
                        sha256=SHA256_B,
                    ),
                    make_release(
                        "2.0.0",
                        requires_mods=["missing-successor"],
                        sha256=SHA256_C,
                    ),
                ],
            ),
        ]

        baseline_index, baseline_exclusions = project_legacy(make_history(base_mods))

        self.assertEqual(
            [(entry["id"], entry["version"]) for entry in baseline_index["mods"]],
            [("client-pack", "1.0.0"), ("lantern", "1.10.0")],
        )
        self.assertEqual(baseline_index["mods"][1]["sha256"], SHA256_C)
        self.assertTrue(
            any("lantern@1.0.0 [withdrawn]" in r for r in baseline_exclusions)
        )
        self.assertTrue(
            any(
                "lantern@2.0.0 [unrepresentable_permission]" in r
                for r in baseline_exclusions
            )
        )
        self.assertTrue(
            any(
                "client-pack@2.0.0 [missing_dependency]" in r
                for r in baseline_exclusions
            )
        )

        rng = random.Random(20261216)
        for _ in range(12):
            shuffled_mods = copy.deepcopy(base_mods)
            rng.shuffle(shuffled_mods)
            for mod_entry in shuffled_mods:
                releases = mod_entry["releases"]
                assert isinstance(releases, list)
                rng.shuffle(releases)
            projected, exclusions = project_legacy(make_history(shuffled_mods))
            self.assertEqual(
                render_legacy_index_json(projected),
                render_legacy_index_json(baseline_index),
            )
            self.assertEqual(exclusions, baseline_exclusions)

    def test_cyclic_dependencies_and_fallback_are_handled_deterministically(
        self,
    ) -> None:
        unbreakable = make_history(
            [
                make_mod("cyc-a", [make_release("1.0.0", requires_mods=["cyc-b"])]),
                make_mod("cyc-b", [make_release("1.0.0", requires_mods=["cyc-a"])]),
                make_mod("dep-c", [make_release("1.0.0", requires_mods=["cyc-a"])]),
                make_mod("safe-d", [make_release("1.0.0")]),
            ]
        )
        v1_unbreakable, reasons_unbreakable = project_legacy(unbreakable)
        self.assertEqual([entry["id"] for entry in v1_unbreakable["mods"]], ["safe-d"])
        self.assertTrue(
            any("cyc-a@1.0.0 [dependency_cycle]" in r for r in reasons_unbreakable)
        )
        self.assertTrue(
            any("cyc-b@1.0.0 [dependency_cycle]" in r for r in reasons_unbreakable)
        )
        self.assertTrue(
            any("dep-c@1.0.0 [excluded_dependency]" in r for r in reasons_unbreakable)
        )

        asymmetric = make_history(
            [
                make_mod(
                    "alpha",
                    [
                        make_release("1.0.0", requires_mods=[]),
                        make_release("2.0.0", requires_mods=["beta"]),
                    ],
                ),
                make_mod(
                    "beta",
                    [
                        make_release("1.0.0", requires_mods=["alpha"]),
                        make_release("2.0.0", requires_mods=["alpha"]),
                    ],
                ),
            ]
        )
        v1_asym, reasons_asym = project_legacy(asymmetric)
        self.assertEqual(
            [(entry["id"], entry["version"]) for entry in v1_asym["mods"]],
            [("alpha", "1.0.0"), ("beta", "2.0.0")],
        )
        self.assertEqual(
            reasons_asym,
            [
                "alpha@2.0.0 [dependency_cycle]: dependency on 'beta' creates an unavoidable dependency cycle"
            ],
        )

        symmetric_mods = [
            make_mod(
                "alpha",
                [
                    make_release("1.0.0", requires_mods=[]),
                    make_release("2.0.0", requires_mods=["beta"]),
                ],
            ),
            make_mod(
                "beta",
                [
                    make_release("1.0.0", requires_mods=[]),
                    make_release("2.0.0", requires_mods=["alpha"]),
                ],
            ),
        ]
        for mod_perm in itertools.permutations(symmetric_mods):
            v1_sym, reasons_sym = project_legacy(
                make_history([copy.deepcopy(item) for item in mod_perm])
            )
            self.assertEqual(
                [(entry["id"], entry["version"]) for entry in v1_sym["mods"]],
                [("alpha", "2.0.0"), ("beta", "1.0.0")],
            )
            self.assertTrue(
                any("beta@2.0.0 [dependency_cycle]" in r for r in reasons_sym)
            )
            manifests_by_id, manifest_paths = _v1_manifests_from_index(v1_sym)
            self.assertEqual(
                _validate_dependency_graph(manifests_by_id, manifest_paths), []
            )

        self_dep = make_history(
            [
                make_mod(
                    "loop-mod",
                    [
                        make_release("1.0.0", requires_mods=[]),
                        make_release("2.0.0", requires_mods=["loop-mod"]),
                    ],
                )
            ]
        )
        v1_self, reasons_self = project_legacy(self_dep)
        self.assertEqual(
            [(entry["id"], entry["version"]) for entry in v1_self["mods"]],
            [("loop-mod", "1.0.0")],
        )
        self.assertTrue(
            any("loop-mod@2.0.0 [self_dependency]" in r for r in reasons_self)
        )

    def test_duplicate_mod_ids_and_duplicate_release_versions_fail_closed(self) -> None:
        dup_mod_history = make_history(
            [
                make_mod("dup-core", [make_release("1.0.0")]),
                make_mod("dup-core", [make_release("1.1.0")]),
                make_mod("dep-on-dup", [make_release("1.0.0", requires_mods=["dup-core"])]),
                make_mod("healthy", [make_release("1.0.0")]),
            ]
        )
        v1_dup_mod, reasons_dup_mod = project_legacy(dup_mod_history)
        self.assertEqual([entry["id"] for entry in v1_dup_mod["mods"]], ["healthy"])
        self.assertTrue(
            any("dup-core [duplicate_mod_id]" in r for r in reasons_dup_mod)
        )
        self.assertTrue(
            any("dep-on-dup@1.0.0 [excluded_dependency]" in r for r in reasons_dup_mod)
        )

        reclaimed_tombstone_history = make_history(
            [
                make_mod(
                    "lantern",
                    [
                        make_release("1.0.0", sha256=SHA256_A),
                        make_release("1.1.0", status="withdrawn", sha256=SHA256_B),
                        make_release("1.1.0", status="active", sha256=SHA256_C),
                    ],
                ),
                make_mod("consumer", [make_release("1.0.0", requires_mods=["lantern"])]),
            ]
        )
        v1_reclaim, reasons_reclaim = project_legacy(reclaimed_tombstone_history)
        self.assertEqual(v1_reclaim["mods"], [])
        self.assertTrue(
            any("lantern@1.1.0 [duplicate_release_version]" in r for r in reasons_reclaim)
        )
        self.assertTrue(
            any("consumer@1.0.0 [excluded_dependency]" in r for r in reasons_reclaim)
        )

        dup_req_release = make_history(
            [
                make_mod("base", [make_release("1.0.0")]),
                make_mod(
                    "consumer",
                    [
                        make_release("1.0.0", requires_mods=["base"]),
                        make_release("2.0.0", requires_mods=["base", "base"]),
                    ],
                ),
            ]
        )
        v1_dup_req, reasons_dup_req = project_legacy(dup_req_release)
        self.assertEqual(
            [(entry["id"], entry["version"]) for entry in v1_dup_req["mods"]],
            [("base", "1.0.0"), ("consumer", "1.0.0")],
        )
        self.assertTrue(
            any("consumer@2.0.0 [duplicate_entry]" in r for r in reasons_dup_req)
        )

    def test_boundary_validation_and_output_isolation(self) -> None:
        with self.assertRaises(ValueError):
            project_legacy({"format_version": 1, "mods": []})
        with self.assertRaises(ValueError):
            project_legacy({"format_version": True, "mods": []})
        with self.assertRaises(ValueError):
            project_legacy({"format_version": 2, "mods": "not-a-list"})

        empty_v1, empty_reasons = project_legacy(make_history([]))
        self.assertEqual(
            empty_v1,
            {"format": "gen3-mod-hub-index", "format_version": 1, "mods": []},
        )
        self.assertEqual(empty_reasons, [])

        history = make_history(
            [
                make_mod("engine", [make_release("1.0.0")]),
                make_mod("core", [make_release("1.0.0")]),
            ]
        )
        v1_index, reasons = project_legacy(history)
        self.assertEqual([entry["id"] for entry in v1_index["mods"]], ["core"])
        self.assertTrue(any("engine [reserved_id]" in r for r in reasons))

        v1_index["mods"][0]["tags"].append("mutated-in-output")
        self.assertEqual(history["mods"][1]["tags"], ["mechanics"])

    def test_three_mod_cycle_preserves_single_release_member_via_fallback(
        self,
    ) -> None:
        mods = [
            make_mod(
                "alpha",
                [
                    make_release("1.0.0", requires_mods=[]),
                    make_release("2.0.0", requires_mods=["beta"]),
                ],
            ),
            make_mod(
                "beta",
                [
                    make_release("1.0.0", requires_mods=[]),
                    make_release("2.0.0", requires_mods=["gamma"]),
                ],
            ),
            make_mod(
                "gamma",
                [make_release("1.0.0", requires_mods=["alpha"])],
            ),
        ]

        for permutation in itertools.permutations(mods):
            v1_index, reasons = project_legacy(
                make_history([copy.deepcopy(entry) for entry in permutation])
            )
            self.assertEqual(
                [(entry["id"], entry["version"]) for entry in v1_index["mods"]],
                [("alpha", "2.0.0"), ("beta", "1.0.0"), ("gamma", "1.0.0")],
            )
            self.assertTrue(
                any("beta@2.0.0 [dependency_cycle]" in r for r in reasons)
            )
            manifests_by_id, manifest_paths = _v1_manifests_from_index(v1_index)
            self.assertEqual(
                _validate_dependency_graph(manifests_by_id, manifest_paths), []
            )

    def test_unknown_origin_mod_and_conflicting_requires_fail_closed(self) -> None:
        with self.assertRaises(ValueError):
            project_legacy(
                {
                    "format_version": 2,
                    "mods": [],
                    "global_policy": {"strict": True},
                }
            )

        history = make_history(
            [
                make_mod(
                    "mod-with-unknown-meta",
                    [make_release("1.0.0")],
                    runtime_capability="native",
                ),
                make_mod(
                    "origin-extra-key",
                    [
                        {
                            "status": "active",
                            "version": "1.0.0",
                            "sha256": SHA256_A,
                            "origin": {
                                "kind": "git",
                                "repository": "https://github.com/xpelch/gen3-mods",
                                "commit": COMMIT_A,
                                "signature": "sig-v2",
                            },
                            "engine_min": "0.1.0",
                            "requires_mods": [],
                        }
                    ],
                ),
                make_mod(
                    "conflicting-reqs",
                    [
                        make_release(
                            "1.0.0",
                            requires_mods=["override-ok"],
                            requires=[],
                        )
                    ],
                ),
                make_mod(
                    "non-git-source",
                    [
                        {
                            "status": "active",
                            "version": "1.0.0",
                            "sha256": SHA256_A,
                            "source": {"kind": "archive", "url": "https://example.com/a.zip"},
                            "engine_min": "0.1.0",
                            "requires_mods": [],
                        }
                    ],
                ),
                make_mod(
                    "override-ok",
                    [
                        make_release(
                            "1.0.0",
                            name="Release Override Name",
                            description="Release override description.",
                            tags=["override-tag"],
                        )
                    ],
                ),
            ]
        )

        v1_index, reasons = project_legacy(history)

        self.assertEqual([entry["id"] for entry in v1_index["mods"]], ["override-ok"])
        self.assertEqual(v1_index["mods"][0]["name"], "Release Override Name")
        self.assertEqual(v1_index["mods"][0]["tags"], ["override-tag"])
        self.assertTrue(
            any("mod-with-unknown-meta [unrepresentable_field]" in r for r in reasons)
        )
        self.assertTrue(
            any("origin-extra-key@1.0.0 [unrepresentable_field]" in r for r in reasons)
        )
        self.assertTrue(
            any("conflicting-reqs@1.0.0 [conflicting_requires]" in r for r in reasons)
        )
        non_git_reasons = [r for r in reasons if r.startswith("non-git-source@1.0.0")]
        self.assertEqual(len(non_git_reasons), 1)
        self.assertIn("[unrepresentable_source_kind]", non_git_reasons[0])


if __name__ == "__main__":
    unittest.main()
