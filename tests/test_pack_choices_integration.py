from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import copy
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from scripts.build_index import build_index, main as build_index_main
from scripts.check_pack_choices import (
    ADVISORY_CHOICES_FORMAT,
    ADVISORY_CHOICES_FORMAT_VERSION,
    check_external_pack_choices_history_path,
    check_pack_choices,
    load_pack_choices_candidates_file,
    load_pack_choices_history_file,
    main as check_pack_choices_main,
    validate_pack_choices_binding,
)
from scripts.check_pack_default import (
    ADVISORY_FORMAT,
    ADVISORY_FORMAT_VERSION,
    ENTITY_KIND_MOD,
    ENTITY_KIND_PACK,
    ReviewedModRelease,
    ReviewedOrigin,
    check_pack_defaults,
)
from scripts.release_history import INDEX_FORMAT, V2_FORMAT_VERSION
from scripts.validate_hub import main as validate_hub_main, validate_repository


MODS_REPO = "https://github.com/example-org/juniper-mods"
FLAT_PACK_REPO = "https://github.com/example-org/juniper-flat-packs"
NESTED_PACK_REPO = "https://github.com/example-org/juniper-nested-packs"
COMPETING_REPO = "https://github.com/untrusted-fork/juniper-unofficial"

SHARED_COMMIT_V10 = "1111111111111111111111111111111111111111"
SHARED_COMMIT_V11 = "1212121212121212121212121212121212121212"
SHARED_COMMIT_V20 = "1313131313131313131313131313131313131313"
BASE_COMMIT_V10 = "2121212121212121212121212121212121212121"
BASE_COMMIT_V11 = "2222222222222222222222222222222222222222"
OPTIONAL_COMMIT_V10 = "3131313131313131313131313131313131313131"
FLAT_PACK_COMMIT = "4141414141414141414141414141414141414141"
CORE_PACK_COMMIT = "5151515151515151515151515151515151515151"
BONUS_PACK_COMMIT = "6161616161616161616161616161616161616161"
ROOT_PACK_COMMIT = "7171717171717171717171717171717171717171"
CYCLE_ALPHA_COMMIT = "8181818181818181818181818181818181818181"
CYCLE_BETA_COMMIT = "8282828282828282828282828282828282828282"

SHARED_SHA_V10 = "10" * 32
SHARED_SHA_V11 = "11" * 32
SHARED_SHA_V20 = "12" * 32
BASE_SHA_V10 = "20" * 32
BASE_SHA_V11 = "21" * 32
OPTIONAL_SHA_V10 = "30" * 32
CYCLE_ALPHA_SHA = "81" * 32
CYCLE_BETA_SHA = "82" * 32


def write_json(path: Path, payload: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=True)
        handle.write("\n")
    return path


def make_origin(
    repository: str,
    commit: str,
    subdir: str | None = None,
) -> dict[str, object]:
    origin: dict[str, object] = {
        "repository": repository,
        "commit": commit,
    }
    if subdir is not None:
        origin["subdir"] = subdir
    return origin


def make_active_release(
    *,
    version: str,
    commit: str,
    sha256: str,
    repository: str = MODS_REPO,
    subdir: str | None = None,
    requires: list[object] | None = None,
    required_features: list[str] | None = None,
    engine_min: str = "0.1.0",
) -> dict[str, object]:
    release: dict[str, object] = {
        "version": version,
        "status": "active",
        "repository": repository,
        "commit": commit,
        "requires": [] if requires is None else list(requires),
        "engine_min": engine_min,
        "sha256": sha256,
    }
    if subdir is not None:
        release["subdir"] = subdir
    if required_features is not None:
        release["required_features"] = list(required_features)
    return release


def make_v2_manifest(
    mod_id: str,
    *,
    name: str,
    releases: list[dict[str, object]],
) -> dict[str, object]:
    return {
        "schema_version": 2,
        "id": mod_id,
        "name": name,
        "description": f"Synthetic {name} module.",
        "authors": ["Juniper Maintainers"],
        "tags": ["synthetic", "juniper"],
        "releases": releases,
    }


def make_mod_pin(
    member_id: str,
    *,
    version: str,
    commit: str,
    subdir: str,
    sha256: str,
    repository: str = MODS_REPO,
    include_kind: bool = True,
) -> dict[str, object]:
    pin: dict[str, object] = {
        "id": member_id,
        "version": version,
        "reviewed_origin": make_origin(repository, commit, subdir),
        "sha256": sha256,
    }
    if include_kind:
        pin["kind"] = ENTITY_KIND_MOD
    return pin


def make_nested_pack_pin(
    pack_id: str,
    *,
    version: str = "1.0.0",
    commit: str,
    subdir: str,
    repository: str = NESTED_PACK_REPO,
    choice: str | None = None,
) -> dict[str, object]:
    pin: dict[str, object] = {
        "kind": ENTITY_KIND_PACK,
        "id": pack_id,
        "version": version,
        "reviewed_origin": make_origin(repository, commit, subdir),
    }
    if choice is not None:
        pin["choice"] = choice
    return pin


def make_flat_juniper_pack(
    *,
    pack_id: str = "juniper-flat",
    repository: str = FLAT_PACK_REPO,
    shared_version: str = "1.0.0",
    shared_commit: str = SHARED_COMMIT_V10,
    shared_sha256: str = SHARED_SHA_V10,
) -> dict[str, object]:
    return {
        "kind": ENTITY_KIND_PACK,
        "id": pack_id,
        "version": "1.0.0",
        "name": "Juniper Flat",
        "reviewed_origin": make_origin(repository, FLAT_PACK_COMMIT, "packs/juniper-flat"),
        "members": [
            make_mod_pin(
                "juniper-shared",
                version=shared_version,
                commit=shared_commit,
                subdir="mods/juniper-shared",
                sha256=shared_sha256,
                include_kind=False,
            ),
            make_mod_pin(
                "juniper-base",
                version="1.1.0",
                commit=BASE_COMMIT_V11,
                subdir="mods/juniper-base",
                sha256=BASE_SHA_V11,
                include_kind=False,
            ),
        ],
        "presets": {"difficulty": "standard", "level_cap": 50},
    }


def make_nested_juniper_packs(
    *,
    shared_version: str = "1.0.0",
    shared_commit: str = SHARED_COMMIT_V10,
    shared_sha256: str = SHARED_SHA_V10,
    root_repository: str = NESTED_PACK_REPO,
    expanded_setting: bool = True,
) -> list[dict[str, object]]:
    core_pack: dict[str, object] = {
        "kind": ENTITY_KIND_PACK,
        "id": "juniper-core",
        "version": "1.0.0",
        "name": "Juniper Core",
        "reviewed_origin": make_origin(NESTED_PACK_REPO, CORE_PACK_COMMIT, "packs/juniper-core"),
        "members": [
            make_mod_pin(
                "juniper-shared",
                version=shared_version,
                commit=shared_commit,
                subdir="mods/juniper-shared",
                sha256=shared_sha256,
            ),
            make_mod_pin(
                "juniper-base",
                version="1.1.0",
                commit=BASE_COMMIT_V11,
                subdir="mods/juniper-base",
                sha256=BASE_SHA_V11,
            ),
        ],
        "presets": {"core_balance": True},
    }
    bonus_pack: dict[str, object] = {
        "kind": ENTITY_KIND_PACK,
        "id": "juniper-bonus",
        "version": "1.0.0",
        "name": "Juniper Bonus",
        "reviewed_origin": make_origin(NESTED_PACK_REPO, BONUS_PACK_COMMIT, "packs/juniper-bonus"),
        "members": [
            make_mod_pin(
                "juniper-shared",
                version=shared_version,
                commit=shared_commit,
                subdir="mods/juniper-shared",
                sha256=shared_sha256,
            ),
            make_mod_pin(
                "juniper-optional",
                version="1.0.0",
                commit=OPTIONAL_COMMIT_V10,
                subdir="mods/juniper-optional",
                sha256=OPTIONAL_SHA_V10,
            ),
        ],
        "presets": {"bonus_encounters": True},
    }
    root_pack: dict[str, object] = {
        "kind": ENTITY_KIND_PACK,
        "id": "juniper-pack",
        "version": "1.0.0",
        "name": "Juniper Collection",
        "reviewed_origin": make_origin(root_repository, ROOT_PACK_COMMIT, "packs/juniper"),
        "members": [
            make_nested_pack_pin(
                "juniper-core",
                commit=CORE_PACK_COMMIT,
                subdir="packs/juniper-core",
            )
        ],
        "presets": {"difficulty": "standard", "optional_module": False},
        "default_choice": "standard",
        "choices": [
            {
                "id": "standard",
                "label": "Standard Juniper",
                "members": [],
                "settings": {},
            },
            {
                "id": "expanded",
                "label": "Expanded Juniper",
                "members": [
                    make_nested_pack_pin(
                        "juniper-bonus",
                        commit=BONUS_PACK_COMMIT,
                        subdir="packs/juniper-bonus",
                    )
                ],
                "settings": {"optional_module": expanded_setting},
            },
        ],
    }
    return [core_pack, bonus_pack, root_pack]


def make_juniper_v2_history_dict(*, include_shared_v2: bool = False) -> dict[str, object]:
    shared_releases = [
        make_active_release(
            version="1.0.0",
            commit=SHARED_COMMIT_V10,
            subdir="mods/juniper-shared",
            sha256=SHARED_SHA_V10,
        ),
        make_active_release(
            version="1.1.0",
            commit=SHARED_COMMIT_V11,
            subdir="mods/juniper-shared",
            sha256=SHARED_SHA_V11,
        ),
    ]
    if include_shared_v2:
        shared_releases.append(
            make_active_release(
                version="2.0.0",
                commit=SHARED_COMMIT_V20,
                subdir="mods/juniper-shared",
                sha256=SHARED_SHA_V20,
            )
        )
    return {
        "format": INDEX_FORMAT,
        "format_version": V2_FORMAT_VERSION,
        "mods": [
            {
                "id": "juniper-base",
                "name": "Juniper Base",
                "description": "Synthetic Juniper Base module.",
                "tags": ["synthetic", "juniper"],
                "releases": [
                    make_active_release(
                        version="1.0.0",
                        commit=BASE_COMMIT_V10,
                        subdir="mods/juniper-base",
                        requires=["juniper-shared"],
                        sha256=BASE_SHA_V10,
                    ),
                    make_active_release(
                        version="1.1.0",
                        commit=BASE_COMMIT_V11,
                        subdir="mods/juniper-base",
                        requires=[{"id": "juniper-shared", "range": ">=1.0.0,<2.0.0"}],
                        required_features=["content.format.3"],
                        sha256=BASE_SHA_V11,
                    ),
                ],
            },
            {
                "id": "juniper-optional",
                "name": "Juniper Optional",
                "description": "Synthetic Juniper Optional module.",
                "tags": ["synthetic", "juniper"],
                "releases": [
                    make_active_release(
                        version="1.0.0",
                        commit=OPTIONAL_COMMIT_V10,
                        subdir="mods/juniper-optional",
                        requires=[{"id": "juniper-shared", "range": ">=1.0.0,<2.0.0"}],
                        required_features=["content.format.3"],
                        sha256=OPTIONAL_SHA_V10,
                    ),
                ],
            },
            {
                "id": "juniper-shared",
                "name": "Juniper Shared",
                "description": "Synthetic Juniper Shared module.",
                "tags": ["synthetic", "juniper"],
                "releases": shared_releases,
            },
        ],
    }


def make_mod_origins_map() -> dict[str, dict[str, str]]:
    return {
        "juniper-shared": {
            "source_kind": "git",
            "repository": MODS_REPO,
            "subdir": "mods/juniper-shared",
        },
        "juniper-base": {
            "source_kind": "git",
            "repository": MODS_REPO,
            "subdir": "mods/juniper-base",
        },
        "juniper-optional": {
            "source_kind": "git",
            "repository": MODS_REPO,
            "subdir": "mods/juniper-optional",
        },
    }


def make_nested_pack_origins_map() -> dict[str, str]:
    return {
        "juniper-core": NESTED_PACK_REPO,
        "juniper-bonus": NESTED_PACK_REPO,
        "juniper-pack": NESTED_PACK_REPO,
    }


def create_juniper_workspace(root: Path, *, include_shared_v2: bool = False) -> dict[str, Path]:
    repo_dir = root / "candidate-repo"
    external_dir = root / "external"
    output_dir = root / "outputs"
    (repo_dir / "mods").mkdir(parents=True, exist_ok=True)
    external_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    history_dict = make_juniper_v2_history_dict(include_shared_v2=include_shared_v2)
    raw_mods = history_dict["mods"]
    assert isinstance(raw_mods, list)
    for mod_entry in raw_mods:
        assert isinstance(mod_entry, dict)
        mod_id = mod_entry["id"]
        mod_name = mod_entry["name"]
        mod_releases = mod_entry["releases"]
        assert isinstance(mod_id, str)
        assert isinstance(mod_name, str)
        assert isinstance(mod_releases, list)
        write_json(
            repo_dir / "mods" / f"{mod_id}.json",
            make_v2_manifest(mod_id, name=mod_name, releases=mod_releases),
        )

    mod_origins_path = write_json(external_dir / "mod-origins.json", make_mod_origins_map())
    flat_packs_path = write_json(repo_dir / "flat-packs.json", [make_flat_juniper_pack()])
    flat_pack_origins_path = write_json(
        external_dir / "flat-pack-origins.json",
        {"juniper-flat": FLAT_PACK_REPO},
    )
    pack_choices_path = write_json(repo_dir / "pack-choices.json", make_nested_juniper_packs())
    pack_choices_origins_path = write_json(
        external_dir / "pack-choices-origins.json",
        make_nested_pack_origins_map(),
    )

    return {
        "repo": repo_dir,
        "external": external_dir,
        "outputs": output_dir,
        "mod_origins": mod_origins_path,
        "flat_packs": flat_packs_path,
        "flat_pack_origins": flat_pack_origins_path,
        "pack_choices": pack_choices_path,
        "pack_choices_origins": pack_choices_origins_path,
        "v1_out": output_dir / "index.json",
        "v2_out": output_dir / "index.v2.json",
        "flat_advisory_out": output_dir / "flat-pack-advisory.json",
        "choices_advisory_out": output_dir / "pack-choices-advisory.json",
        "choices_history_out": output_dir / "pack-choices-history.json",
    }


class PackChoicesAndV2RequirementsIntegrationTests(unittest.TestCase):
    def test_flat_pack_validates_ranged_requires_omits_v2_only_mods_and_refuses_incompatible_range(
        self,
    ) -> None:
        shared_v1 = ReviewedModRelease(
            mod_id="juniper-shared",
            version="1.0.0",
            name="Juniper Shared",
            reviewed_origin=ReviewedOrigin(MODS_REPO, SHARED_COMMIT_V10, "mods/juniper-shared"),
            sha256=SHARED_SHA_V10,
        )
        shared_v2 = ReviewedModRelease(
            mod_id="juniper-shared",
            version="2.0.0",
            name="Juniper Shared",
            reviewed_origin=ReviewedOrigin(MODS_REPO, SHARED_COMMIT_V20, "mods/juniper-shared"),
            sha256=SHARED_SHA_V20,
        )
        base_v2_only = ReviewedModRelease(
            mod_id="juniper-base",
            version="1.1.0",
            name="Juniper Base",
            reviewed_origin=ReviewedOrigin(MODS_REPO, BASE_COMMIT_V11, "mods/juniper-base"),
            sha256=BASE_SHA_V11,
            ranged_requires=(("juniper-shared", ">=1.0.0,<2.0.0"),),
            required_features=("content.format.3",),
        )
        self.assertTrue(shared_v1.is_flat_advisory_representable)
        self.assertFalse(base_v2_only.is_flat_advisory_representable)

        valid_result = check_pack_defaults(
            [shared_v1, shared_v2, base_v2_only],
            [make_flat_juniper_pack()],
            reviewed_pack_origins={"juniper-flat": FLAT_PACK_REPO},
        )
        self.assertTrue(
            valid_result.is_valid,
            [error.format_line() for error in valid_result.errors],
        )
        assert valid_result.advisory_catalog is not None
        advisory_dict = valid_result.advisory_catalog.to_dict()
        self.assertEqual(advisory_dict["format"], ADVISORY_FORMAT)
        self.assertEqual(advisory_dict["format_version"], ADVISORY_FORMAT_VERSION)
        self.assertEqual(
            [(mod["id"], mod["version"]) for mod in advisory_dict["mods"]],
            [("juniper-shared", "1.0.0"), ("juniper-shared", "2.0.0")],
        )
        self.assertEqual(
            [(member["id"], member["version"]) for member in advisory_dict["packs"][0]["members"]],
            [("juniper-shared", "1.0.0"), ("juniper-base", "1.1.0")],
        )

        out_of_range_pack = make_flat_juniper_pack(
            shared_version="2.0.0",
            shared_commit=SHARED_COMMIT_V20,
            shared_sha256=SHARED_SHA_V20,
        )
        out_of_range_result = check_pack_defaults(
            [shared_v1, shared_v2, base_v2_only],
            [out_of_range_pack],
            reviewed_pack_origins={"juniper-flat": FLAT_PACK_REPO},
        )
        self.assertFalse(out_of_range_result.is_valid)
        self.assertIn(
            "incompatible_member_range",
            {error.code for error in out_of_range_result.errors},
        )

        unsupported_feature_mod = ReviewedModRelease(
            mod_id="juniper-base",
            version="1.1.0",
            name="Juniper Base",
            reviewed_origin=ReviewedOrigin(MODS_REPO, BASE_COMMIT_V11, "mods/juniper-base"),
            sha256=BASE_SHA_V11,
            ranged_requires=(("juniper-shared", ">=1.0.0,<2.0.0"),),
            required_features=("content.format.99",),
        )
        unsupported_result = check_pack_defaults(
            [shared_v1, unsupported_feature_mod],
            [make_flat_juniper_pack()],
            reviewed_pack_origins={"juniper-flat": FLAT_PACK_REPO},
        )
        self.assertFalse(unsupported_result.is_valid)
        self.assertIn(
            "unsupported_required_feature",
            {error.code for error in unsupported_result.errors},
        )

    def test_nested_pack_choices_enforces_ranged_requires_required_features_and_member_cycles(
        self,
    ) -> None:
        v2_history = make_juniper_v2_history_dict(include_shared_v2=True)
        mod_origins = make_mod_origins_map()
        pack_origins = make_nested_pack_origins_map()

        valid_result = check_pack_choices(
            candidate_packs=make_nested_juniper_packs(),
            reviewed_pack_origins=pack_origins,
            v2_history=v2_history,
            approved_mod_origins=mod_origins,
            require_explicit_authority=True,
        )
        self.assertTrue(
            valid_result.is_valid,
            [error.format_line() for error in valid_result.errors],
        )
        assert valid_result.advisory_catalog is not None
        advisory_dict = valid_result.advisory_catalog.to_dict()
        self.assertEqual(advisory_dict["format"], ADVISORY_CHOICES_FORMAT)
        self.assertEqual(advisory_dict["format_version"], ADVISORY_CHOICES_FORMAT_VERSION)
        self.assertNotIn(
            ("juniper-base", "1.1.0"),
            [(mod["id"], mod["version"]) for mod in advisory_dict["mods"]],
        )
        self.assertNotIn(
            ("juniper-optional", "1.0.0"),
            [(mod["id"], mod["version"]) for mod in advisory_dict["mods"]],
        )
        root_pack = next(pack for pack in valid_result.advisory_catalog.packs if pack.pack_id == "juniper-pack")
        expanded = next(choice for choice in root_pack.choices if choice.choice_id == "expanded")
        self.assertEqual(
            [(member.member_id, member.version) for member in expanded.members],
            [
                ("juniper-shared", "1.0.0"),
                ("juniper-base", "1.1.0"),
                ("juniper-optional", "1.0.0"),
            ],
        )

        out_of_range_packs = make_nested_juniper_packs(
            shared_version="2.0.0",
            shared_commit=SHARED_COMMIT_V20,
            shared_sha256=SHARED_SHA_V20,
        )
        range_failure = check_pack_choices(
            candidate_packs=out_of_range_packs,
            reviewed_pack_origins=pack_origins,
            v2_history=v2_history,
            approved_mod_origins=mod_origins,
            require_explicit_authority=True,
        )
        self.assertFalse(range_failure.is_valid)
        self.assertIn(
            "incompatible_member_range",
            {error.code for error in range_failure.errors},
        )

        for bad_features, expected_code in (
            (["content.format.99"], "unsupported_required_feature"),
            (["Bad Feature!"], "invalid_required_feature"),
            (["content.format.3", "content.format.3"], "duplicate_entry"),
        ):
            with self.subTest(bad_features=bad_features):
                mutated_history = copy.deepcopy(v2_history)
                mutated_mods = mutated_history["mods"]
                assert isinstance(mutated_mods, list)
                base_mod = mutated_mods[0]
                assert isinstance(base_mod, dict)
                base_releases = base_mod["releases"]
                assert isinstance(base_releases, list)
                base_release_v11 = base_releases[1]
                assert isinstance(base_release_v11, dict)
                base_release_v11["required_features"] = bad_features
                feature_failure = check_pack_choices(
                    candidate_packs=make_nested_juniper_packs(),
                    reviewed_pack_origins=pack_origins,
                    v2_history=mutated_history,
                    approved_mod_origins=mod_origins,
                    require_explicit_authority=True,
                )
                self.assertFalse(feature_failure.is_valid)
                self.assertIn(expected_code, {error.code for error in feature_failure.errors})

        cyclic_mods = [
            {
                "kind": ENTITY_KIND_MOD,
                "id": "cycle-alpha",
                "version": "1.0.0",
                "name": "Cycle Alpha",
                "reviewed_origin": make_origin(MODS_REPO, CYCLE_ALPHA_COMMIT, "mods/cycle-alpha"),
                "sha256": CYCLE_ALPHA_SHA,
                "requires": [{"id": "cycle-beta", "range": ">=1.0.0,<2.0.0"}],
                "required_features": ["content.format.3"],
            },
            {
                "kind": ENTITY_KIND_MOD,
                "id": "cycle-beta",
                "version": "1.0.0",
                "name": "Cycle Beta",
                "reviewed_origin": make_origin(MODS_REPO, CYCLE_BETA_COMMIT, "mods/cycle-beta"),
                "sha256": CYCLE_BETA_SHA,
                "requires": [{"id": "cycle-alpha", "range": ">=1.0.0,<2.0.0"}],
                "required_features": ["content.format.3"],
            },
        ]
        cyclic_pack = {
            "kind": ENTITY_KIND_PACK,
            "id": "cycle-pack",
            "version": "1.0.0",
            "name": "Cycle Pack",
            "reviewed_origin": make_origin(NESTED_PACK_REPO, CORE_PACK_COMMIT, "packs/cycle-pack"),
            "members": [
                make_mod_pin(
                    "cycle-alpha",
                    version="1.0.0",
                    commit=CYCLE_ALPHA_COMMIT,
                    subdir="mods/cycle-alpha",
                    sha256=CYCLE_ALPHA_SHA,
                ),
                make_mod_pin(
                    "cycle-beta",
                    version="1.0.0",
                    commit=CYCLE_BETA_COMMIT,
                    subdir="mods/cycle-beta",
                    sha256=CYCLE_BETA_SHA,
                ),
            ],
            "presets": {"cycle_test": True},
        }
        cycle_failure = check_pack_choices(
            reviewed_mods=cyclic_mods,
            candidate_packs=[cyclic_pack],
            reviewed_pack_origins={"cycle-pack": NESTED_PACK_REPO},
            require_explicit_authority=True,
        )
        self.assertFalse(cycle_failure.is_valid)
        self.assertIn(
            "pack_member_dependency_cycle",
            {error.code for error in cycle_failure.errors},
        )

    def test_check_pack_choices_cli_v2_history_outputs_authority_gating_drift_and_aliasing(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            v2_history_path = write_json(
                root / "external" / "v2-history.json",
                make_juniper_v2_history_dict(include_shared_v2=False),
            )
            mod_origins_path = write_json(
                root / "external" / "mod-origins.json",
                make_mod_origins_map(),
            )
            packs_path = write_json(
                root / "candidates" / "packs.json",
                make_nested_juniper_packs(),
            )
            pack_origins_path = write_json(
                root / "external" / "pack-origins.json",
                make_nested_pack_origins_map(),
            )
            advisory_out = root / "outputs" / "advisory.json"
            history_out = root / "outputs" / "accepted-history.json"

            stderr_buffer = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(stderr_buffer):
                exit_code = check_pack_choices_main(
                    [
                        "--v2-history",
                        str(v2_history_path),
                        "--mod-origins",
                        str(mod_origins_path),
                        "--packs",
                        str(packs_path),
                        "--origins",
                        str(pack_origins_path),
                        "--output",
                        str(advisory_out),
                        "--history-output",
                        str(history_out),
                    ]
                )
            self.assertEqual(exit_code, 0, stderr_buffer.getvalue())
            self.assertTrue(advisory_out.is_file())
            self.assertTrue(history_out.is_file())

            # Round-trip the emitted accepted history against a newer v2 catalog and shuffled inputs.
            newer_history_path = write_json(
                root / "external" / "v2-history-newer.json",
                make_juniper_v2_history_dict(include_shared_v2=True),
            )
            shuffled_packs_path = write_json(
                root / "candidates" / "packs-shuffled.json",
                list(reversed(make_nested_juniper_packs())),
            )
            advisory_out_second = root / "outputs" / "advisory-second.json"
            stderr_roundtrip = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(stderr_roundtrip):
                roundtrip_exit = check_pack_choices_main(
                    [
                        "--v2-history",
                        str(newer_history_path),
                        "--mod-origins",
                        str(mod_origins_path),
                        "--packs",
                        str(shuffled_packs_path),
                        "--history",
                        str(history_out),
                        "--output",
                        str(advisory_out_second),
                    ]
                )
            self.assertEqual(roundtrip_exit, 0, stderr_roundtrip.getvalue())
            second_advisory = json.loads(advisory_out_second.read_text(encoding="utf-8"))
            juniper_entry = next(
                pack for pack in second_advisory["packs"] if pack["id"] == "juniper-pack"
            )
            expanded_entry = next(
                choice for choice in juniper_entry["choices"] if choice["id"] == "expanded"
            )
            self.assertEqual(
                [(member["id"], member["version"]) for member in expanded_entry["members"]],
                [
                    ("juniper-shared", "1.0.0"),
                    ("juniper-base", "1.1.0"),
                    ("juniper-optional", "1.0.0"),
                ],
            )

            sentinel_out = root / "outputs" / "sentinel-advisory.json"
            sentinel_history = root / "outputs" / "sentinel-history.json"
            sentinel_advisory_bytes = b'{"sentinel":"advisory"}\n'
            sentinel_history_bytes = b'{"sentinel":"history"}\n'
            sentinel_out.write_bytes(sentinel_advisory_bytes)
            sentinel_history.write_bytes(sentinel_history_bytes)

            # Authority gating: --history-output without --origins or --history fails closed.
            stderr_no_auth = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(stderr_no_auth):
                no_auth_exit = check_pack_choices_main(
                    [
                        "--v2-history",
                        str(v2_history_path),
                        "--mod-origins",
                        str(mod_origins_path),
                        "--packs",
                        str(packs_path),
                        "--history-output",
                        str(sentinel_history),
                    ]
                )
            self.assertEqual(no_auth_exit, 1)
            self.assertIn("--history-output", stderr_no_auth.getvalue())
            self.assertEqual(sentinel_history.read_bytes(), sentinel_history_bytes)

            # Aliasing guards: --output aliasing --packs, and --history-output aliasing --output.
            for alias_args in (
                [
                    "--v2-history",
                    str(v2_history_path),
                    "--packs",
                    str(packs_path),
                    "--origins",
                    str(pack_origins_path),
                    "--output",
                    str(packs_path),
                ],
                [
                    "--v2-history",
                    str(v2_history_path),
                    "--packs",
                    str(packs_path),
                    "--origins",
                    str(pack_origins_path),
                    "--output",
                    str(sentinel_out),
                    "--history-output",
                    str(sentinel_out),
                ],
            ):
                stderr_alias = io.StringIO()
                with redirect_stdout(io.StringIO()), redirect_stderr(stderr_alias):
                    alias_exit = check_pack_choices_main(alias_args)
                self.assertEqual(alias_exit, 1)
                self.assertIn("must not alias", stderr_alias.getvalue())
            self.assertEqual(sentinel_out.read_bytes(), sentinel_advisory_bytes)

            # Drift against accepted history on a non-default choice fails closed.
            drifted_packs_path = write_json(
                root / "candidates" / "packs-drifted.json",
                make_nested_juniper_packs(expanded_setting=False),
            )
            stderr_drift = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(stderr_drift):
                drift_exit = check_pack_choices_main(
                    [
                        "--v2-history",
                        str(v2_history_path),
                        "--mod-origins",
                        str(mod_origins_path),
                        "--packs",
                        str(drifted_packs_path),
                        "--history",
                        str(history_out),
                        "--output",
                        str(sentinel_out),
                        "--history-output",
                        str(sentinel_history),
                    ]
                )
            self.assertEqual(drift_exit, 1)
            self.assertIn("history_setting_changed", stderr_drift.getvalue())
            self.assertEqual(sentinel_out.read_bytes(), sentinel_advisory_bytes)
            self.assertEqual(sentinel_history.read_bytes(), sentinel_history_bytes)

            # Missing mod origin authority fails closed.
            partial_mod_origins_path = write_json(
                root / "external" / "partial-mod-origins.json",
                {"juniper-shared": make_mod_origins_map()["juniper-shared"]},
            )
            stderr_origin = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(stderr_origin):
                origin_exit = check_pack_choices_main(
                    [
                        "--v2-history",
                        str(v2_history_path),
                        "--mod-origins",
                        str(partial_mod_origins_path),
                        "--packs",
                        str(packs_path),
                        "--origins",
                        str(pack_origins_path),
                        "--output",
                        str(sentinel_out),
                    ]
                )
            self.assertEqual(origin_exit, 1)
            self.assertIn("origin_validation_failed", stderr_origin.getvalue())
            self.assertEqual(sentinel_out.read_bytes(), sentinel_advisory_bytes)

    def test_validate_and_build_index_opt_in_flat_and_nested_packs_preserve_v1_v2_and_roundtrip_history(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = create_juniper_workspace(Path(tmp))
            baseline_v1 = paths["outputs"] / "no-pack-v1.json"
            baseline_v2 = paths["outputs"] / "no-pack-v2.json"

            no_pack_build = build_index(
                paths["repo"],
                baseline_v1,
                v2_output_path=baseline_v2,
                approved_origins_path=paths["mod_origins"],
            )
            self.assertTrue(
                no_pack_build.is_valid,
                [error.format_line() for error in no_pack_build.errors],
            )

            combined_validation = validate_repository(
                paths["repo"],
                approved_origins_path=paths["mod_origins"],
                packs_path=paths["flat_packs"],
                pack_origins_path=paths["flat_pack_origins"],
                pack_choices_path=paths["pack_choices"],
                pack_choices_origins_path=paths["pack_choices_origins"],
            )
            self.assertTrue(
                combined_validation.is_valid,
                [error.format_line() for error in combined_validation.errors],
            )
            self.assertIsNotNone(combined_validation.pack_advisory)
            self.assertIsNotNone(combined_validation.pack_choices_advisory)

            cli_common = [
                "--repo-root",
                str(paths["repo"]),
                "--approved-origins",
                str(paths["mod_origins"]),
                "--packs",
                str(paths["flat_packs"]),
                "--pack-origins",
                str(paths["flat_pack_origins"]),
                "--pack-choices",
                str(paths["pack_choices"]),
                "--pack-choices-origins",
                str(paths["pack_choices_origins"]),
            ]
            root = Path(__file__).resolve().parents[1]
            for invocation, cwd in ((["-I", str(root / "scripts/validate_hub.py")], paths["repo"]),
                                    (["-m", "scripts.validate_hub"], root)):
                with self.subTest(invocation=invocation):
                    result = subprocess.run(
                        [sys.executable, "-B", *invocation, *cli_common], cwd=cwd,
                        capture_output=True, text=True, timeout=30,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("Hub validation passed:", result.stdout)

            validate_stderr = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(validate_stderr):
                validate_exit = validate_hub_main(cli_common)
            self.assertEqual(validate_exit, 0, validate_stderr.getvalue())

            build_stderr = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(build_stderr):
                build_exit = build_index_main(
                    [
                        *cli_common,
                        "--output",
                        str(paths["v1_out"]),
                        "--v2-output",
                        str(paths["v2_out"]),
                        "--pack-advisory-output",
                        str(paths["flat_advisory_out"]),
                        "--pack-choices-advisory-output",
                        str(paths["choices_advisory_out"]),
                        "--pack-choices-history-output",
                        str(paths["choices_history_out"]),
                    ]
                )
            self.assertEqual(build_exit, 0, build_stderr.getvalue())

            # Legacy v1 and v2 mod catalogs stay byte-for-byte identical without disguised pack entries.
            self.assertEqual(paths["v1_out"].read_bytes(), baseline_v1.read_bytes())
            self.assertEqual(paths["v2_out"].read_bytes(), baseline_v2.read_bytes())

            v1_payload = json.loads(paths["v1_out"].read_text(encoding="utf-8"))
            self.assertNotIn("packs", v1_payload)
            self.assertEqual(
                [(mod["id"], mod["version"]) for mod in v1_payload["mods"]],
                [("juniper-base", "1.0.0"), ("juniper-shared", "1.1.0")],
            )

            v2_payload = json.loads(paths["v2_out"].read_text(encoding="utf-8"))
            self.assertNotIn("packs", v2_payload)
            base_v2_entry = next(mod for mod in v2_payload["mods"] if mod["id"] == "juniper-base")
            self.assertEqual(
                base_v2_entry["releases"][1]["requires"],
                [{"id": "juniper-shared", "range": ">=1.0.0,<2.0.0"}],
            )
            self.assertEqual(
                base_v2_entry["releases"][1]["required_features"],
                ["content.format.3"],
            )

            # Copy accepted history to external dir, add newer juniper-shared@2.0.0, and verify no drift.
            external_history = paths["external"] / "accepted-choices-history.json"
            external_history.write_bytes(paths["choices_history_out"].read_bytes())
            self.assertIsNone(
                check_external_pack_choices_history_path(
                    external_history,
                    paths["repo"],
                    paths["repo"] / "mods",
                    paths["pack_choices"],
                )
            )
            loaded_candidates, candidate_errors = load_pack_choices_candidates_file(
                paths["pack_choices"]
            )
            self.assertEqual(candidate_errors, [])
            assert loaded_candidates is not None
            loaded_history, history_errors = load_pack_choices_history_file(external_history)
            self.assertEqual(history_errors, [])
            assert loaded_history is not None

            binding_advisory, binding_errors = validate_pack_choices_binding(
                combined_validation.history,
                loaded_candidates,
                accepted_choices_history=loaded_history,
                resolved_pack_origins=loaded_history.origin_map(),
                approved_mod_origins=make_mod_origins_map(),
                packs_label=str(paths["pack_choices"]),
            )
            self.assertEqual(binding_errors, [])
            self.assertIsNotNone(binding_advisory)

            updated_history_mods = make_juniper_v2_history_dict(include_shared_v2=True)["mods"]
            assert isinstance(updated_history_mods, list)
            updated_shared = updated_history_mods[2]
            assert isinstance(updated_shared, dict)
            updated_shared_releases = updated_shared["releases"]
            assert isinstance(updated_shared_releases, list)
            write_json(
                paths["repo"] / "mods" / "juniper-shared.json",
                make_v2_manifest(
                    "juniper-shared",
                    name="Juniper Shared",
                    releases=updated_shared_releases,
                ),
            )
            shuffled_choices_path = write_json(
                paths["repo"] / "pack-choices-shuffled.json",
                list(reversed(make_nested_juniper_packs())),
            )
            rebuilt_advisory_out = paths["outputs"] / "rebuilt-choices-advisory.json"
            rebuilt_history_out = paths["outputs"] / "rebuilt-choices-history.json"
            rebuilt = build_index(
                paths["repo"],
                paths["outputs"] / "rebuilt-v1.json",
                v2_output_path=paths["outputs"] / "rebuilt-v2.json",
                approved_origins_path=paths["mod_origins"],
                pack_choices_path=shuffled_choices_path,
                pack_choices_history_path=external_history,
                pack_choices_advisory_output_path=rebuilt_advisory_out,
                pack_choices_history_output_path=rebuilt_history_out,
            )
            self.assertTrue(rebuilt.is_valid, [error.format_line() for error in rebuilt.errors])
            self.assertEqual(
                rebuilt_history_out.read_bytes(),
                paths["choices_history_out"].read_bytes(),
            )
            self.assertEqual(
                json.loads(rebuilt_advisory_out.read_text(encoding="utf-8"))["packs"],
                json.loads(paths["choices_advisory_out"].read_text(encoding="utf-8"))["packs"],
            )

    def test_validate_and_build_index_pack_choices_refuse_drift_pin_mismatch_missing_origin_and_boundaries(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = create_juniper_workspace(Path(tmp), include_shared_v2=True)
            seed_build = build_index(
                paths["repo"],
                paths["v1_out"],
                v2_output_path=paths["v2_out"],
                approved_origins_path=paths["mod_origins"],
                pack_choices_path=paths["pack_choices"],
                pack_choices_origins_path=paths["pack_choices_origins"],
                pack_choices_advisory_output_path=paths["choices_advisory_out"],
                pack_choices_history_output_path=paths["choices_history_out"],
            )
            self.assertTrue(seed_build.is_valid, [error.format_line() for error in seed_build.errors])
            accepted_history_path = paths["external"] / "accepted-choices-history.json"
            accepted_history_path.write_bytes(paths["choices_history_out"].read_bytes())

            sentinels = {
                "v1_out": b'{"sentinel":"v1"}\n',
                "v2_out": b'{"sentinel":"v2"}\n',
                "choices_advisory_out": b'{"sentinel":"choices-advisory"}\n',
                "choices_history_out": b'{"sentinel":"choices-history"}\n',
            }
            for key, content in sentinels.items():
                paths[key].write_bytes(content)

            def assert_sentinels_intact() -> None:
                for sentinel_key, expected_bytes in sentinels.items():
                    self.assertEqual(paths[sentinel_key].read_bytes(), expected_bytes)

            # 1. Missing pack choices authority (no origins and no history).
            no_authority = build_index(
                paths["repo"],
                paths["v1_out"],
                v2_output_path=paths["v2_out"],
                approved_origins_path=paths["mod_origins"],
                pack_choices_path=paths["pack_choices"],
                pack_choices_advisory_output_path=paths["choices_advisory_out"],
            )
            self.assertFalse(no_authority.is_valid)
            self.assertIn(
                "missing_pack_choices_origins",
                {error.code for error in no_authority.errors},
            )
            assert_sentinels_intact()

            # 2. Pack choices output requested without candidate --pack-choices input.
            no_candidates = build_index(
                paths["repo"],
                paths["v1_out"],
                v2_output_path=paths["v2_out"],
                approved_origins_path=paths["mod_origins"],
                pack_choices_advisory_output_path=paths["choices_advisory_out"],
            )
            self.assertFalse(no_candidates.is_valid)
            self.assertIn(
                "missing_pack_choices_candidates",
                {error.code for error in no_candidates.errors},
            )
            assert_sentinels_intact()

            # 3. Candidate inside mods/, external history inside repo, and output path aliasing guards.
            inside_choices = write_json(
                paths["repo"] / "mods" / "nested-pack-choices.json",
                make_nested_juniper_packs(),
            )
            inside_choices_result = validate_repository(
                paths["repo"],
                approved_origins_path=paths["mod_origins"],
                pack_choices_path=inside_choices,
                pack_choices_origins_path=paths["pack_choices_origins"],
            )
            self.assertFalse(inside_choices_result.is_valid)
            self.assertIn(
                "pack_choices_inside_mods_dir",
                {error.code for error in inside_choices_result.errors},
            )
            inside_choices.unlink()

            inside_history = write_json(
                paths["repo"] / "inside-history.json",
                json.loads(accepted_history_path.read_text(encoding="utf-8")),
            )
            inside_history_result = validate_repository(
                paths["repo"],
                approved_origins_path=paths["mod_origins"],
                pack_choices_path=paths["pack_choices"],
                pack_choices_history_path=inside_history,
            )
            self.assertFalse(inside_history_result.is_valid)
            self.assertIn(
                "pack_choices_history_inside_candidate",
                {error.code for error in inside_history_result.errors},
            )
            inside_history.unlink()

            aliasing_checks = [
                (
                    "advisory_matches_v1",
                    {
                        "pack_choices_advisory_output_path": paths["v1_out"],
                    },
                    "pack_choices_output_matches_v1",
                ),
                (
                    "advisory_matches_v2",
                    {
                        "pack_choices_advisory_output_path": paths["v2_out"],
                    },
                    "pack_choices_output_matches_v2",
                ),
                (
                    "advisory_matches_flat",
                    {
                        "packs_path": paths["flat_packs"],
                        "pack_origins_path": paths["flat_pack_origins"],
                        "pack_advisory_output_path": paths["flat_advisory_out"],
                        "pack_choices_advisory_output_path": paths["flat_advisory_out"],
                    },
                    "pack_choices_output_matches_flat_pack",
                ),
                (
                    "history_matches_advisory",
                    {
                        "pack_choices_advisory_output_path": paths["choices_advisory_out"],
                        "pack_choices_history_output_path": paths["choices_advisory_out"],
                    },
                    "pack_choices_history_output_matches_advisory",
                ),
                (
                    "advisory_inside_mods",
                    {
                        "pack_choices_advisory_output_path": paths["repo"] / "mods" / "advisory.json",
                    },
                    "pack_choices_output_inside_mods_dir",
                ),
            ]
            for label, extra_kwargs, expected_code in aliasing_checks:
                with self.subTest(aliasing=label):
                    alias_result = build_index(
                        paths["repo"],
                        paths["v1_out"],
                        v2_output_path=paths["v2_out"],
                        approved_origins_path=paths["mod_origins"],
                        pack_choices_path=paths["pack_choices"],
                        pack_choices_origins_path=paths["pack_choices_origins"],
                        **extra_kwargs,
                    )
                    self.assertFalse(alias_result.is_valid)
                    self.assertIn(expected_code, {error.code for error in alias_result.errors})
                    assert_sentinels_intact()

            # 4. Member pin digest mismatch against v2 catalog.
            bad_pin_packs = make_nested_juniper_packs()
            bad_pin_members = bad_pin_packs[0]["members"]
            assert isinstance(bad_pin_members, list)
            first_member = bad_pin_members[0]
            assert isinstance(first_member, dict)
            first_member["sha256"] = "ff" * 32
            bad_pin_path = write_json(paths["repo"] / "bad-pin-choices.json", bad_pin_packs)
            pin_mismatch = build_index(
                paths["repo"],
                paths["v1_out"],
                v2_output_path=paths["v2_out"],
                approved_origins_path=paths["mod_origins"],
                pack_choices_path=bad_pin_path,
                pack_choices_origins_path=paths["pack_choices_origins"],
                pack_choices_advisory_output_path=paths["choices_advisory_out"],
                pack_choices_history_output_path=paths["choices_history_out"],
            )
            self.assertFalse(pin_mismatch.is_valid)
            self.assertIn("member_digest_mismatch", {error.code for error in pin_mismatch.errors})
            assert_sentinels_intact()

            # 5. Range mismatch against pinned dependency release (juniper-shared@2.0.0 vs >=1.0.0,<2.0.0).
            bad_range_path = write_json(
                paths["repo"] / "bad-range-choices.json",
                make_nested_juniper_packs(
                    shared_version="2.0.0",
                    shared_commit=SHARED_COMMIT_V20,
                    shared_sha256=SHARED_SHA_V20,
                ),
            )
            range_mismatch = build_index(
                paths["repo"],
                paths["v1_out"],
                v2_output_path=paths["v2_out"],
                approved_origins_path=paths["mod_origins"],
                pack_choices_path=bad_range_path,
                pack_choices_origins_path=paths["pack_choices_origins"],
                pack_choices_advisory_output_path=paths["choices_advisory_out"],
            )
            self.assertFalse(range_mismatch.is_valid)
            self.assertIn(
                "incompatible_member_range",
                {error.code for error in range_mismatch.errors},
            )
            assert_sentinels_intact()

            # 6. Drift against external accepted pack choices history.
            drifted_path = write_json(
                paths["repo"] / "drifted-choices.json",
                make_nested_juniper_packs(expanded_setting=False),
            )
            drift_result = build_index(
                paths["repo"],
                paths["v1_out"],
                v2_output_path=paths["v2_out"],
                approved_origins_path=paths["mod_origins"],
                pack_choices_path=drifted_path,
                pack_choices_history_path=accepted_history_path,
                pack_choices_advisory_output_path=paths["choices_advisory_out"],
                pack_choices_history_output_path=paths["choices_history_out"],
            )
            self.assertFalse(drift_result.is_valid)
            self.assertIn(
                "history_setting_changed",
                {error.code for error in drift_result.errors},
            )
            assert_sentinels_intact()

            # 7. Cross-pack competing origin: nested pack claims flat pack ID under competing repo.
            competing_nested_pack = copy.deepcopy(make_nested_juniper_packs()[0])
            competing_nested_pack["id"] = "juniper-flat"
            competing_nested_pack["reviewed_origin"] = make_origin(
                COMPETING_REPO,
                CORE_PACK_COMMIT,
                "packs/juniper-flat",
            )
            competing_nested_path = write_json(
                paths["repo"] / "competing-nested.json",
                [competing_nested_pack],
            )
            competing_nested_origins = write_json(
                paths["external"] / "competing-nested-origins.json",
                {"juniper-flat": COMPETING_REPO},
            )
            competing_result = build_index(
                paths["repo"],
                paths["v1_out"],
                v2_output_path=paths["v2_out"],
                approved_origins_path=paths["mod_origins"],
                packs_path=paths["flat_packs"],
                pack_origins_path=paths["flat_pack_origins"],
                pack_choices_path=competing_nested_path,
                pack_choices_origins_path=competing_nested_origins,
                pack_choices_advisory_output_path=paths["choices_advisory_out"],
            )
            self.assertFalse(competing_result.is_valid)
            self.assertIn("competing_origin", {error.code for error in competing_result.errors})
            assert_sentinels_intact()

            # 8. Shadow mods and self-claimed authority inside candidate pack choices JSON.
            shadow_path = write_json(
                paths["repo"] / "shadow-choices.json",
                {"mods": [], "packs": make_nested_juniper_packs()},
            )
            shadow_result = validate_repository(
                paths["repo"],
                approved_origins_path=paths["mod_origins"],
                pack_choices_path=shadow_path,
                pack_choices_origins_path=paths["pack_choices_origins"],
            )
            self.assertFalse(shadow_result.is_valid)
            self.assertIn("shadow_mods_forbidden", {error.code for error in shadow_result.errors})

            self_claim_packs = make_nested_juniper_packs()
            self_claim_packs[0]["official"] = True
            self_claim_path = write_json(paths["repo"] / "self-claim-choices.json", self_claim_packs)
            self_claim_result = validate_repository(
                paths["repo"],
                approved_origins_path=paths["mod_origins"],
                pack_choices_path=self_claim_path,
                pack_choices_origins_path=paths["pack_choices_origins"],
            )
            self.assertFalse(self_claim_result.is_valid)
            self.assertIn(
                "self_claimed_authority",
                {error.code for error in self_claim_result.errors},
            )

    def test_pure_legacy_v1_catalog_bytes_remain_identical_with_opt_in_pack_choices(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo_dir = root / "legacy-repo"
            external_dir = root / "external"
            output_dir = root / "outputs"
            write_json(
                repo_dir / "mods" / "juniper-shared.json",
                {
                    "schema_version": 1,
                    "id": "juniper-shared",
                    "version": "1.0.0",
                    "name": "Juniper Shared",
                    "description": "Synthetic legacy shared module.",
                    "authors": ["Juniper Maintainers"],
                    "repository": MODS_REPO,
                    "commit": SHARED_COMMIT_V10,
                    "subdir": "mods/juniper-shared",
                    "requires": [],
                    "engine_min": "0.1.0",
                    "tags": ["synthetic"],
                    "sha256": SHARED_SHA_V10,
                },
            )
            write_json(
                repo_dir / "mods" / "juniper-base.json",
                {
                    "schema_version": 1,
                    "id": "juniper-base",
                    "version": "1.0.0",
                    "name": "Juniper Base",
                    "description": "Synthetic legacy base module.",
                    "authors": ["Juniper Maintainers"],
                    "repository": MODS_REPO,
                    "commit": BASE_COMMIT_V10,
                    "subdir": "mods/juniper-base",
                    "requires": ["juniper-shared"],
                    "engine_min": "0.1.0",
                    "tags": ["synthetic"],
                    "sha256": BASE_SHA_V10,
                },
            )

            default_v1_out = output_dir / "default-v1.json"
            default_build = build_index(repo_dir, default_v1_out)
            self.assertTrue(
                default_build.is_valid,
                [error.format_line() for error in default_build.errors],
            )

            legacy_pack = {
                "kind": ENTITY_KIND_PACK,
                "id": "juniper-legacy-pack",
                "version": "1.0.0",
                "name": "Juniper Legacy Pack",
                "reviewed_origin": make_origin(
                    NESTED_PACK_REPO,
                    CORE_PACK_COMMIT,
                    "packs/juniper-legacy",
                ),
                "members": [
                    make_mod_pin(
                        "juniper-shared",
                        version="1.0.0",
                        commit=SHARED_COMMIT_V10,
                        subdir="mods/juniper-shared",
                        sha256=SHARED_SHA_V10,
                    ),
                    make_mod_pin(
                        "juniper-base",
                        version="1.0.0",
                        commit=BASE_COMMIT_V10,
                        subdir="mods/juniper-base",
                        sha256=BASE_SHA_V10,
                    ),
                ],
                "presets": {"legacy_mode": True},
            }
            mod_origins_path = write_json(
                external_dir / "mod-origins.json",
                {
                    "juniper-shared": make_mod_origins_map()["juniper-shared"],
                    "juniper-base": make_mod_origins_map()["juniper-base"],
                },
            )
            pack_choices_path = write_json(repo_dir / "legacy-choices.json", [legacy_pack])
            pack_origins_path = write_json(
                external_dir / "pack-origins.json",
                {"juniper-legacy-pack": NESTED_PACK_REPO},
            )
            opt_in_v1_out = output_dir / "opt-in-v1.json"
            opt_in_advisory_out = output_dir / "opt-in-choices-advisory.json"
            opt_in_build = build_index(
                repo_dir,
                opt_in_v1_out,
                approved_origins_path=mod_origins_path,
                pack_choices_path=pack_choices_path,
                pack_choices_origins_path=pack_origins_path,
                pack_choices_advisory_output_path=opt_in_advisory_out,
            )
            self.assertTrue(
                opt_in_build.is_valid,
                [error.format_line() for error in opt_in_build.errors],
            )
            self.assertEqual(opt_in_v1_out.read_bytes(), default_v1_out.read_bytes())


if __name__ == "__main__":
    unittest.main()
