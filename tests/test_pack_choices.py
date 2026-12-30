from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import copy
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest

from scripts.build_index import build_index, render_index_json
from scripts.check_pack_choices import (
    ADVISORY_CHOICES_FORMAT,
    ADVISORY_CHOICES_FORMAT_VERSION,
    MAX_CHOICES_PER_PACK,
    MAX_EXPANSION_DEPTH,
    MAX_RESOLVED_MEMBERS,
    AcceptedPackChoicesHistory,
    check_pack_choices,
    load_external_choices_history,
    main as check_pack_choices_main,
    parse_accepted_choices_history,
)
from scripts.check_pack_default import (
    ENTITY_KIND_MOD,
    ENTITY_KIND_PACK,
    ReviewedModRelease,
    check_pack_defaults,
    parse_accepted_baseline,
    verify_legacy_v1_catalog_unchanged,
)
from scripts.release_history import (
    ModHistory,
    NormalizedCatalog,
    ReleaseRecord,
    WithdrawalInfo,
)
from scripts.release_origins import ApprovedOrigin
from scripts.validate_hub import validate_repository

JUNIPER_PACK_REPO = "https://github.com/example-org/juniper-packs"
JUNIPER_MODS_REPO = "https://github.com/example-org/juniper-mods"
UNTRUSTED_REPO = "https://github.com/untrusted-fork/juniper-unofficial"

PACK_COMMIT_V1 = "1111111111111111111111111111111111111111"
PACK_COMMIT_V2 = "1212121212121212121212121212121212121212"
CORE_COMMIT_V1 = "2222222222222222222222222222222222222222"
BONUS_COMMIT_V1 = "3333333333333333333333333333333333333333"
BONUS_COMMIT_V2 = "3434343434343434343434343434343434343434"
CLASSIC_COMMIT_V1 = "4444444444444444444444444444444444444444"

SHARED_COMMIT_V0 = "9999999999999999999999999999999999999999"
SHARED_COMMIT_V1 = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
SHARED_COMMIT_V2 = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
BASE_COMMIT_V1 = "cccccccccccccccccccccccccccccccccccccccc"
OPTIONAL_COMMIT_V1 = "dddddddddddddddddddddddddddddddddddddddd"
OPTIONAL_COMMIT_V2 = "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"
CLASSIC_MOD_COMMIT_V1 = "ffffffffffffffffffffffffffffffffffffffff"

SHARED_SHA_V0 = "09" * 32
SHARED_SHA_V1 = "11" * 32
SHARED_SHA_V2 = "12" * 32
BASE_SHA_V1 = "21" * 32
OPTIONAL_SHA_V1 = "31" * 32
OPTIONAL_SHA_V2 = "32" * 32
CLASSIC_MOD_SHA_V1 = "41" * 32

PINNED_LEGACY_INDEX_SIZE = 11415
PINNED_LEGACY_INDEX_SHA256 = (
    "7e2f98a440f413b731561517c0bf87f18947b63f196f94a1a5ba43d2c8069eae"
)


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


def make_reviewed_mod(
    mod_id: str,
    *,
    version: str = "1.0.0",
    name: str | None = None,
    repository: str = JUNIPER_MODS_REPO,
    commit: str = SHARED_COMMIT_V1,
    subdir: str | None = None,
    sha256: str = SHARED_SHA_V1,
    requires: list[str] | None = None,
) -> dict[str, object]:
    return {
        "kind": ENTITY_KIND_MOD,
        "id": mod_id,
        "version": version,
        "name": name if name is not None else f"Juniper {mod_id}",
        "reviewed_origin": make_origin(repository, commit, subdir),
        "sha256": sha256,
        "requires": [] if requires is None else list(requires),
    }


def make_mod_pin(
    member_id: str,
    *,
    version: str = "1.0.0",
    repository: str = JUNIPER_MODS_REPO,
    commit: str = SHARED_COMMIT_V1,
    subdir: str | None = None,
    sha256: str = SHARED_SHA_V1,
) -> dict[str, object]:
    return {
        "kind": ENTITY_KIND_MOD,
        "id": member_id,
        "version": version,
        "reviewed_origin": make_origin(repository, commit, subdir),
        "sha256": sha256,
    }


def make_nested_pack_pin(
    pack_id: str,
    *,
    version: str = "1.0.0",
    repository: str = JUNIPER_PACK_REPO,
    commit: str = CORE_COMMIT_V1,
    subdir: str | None = "packs/juniper-core",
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


def make_juniper_reviewed_mods() -> list[dict[str, object]]:
    return [
        make_reviewed_mod(
            "juniper-shared",
            version="1.0.0",
            name="Juniper Shared",
            commit=SHARED_COMMIT_V1,
            subdir="mods/juniper-shared",
            sha256=SHARED_SHA_V1,
        ),
        make_reviewed_mod(
            "juniper-shared",
            version="1.1.0",
            name="Juniper Shared",
            commit=SHARED_COMMIT_V2,
            subdir="mods/juniper-shared",
            sha256=SHARED_SHA_V2,
        ),
        make_reviewed_mod(
            "juniper-base",
            version="1.0.0",
            name="Juniper Base",
            commit=BASE_COMMIT_V1,
            subdir="mods/juniper-base",
            sha256=BASE_SHA_V1,
            requires=["juniper-shared"],
        ),
        make_reviewed_mod(
            "juniper-optional",
            version="1.0.0",
            name="Juniper Optional",
            commit=OPTIONAL_COMMIT_V1,
            subdir="mods/juniper-optional",
            sha256=OPTIONAL_SHA_V1,
            requires=["juniper-shared"],
        ),
        make_reviewed_mod(
            "juniper-optional",
            version="1.1.0",
            name="Juniper Optional",
            commit=OPTIONAL_COMMIT_V2,
            subdir="mods/juniper-optional",
            sha256=OPTIONAL_SHA_V2,
            requires=["juniper-shared"],
        ),
        make_reviewed_mod(
            "juniper-classic",
            version="1.0.0",
            name="Juniper Classic",
            commit=CLASSIC_MOD_COMMIT_V1,
            subdir="mods/juniper-classic",
            sha256=CLASSIC_MOD_SHA_V1,
            requires=["juniper-shared"],
        ),
    ]


def make_juniper_core_pack(
    *,
    version: str = "1.0.0",
    commit: str = CORE_COMMIT_V1,
    members: list[dict[str, object]] | None = None,
    presets: dict[str, object] | None = None,
    extra_fields: dict[str, object] | None = None,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "kind": ENTITY_KIND_PACK,
        "id": "juniper-core",
        "version": version,
        "name": "Juniper Core",
        "reviewed_origin": make_origin(JUNIPER_PACK_REPO, commit, "packs/juniper-core"),
        "members": (
            [
                make_mod_pin(
                    "juniper-shared",
                    version="1.0.0",
                    commit=SHARED_COMMIT_V1,
                    subdir="mods/juniper-shared",
                    sha256=SHARED_SHA_V1,
                ),
                make_mod_pin(
                    "juniper-base",
                    version="1.0.0",
                    commit=BASE_COMMIT_V1,
                    subdir="mods/juniper-base",
                    sha256=BASE_SHA_V1,
                ),
            ]
            if members is None
            else members
        ),
        "presets": {"core_balance": True} if presets is None else presets,
    }
    if extra_fields is not None:
        payload.update(extra_fields)
    return payload


def make_juniper_bonus_pack(
    *,
    version: str = "1.0.0",
    commit: str = BONUS_COMMIT_V1,
    shared_version: str = "1.0.0",
    shared_commit: str = SHARED_COMMIT_V1,
    shared_sha256: str = SHARED_SHA_V1,
    optional_version: str = "1.0.0",
    optional_commit: str = OPTIONAL_COMMIT_V1,
    optional_sha256: str = OPTIONAL_SHA_V1,
    presets: dict[str, object] | None = None,
    extra_fields: dict[str, object] | None = None,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "kind": ENTITY_KIND_PACK,
        "id": "juniper-bonus",
        "version": version,
        "name": "Juniper Bonus",
        "reviewed_origin": make_origin(JUNIPER_PACK_REPO, commit, "packs/juniper-bonus"),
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
                version=optional_version,
                commit=optional_commit,
                subdir="mods/juniper-optional",
                sha256=optional_sha256,
            ),
        ],
        "presets": {"bonus_encounters": True} if presets is None else presets,
    }
    if extra_fields is not None:
        payload.update(extra_fields)
    return payload


def make_juniper_pack(
    *,
    version: str = "1.0.0",
    commit: str = PACK_COMMIT_V1,
    repository: str = JUNIPER_PACK_REPO,
    members: list[dict[str, object]] | None = None,
    presets: dict[str, object] | None = None,
    default_choice: str = "standard",
    choices: list[dict[str, object]] | None = None,
    extra_fields: dict[str, object] | None = None,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "kind": ENTITY_KIND_PACK,
        "id": "juniper-pack",
        "version": version,
        "name": "Juniper Collection",
        "reviewed_origin": make_origin(repository, commit, "packs/juniper"),
        "members": (
            [
                make_nested_pack_pin(
                    "juniper-core",
                    version="1.0.0",
                    commit=CORE_COMMIT_V1,
                    subdir="packs/juniper-core",
                ),
            ]
            if members is None
            else members
        ),
        "presets": (
            {
                "difficulty": "standard",
                "level_cap": 50,
                "optional_module": False,
            }
            if presets is None
            else presets
        ),
        "default_choice": default_choice,
        "choices": (
            [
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
                            version="1.0.0",
                            commit=BONUS_COMMIT_V1,
                            subdir="packs/juniper-bonus",
                        ),
                    ],
                    "settings": {
                        "optional_module": True,
                    },
                },
            ]
            if choices is None
            else choices
        ),
    }
    if extra_fields is not None:
        payload.update(extra_fields)
    return payload


def make_accepted_juniper_history() -> AcceptedPackChoicesHistory:
    initial = check_pack_choices(
        make_juniper_reviewed_mods(),
        [make_juniper_core_pack(), make_juniper_bonus_pack(), make_juniper_pack()],
    )
    assert initial.is_valid, [error.format_line() for error in initial.errors]
    assert initial.advisory_catalog is not None
    history, errors = parse_accepted_choices_history(
        initial.advisory_catalog.to_accepted_history_dict()
    )
    assert history is not None, [error.format_line() for error in errors]
    assert errors == ()
    return history


class JuniperSharedDependencyTests(unittest.TestCase):
    def test_diamond_shared_dependency_deduplicates_without_losing_declared_order(self) -> None:
        reviewed_mods = make_juniper_reviewed_mods()
        candidate_packs = [
            make_juniper_core_pack(),
            make_juniper_bonus_pack(),
            make_juniper_pack(),
        ]

        result = check_pack_choices(reviewed_mods, candidate_packs)

        self.assertTrue(result.is_valid, [error.format_line() for error in result.errors])
        assert result.advisory_catalog is not None
        self.assertEqual(result.advisory_catalog.format, ADVISORY_CHOICES_FORMAT)
        self.assertEqual(result.advisory_catalog.format_version, ADVISORY_CHOICES_FORMAT_VERSION)

        packs_by_id = {pack.pack_id: pack for pack in result.advisory_catalog.packs}
        juniper_pack = packs_by_id["juniper-pack"]
        self.assertEqual(juniper_pack.default_choice, "standard")

        choices_by_id = {choice.choice_id: choice for choice in juniper_pack.choices}
        self.assertEqual(sorted(choices_by_id), ["expanded", "standard"])

        standard_ids = [member.member_id for member in choices_by_id["standard"].members]
        expanded_ids = [member.member_id for member in choices_by_id["expanded"].members]
        self.assertEqual(standard_ids, ["juniper-shared", "juniper-base"])
        self.assertEqual(expanded_ids, ["juniper-shared", "juniper-base", "juniper-optional"])
        self.assertEqual(choices_by_id["expanded"].members[0].version, "1.0.0")
        self.assertEqual(choices_by_id["expanded"].members[0].sha256, SHARED_SHA_V1)
        self.assertEqual(
            dict(choices_by_id["standard"].settings),
            {"difficulty": "standard", "level_cap": 50, "optional_module": False},
        )
        self.assertEqual(
            dict(choices_by_id["expanded"].settings),
            {"difficulty": "standard", "level_cap": 50, "optional_module": True},
        )

    def test_diamond_dedup_preserves_non_first_declared_position_of_shared_member(self) -> None:
        core_reversed_order = make_juniper_core_pack(
            members=[
                make_mod_pin(
                    "juniper-base",
                    version="1.0.0",
                    commit=BASE_COMMIT_V1,
                    subdir="mods/juniper-base",
                    sha256=BASE_SHA_V1,
                ),
                make_mod_pin(
                    "juniper-shared",
                    version="1.0.0",
                    commit=SHARED_COMMIT_V1,
                    subdir="mods/juniper-shared",
                    sha256=SHARED_SHA_V1,
                ),
            ]
        )

        result = check_pack_choices(
            make_juniper_reviewed_mods(),
            [core_reversed_order, make_juniper_bonus_pack(), make_juniper_pack()],
        )

        self.assertTrue(result.is_valid, [error.format_line() for error in result.errors])
        assert result.advisory_catalog is not None
        juniper_pack = {pack.pack_id: pack for pack in result.advisory_catalog.packs}[
            "juniper-pack"
        ]
        expanded = juniper_pack.choice_map()["expanded"]
        self.assertEqual(
            [member.member_id for member in expanded.members],
            ["juniper-base", "juniper-shared", "juniper-optional"],
        )

    def test_nested_pack_explicit_choice_pin_resolves_selected_branch(self) -> None:
        core_with_choices = make_juniper_core_pack(
            presets={"core_balance": True, "classic_mode": False},
            extra_fields={
                "default_choice": "modern",
                "choices": [
                    {"id": "modern", "members": [], "settings": {}},
                    {
                        "id": "classic",
                        "members": [
                            make_mod_pin(
                                "juniper-classic",
                                version="1.0.0",
                                commit=CLASSIC_MOD_COMMIT_V1,
                                subdir="mods/juniper-classic",
                                sha256=CLASSIC_MOD_SHA_V1,
                            ),
                        ],
                        "settings": {"classic_mode": True},
                    },
                ],
            },
        )
        parent = make_juniper_pack(
            members=[],
            choices=[
                {
                    "id": "standard",
                    "members": [
                        make_nested_pack_pin(
                            "juniper-core",
                            version="1.0.0",
                            commit=CORE_COMMIT_V1,
                            subdir="packs/juniper-core",
                            choice="modern",
                        )
                    ],
                    "settings": {},
                },
                {
                    "id": "retro",
                    "members": [
                        make_nested_pack_pin(
                            "juniper-core",
                            version="1.0.0",
                            commit=CORE_COMMIT_V1,
                            subdir="packs/juniper-core",
                            choice="classic",
                        )
                    ],
                    "settings": {"difficulty": "retro"},
                },
            ],
        )

        result = check_pack_choices(
            make_juniper_reviewed_mods(),
            [core_with_choices, parent],
        )

        self.assertTrue(result.is_valid, [error.format_line() for error in result.errors])
        assert result.advisory_catalog is not None
        juniper_pack = {pack.pack_id: pack for pack in result.advisory_catalog.packs}[
            "juniper-pack"
        ]
        self.assertEqual(
            [member.member_id for member in juniper_pack.choice_map()["standard"].members],
            ["juniper-shared", "juniper-base"],
        )
        self.assertEqual(
            [member.member_id for member in juniper_pack.choice_map()["retro"].members],
            ["juniper-shared", "juniper-base", "juniper-classic"],
        )
        self.assertEqual(
            juniper_pack.choice_map()["retro"].nested_pins[0].choice_id,
            "classic",
        )

    def test_resolved_default_matches_real_flat_pack_default_checker(self) -> None:
        reviewed_mods = make_juniper_reviewed_mods()
        result = check_pack_choices(
            reviewed_mods,
            [make_juniper_core_pack(), make_juniper_bonus_pack(), make_juniper_pack()],
        )

        self.assertTrue(result.is_valid, [error.format_line() for error in result.errors])
        assert result.advisory_catalog is not None

        flat_candidates = [pack.to_flat_default_dict() for pack in result.advisory_catalog.packs]
        flat_result = check_pack_defaults(reviewed_mods, flat_candidates)

        self.assertTrue(flat_result.is_valid, [error.format_line() for error in flat_result.errors])
        assert flat_result.advisory_catalog is not None
        flat_juniper = {pack.pack_id: pack for pack in flat_result.advisory_catalog.packs}[
            "juniper-pack"
        ]
        self.assertEqual(
            [member.member_id for member in flat_juniper.members],
            ["juniper-shared", "juniper-base"],
        )


class InvalidGraphAndBoundsTests(unittest.TestCase):
    def test_rejects_self_cycle_two_cycle_and_three_cycle_with_combination_and_refs(self) -> None:
        mods = make_juniper_reviewed_mods()
        self_cycle_pack = make_juniper_core_pack(
            members=[
                make_nested_pack_pin(
                    "juniper-core",
                    version="1.0.0",
                    commit=CORE_COMMIT_V1,
                    subdir="packs/juniper-core",
                )
            ]
        )
        self_result = check_pack_choices(mods, [self_cycle_pack])
        self.assertFalse(self_result.is_valid)
        self.assertIsNone(self_result.advisory_catalog)
        cycle_errors = [error for error in self_result.errors if error.code == "pack_cycle"]
        self.assertTrue(cycle_errors)
        self.assertEqual(cycle_errors[0].combination, "juniper-core@1.0.0#default")
        self.assertIn("pack:juniper-core@1.0.0", cycle_errors[0].blocking_refs)

        pack_alpha = {
            "kind": ENTITY_KIND_PACK,
            "id": "juniper-alpha",
            "version": "1.0.0",
            "name": "Juniper Alpha",
            "reviewed_origin": make_origin(JUNIPER_PACK_REPO, PACK_COMMIT_V1, "packs/alpha"),
            "members": [
                make_nested_pack_pin(
                    "juniper-beta",
                    version="1.0.0",
                    commit=CORE_COMMIT_V1,
                    subdir="packs/beta",
                )
            ],
            "presets": {"mode": "a"},
        }
        pack_beta = {
            "kind": ENTITY_KIND_PACK,
            "id": "juniper-beta",
            "version": "1.0.0",
            "name": "Juniper Beta",
            "reviewed_origin": make_origin(JUNIPER_PACK_REPO, CORE_COMMIT_V1, "packs/beta"),
            "members": [
                make_nested_pack_pin(
                    "juniper-gamma",
                    version="1.0.0",
                    commit=BONUS_COMMIT_V1,
                    subdir="packs/gamma",
                )
            ],
            "presets": {"mode": "b"},
        }
        pack_gamma = {
            "kind": ENTITY_KIND_PACK,
            "id": "juniper-gamma",
            "version": "1.0.0",
            "name": "Juniper Gamma",
            "reviewed_origin": make_origin(JUNIPER_PACK_REPO, BONUS_COMMIT_V1, "packs/gamma"),
            "members": [
                make_nested_pack_pin(
                    "juniper-alpha",
                    version="1.0.0",
                    commit=PACK_COMMIT_V1,
                    subdir="packs/alpha",
                )
            ],
            "presets": {"mode": "c"},
        }

        three_cycle_result = check_pack_choices(mods, [pack_alpha, pack_beta, pack_gamma])
        self.assertFalse(three_cycle_result.is_valid)
        self.assertIsNone(three_cycle_result.advisory_catalog)
        alpha_cycles = [
            error
            for error in three_cycle_result.errors
            if error.code == "pack_cycle" and error.combination == "juniper-alpha@1.0.0#default"
        ]
        self.assertEqual(len(alpha_cycles), 1)
        self.assertEqual(
            alpha_cycles[0].blocking_refs,
            (
                "pack:juniper-alpha@1.0.0#default",
                "pack:juniper-beta@1.0.0#default",
                "pack:juniper-gamma@1.0.0#default",
                "pack:juniper-alpha@1.0.0",
            ),
        )

    def test_rejects_unresolved_member_nested_pack_and_mod_requires(self) -> None:
        mods = make_juniper_reviewed_mods()
        missing_mod_pack = make_juniper_pack(
            choices=[
                {"id": "standard", "members": [], "settings": {}},
                {
                    "id": "broken-alt",
                    "members": [
                        make_mod_pin(
                            "juniper-ghost",
                            version="1.0.0",
                            commit=OPTIONAL_COMMIT_V1,
                            subdir="mods/juniper-ghost",
                            sha256=OPTIONAL_SHA_V1,
                        )
                    ],
                    "settings": {},
                },
            ]
        )

        missing_mod_result = check_pack_choices(
            mods, [make_juniper_core_pack(), missing_mod_pack]
        )
        self.assertFalse(missing_mod_result.is_valid)
        self.assertIsNone(missing_mod_result.advisory_catalog)
        self.assertTrue(
            any(
                error.code == "unknown_member"
                and error.combination == "juniper-pack@1.0.0#broken-alt"
                and "mod:juniper-ghost@1.0.0" in error.blocking_refs
                for error in missing_mod_result.errors
            )
        )

        missing_nested_pack = make_juniper_pack(
            choices=[
                {"id": "standard", "members": [], "settings": {}},
                {
                    "id": "expanded",
                    "members": [
                        make_nested_pack_pin(
                            "juniper-missing-subpack",
                            version="1.0.0",
                            commit=BONUS_COMMIT_V1,
                            subdir="packs/missing",
                        )
                    ],
                    "settings": {},
                },
            ]
        )
        missing_nested_result = check_pack_choices(
            mods, [make_juniper_core_pack(), missing_nested_pack]
        )
        self.assertFalse(missing_nested_result.is_valid)
        self.assertIsNone(missing_nested_result.advisory_catalog)
        self.assertTrue(
            any(
                error.code == "unresolved_nested_pack"
                and error.combination == "juniper-pack@1.0.0#expanded"
                for error in missing_nested_result.errors
            )
        )

        missing_requires_pack = make_juniper_core_pack(
            members=[
                make_mod_pin(
                    "juniper-base",
                    version="1.0.0",
                    commit=BASE_COMMIT_V1,
                    subdir="mods/juniper-base",
                    sha256=BASE_SHA_V1,
                )
            ]
        )
        missing_req_result = check_pack_choices(mods, [missing_requires_pack])
        self.assertFalse(missing_req_result.is_valid)
        self.assertTrue(
            any(
                error.code == "unresolved_mod_dependency"
                and error.combination == "juniper-core@1.0.0#default"
                and "mod:juniper-shared" in error.blocking_refs
                for error in missing_req_result.errors
            )
        )

    def test_rejects_conflicting_shared_source_pins_and_competing_origins(self) -> None:
        mods = make_juniper_reviewed_mods()
        conflicting_bonus = make_juniper_bonus_pack(
            shared_version="1.1.0",
            shared_commit=SHARED_COMMIT_V2,
            shared_sha256=SHARED_SHA_V2,
        )

        conflict_result = check_pack_choices(
            mods,
            [make_juniper_core_pack(), conflicting_bonus, make_juniper_pack()],
        )

        self.assertFalse(conflict_result.is_valid)
        self.assertIsNone(conflict_result.advisory_catalog)
        conflict_errors = [
            error
            for error in conflict_result.errors
            if error.code == "conflicting_source_pin"
        ]
        self.assertEqual(len(conflict_errors), 1)
        self.assertEqual(conflict_errors[0].combination, "juniper-pack@1.0.0#expanded")
        self.assertEqual(len(conflict_errors[0].blocking_refs), 2)

        unreviewed_origin_result = check_pack_choices(
            mods,
            [make_juniper_core_pack(), make_juniper_bonus_pack(), make_juniper_pack()],
            reviewed_pack_origins={
                "juniper-core": JUNIPER_PACK_REPO,
                "juniper-bonus": JUNIPER_PACK_REPO,
            },
        )
        self.assertFalse(unreviewed_origin_result.is_valid)
        self.assertIn(
            "unreviewed_origin", {error.code for error in unreviewed_origin_result.errors}
        )

        competing_origin_result = check_pack_choices(
            mods,
            [
                make_juniper_core_pack(),
                make_juniper_bonus_pack(),
                make_juniper_pack(repository=UNTRUSTED_REPO),
            ],
            reviewed_pack_origins={
                "juniper-core": JUNIPER_PACK_REPO,
                "juniper-bonus": JUNIPER_PACK_REPO,
                "juniper-pack": JUNIPER_PACK_REPO,
            },
        )
        self.assertFalse(competing_origin_result.is_valid)
        self.assertIn(
            "competing_origin", {error.code for error in competing_origin_result.errors}
        )

        # Conflicting nested pack choice in the same combination
        core_two_choices = make_juniper_core_pack(
            presets={"core_balance": True, "classic_mode": False},
            extra_fields={
                "default_choice": "modern",
                "choices": [
                    {"id": "modern", "members": [], "settings": {}},
                    {"id": "classic", "members": [], "settings": {"classic_mode": True}},
                ],
            },
        )
        conflicting_nested_pack = make_juniper_pack(
            members=[
                make_nested_pack_pin(
                    "juniper-core",
                    version="1.0.0",
                    commit=CORE_COMMIT_V1,
                    subdir="packs/juniper-core",
                    choice="modern",
                )
            ],
            choices=[
                {"id": "standard", "members": [], "settings": {}},
                {
                    "id": "conflicting-choice",
                    "members": [
                        make_nested_pack_pin(
                            "juniper-core",
                            version="1.0.0",
                            commit=CORE_COMMIT_V1,
                            subdir="packs/juniper-core",
                            choice="classic",
                        )
                    ],
                    "settings": {},
                },
            ],
        )
        conflicting_nested_result = check_pack_choices(
            mods, [core_two_choices, conflicting_nested_pack]
        )
        self.assertFalse(conflicting_nested_result.is_valid)
        self.assertTrue(
            any(
                error.code == "conflicting_nested_pack"
                and error.combination == "juniper-pack@1.0.0#conflicting-choice"
                for error in conflicting_nested_result.errors
            )
        )

    def test_rejects_invalid_default_exclusions_and_mutually_exclusive_requirements(self) -> None:
        mods = make_juniper_reviewed_mods()

        bad_default = make_juniper_pack(default_choice="nonexistent")
        bad_default_result = check_pack_choices(
            mods, [make_juniper_core_pack(), make_juniper_bonus_pack(), bad_default]
        )
        self.assertFalse(bad_default_result.is_valid)
        self.assertIsNone(bad_default_result.advisory_catalog)
        self.assertTrue(
            any(
                error.code == "invalid_default_choice"
                and error.combination == "juniper-pack@1.0.0#nonexistent"
                for error in bad_default_result.errors
            )
        )

        core_excluding_optional = make_juniper_core_pack(
            extra_fields={"excludes": ["juniper-optional"]}
        )
        exclusion_result = check_pack_choices(
            mods,
            [core_excluding_optional, make_juniper_bonus_pack(), make_juniper_pack()],
        )
        self.assertFalse(exclusion_result.is_valid)
        self.assertIsNone(exclusion_result.advisory_catalog)
        self.assertTrue(
            any(
                error.code == "exclusion_conflict"
                and error.combination == "juniper-pack@1.0.0#expanded"
                and "juniper-optional" in error.blocking_refs
                for error in exclusion_result.errors
            )
        )

        mutually_exclusive_pack = make_juniper_pack(
            extra_fields={"mutually_exclusive": [["juniper-base", "juniper-optional"]]}
        )
        mutex_result = check_pack_choices(
            mods,
            [make_juniper_core_pack(), make_juniper_bonus_pack(), mutually_exclusive_pack],
        )
        self.assertFalse(mutex_result.is_valid)
        self.assertIsNone(mutex_result.advisory_catalog)
        self.assertTrue(
            any(
                error.code == "mutually_exclusive_conflict"
                and error.combination == "juniper-pack@1.0.0#expanded"
                and error.blocking_refs == ("juniper-base", "juniper-optional")
                for error in mutex_result.errors
            )
        )

    def test_rejects_unknown_settings_type_mismatch_dynamic_keys_and_self_claims(self) -> None:
        mods = make_juniper_reviewed_mods()

        unknown_setting_pack = make_juniper_pack(
            choices=[
                {"id": "standard", "members": [], "settings": {}},
                {
                    "id": "expanded",
                    "members": [
                        make_nested_pack_pin(
                            "juniper-bonus",
                            version="1.0.0",
                            commit=BONUS_COMMIT_V1,
                            subdir="packs/juniper-bonus",
                        )
                    ],
                    "settings": {"undeclared_toggle": True},
                },
            ]
        )
        unknown_setting_result = check_pack_choices(
            mods, [make_juniper_core_pack(), make_juniper_bonus_pack(), unknown_setting_pack]
        )
        self.assertFalse(unknown_setting_result.is_valid)
        self.assertTrue(
            any(
                error.code == "unknown_setting"
                and error.combination == "juniper-pack@1.0.0#expanded"
                and error.blocking_refs == ("undeclared_toggle",)
                for error in unknown_setting_result.errors
            )
        )

        wrong_type_pack = make_juniper_pack(
            choices=[
                {"id": "standard", "members": [], "settings": {}},
                {
                    "id": "expanded",
                    "members": [
                        make_nested_pack_pin(
                            "juniper-bonus",
                            version="1.0.0",
                            commit=BONUS_COMMIT_V1,
                            subdir="packs/juniper-bonus",
                        )
                    ],
                    "settings": {"level_cap": True},
                },
            ]
        )
        wrong_type_result = check_pack_choices(
            mods, [make_juniper_core_pack(), make_juniper_bonus_pack(), wrong_type_pack]
        )
        self.assertFalse(wrong_type_result.is_valid)
        self.assertIn(
            "invalid_setting_value", {error.code for error in wrong_type_result.errors}
        )

        dynamic_pack = make_juniper_pack(extra_fields={"any_of": ["juniper-optional"]})
        dynamic_result = check_pack_choices(
            mods, [make_juniper_core_pack(), make_juniper_bonus_pack(), dynamic_pack]
        )
        self.assertFalse(dynamic_result.is_valid)
        self.assertIn(
            "dynamic_choice_forbidden", {error.code for error in dynamic_result.errors}
        )

        self_claim_pack = make_juniper_pack(extra_fields={"official": True})
        self_claim_result = check_pack_choices(
            mods, [make_juniper_core_pack(), make_juniper_bonus_pack(), self_claim_pack]
        )
        self.assertFalse(self_claim_result.is_valid)
        self.assertIn(
            "self_claimed_authority", {error.code for error in self_claim_result.errors}
        )

        floating_version_pack = make_juniper_core_pack(
            members=[
                make_mod_pin(
                    "juniper-shared",
                    version=">=1.0.0",
                    commit=SHARED_COMMIT_V1,
                    subdir="mods/juniper-shared",
                    sha256=SHARED_SHA_V1,
                )
            ]
        )
        floating_result = check_pack_choices(mods, [floating_version_pack])
        self.assertFalse(floating_result.is_valid)
        self.assertIn("invalid_version", {error.code for error in floating_result.errors})

    def test_enforces_expansion_depth_resolved_member_and_choice_bounds(self) -> None:
        mods = make_juniper_reviewed_mods()

        deep_packs: list[dict[str, object]] = []
        total_levels = MAX_EXPANSION_DEPTH + 2
        for level in range(total_levels):
            pack_id = f"juniper-depth-{level}"
            commit = f"{level + 1:040x}"
            if level == total_levels - 1:
                members = [
                    make_mod_pin(
                        "juniper-shared",
                        version="1.0.0",
                        commit=SHARED_COMMIT_V1,
                        subdir="mods/juniper-shared",
                        sha256=SHARED_SHA_V1,
                    )
                ]
            else:
                next_commit = f"{level + 2:040x}"
                members = [
                    make_nested_pack_pin(
                        f"juniper-depth-{level + 1}",
                        version="1.0.0",
                        commit=next_commit,
                        subdir=f"packs/depth-{level + 1}",
                    )
                ]
            deep_packs.append(
                {
                    "kind": ENTITY_KIND_PACK,
                    "id": pack_id,
                    "version": "1.0.0",
                    "name": f"Depth {level}",
                    "reviewed_origin": make_origin(
                        JUNIPER_PACK_REPO, commit, f"packs/depth-{level}"
                    ),
                    "members": members,
                    "presets": {"depth": level},
                }
            )

        depth_result = check_pack_choices(mods, deep_packs)
        self.assertFalse(depth_result.is_valid)
        self.assertIsNone(depth_result.advisory_catalog)
        self.assertIn(
            "expansion_depth_exceeded", {error.code for error in depth_result.errors}
        )

        too_many_mods: list[dict[str, object]] = []
        chunk_packs: list[dict[str, object]] = []
        total_mods = MAX_RESOLVED_MEMBERS + 1
        for mod_index in range(total_mods):
            mod_id = f"juniper-m-{mod_index}"
            mod_commit = f"{mod_index + 100:040x}"
            mod_sha = f"{mod_index + 100:064x}"
            too_many_mods.append(
                make_reviewed_mod(
                    mod_id,
                    version="1.0.0",
                    commit=mod_commit,
                    subdir=f"mods/{mod_id}",
                    sha256=mod_sha,
                )
            )
        chunk_size = 25
        for chunk_index in range(0, total_mods, chunk_size):
            chunk_id = f"juniper-chunk-{chunk_index}"
            chunk_commit = f"{chunk_index + 500:040x}"
            chunk_pins = [
                make_mod_pin(
                    f"juniper-m-{item_index}",
                    version="1.0.0",
                    commit=f"{item_index + 100:040x}",
                    subdir=f"mods/juniper-m-{item_index}",
                    sha256=f"{item_index + 100:064x}",
                )
                for item_index in range(chunk_index, min(chunk_index + chunk_size, total_mods))
            ]
            chunk_packs.append(
                {
                    "kind": ENTITY_KIND_PACK,
                    "id": chunk_id,
                    "version": "1.0.0",
                    "name": f"Chunk {chunk_index}",
                    "reviewed_origin": make_origin(
                        JUNIPER_PACK_REPO, chunk_commit, f"packs/{chunk_id}"
                    ),
                    "members": chunk_pins,
                    "presets": {"chunk": chunk_index},
                }
            )
        root_over_limit = {
            "kind": ENTITY_KIND_PACK,
            "id": "juniper-root-over",
            "version": "1.0.0",
            "name": "Root Over Limit",
            "reviewed_origin": make_origin(JUNIPER_PACK_REPO, PACK_COMMIT_V1, "packs/over"),
            "members": [
                make_nested_pack_pin(
                    str(chunk["id"]),
                    version="1.0.0",
                    commit=str(chunk["reviewed_origin"]["commit"]),  # type: ignore[index]
                    subdir=str(chunk["reviewed_origin"]["subdir"]),  # type: ignore[index]
                )
                for chunk in chunk_packs
            ],
            "presets": {"over": True},
        }
        member_limit_result = check_pack_choices(
            too_many_mods, [*chunk_packs, root_over_limit]
        )
        self.assertFalse(member_limit_result.is_valid)
        self.assertIn(
            "expansion_limit_exceeded", {error.code for error in member_limit_result.errors}
        )

        too_many_choices_pack = make_juniper_pack(
            default_choice="choice-0",
            choices=[
                {"id": f"choice-{index}", "members": [], "settings": {}}
                for index in range(MAX_CHOICES_PER_PACK + 1)
            ],
        )
        choices_limit_result = check_pack_choices(
            mods, [make_juniper_core_pack(), too_many_choices_pack]
        )
        self.assertFalse(choices_limit_result.is_valid)
        self.assertIn(
            "too_many_choices", {error.code for error in choices_limit_result.errors}
        )


class FrozenAcceptedHistoryTests(unittest.TestCase):
    def test_rejects_mutating_only_nondefault_choice_setting_order_member_or_nested_pin(
        self,
    ) -> None:
        mods = make_juniper_reviewed_mods()
        accepted_history = make_accepted_juniper_history()
        flat_baseline_raw: dict[str, object] = {
            "packs": [pack.to_flat_default_dict() for pack in accepted_history.packs],
            "approved_origins": accepted_history.origin_map(),
        }
        flat_baseline, flat_baseline_errors = parse_accepted_baseline(flat_baseline_raw)
        assert flat_baseline is not None and flat_baseline_errors == ()

        mutated_setting_pack = make_juniper_pack()
        mutated_setting_pack["choices"][1]["settings"] = {  # type: ignore[index]
            "optional_module": True,
            "difficulty": "hard",
        }
        setting_result = check_pack_choices(
            mods,
            [make_juniper_core_pack(), make_juniper_bonus_pack(), mutated_setting_pack],
            accepted_history=accepted_history,
        )
        self.assertFalse(setting_result.is_valid)
        self.assertIsNone(setting_result.advisory_catalog)
        self.assertTrue(
            any(
                error.code == "history_setting_changed"
                and error.combination == "juniper-pack@1.0.0#expanded"
                for error in setting_result.errors
            )
        )

        # Prove #6 flat-default checker alone accepts the unchanged default!
        unchecked_default = check_pack_choices(
            mods,
            [make_juniper_core_pack(), make_juniper_bonus_pack(), mutated_setting_pack],
        )
        assert unchecked_default.is_valid and unchecked_default.advisory_catalog is not None
        flat_only = check_pack_defaults(
            mods,
            [pack.to_flat_default_dict() for pack in unchecked_default.advisory_catalog.packs],
            accepted_baseline=flat_baseline,
        )
        self.assertTrue(flat_only.is_valid)

        # Mutate only nondefault choice member application order (swap juniper-classic & juniper-optional)
        mutated_order_pack = make_juniper_pack(
            choices=[
                {"id": "standard", "members": [], "settings": {}},
                {
                    "id": "expanded",
                    "members": [
                        make_mod_pin(
                            "juniper-optional",
                            version="1.0.0",
                            commit=OPTIONAL_COMMIT_V1,
                            subdir="mods/juniper-optional",
                            sha256=OPTIONAL_SHA_V1,
                        ),
                        make_mod_pin(
                            "juniper-classic",
                            version="1.0.0",
                            commit=CLASSIC_MOD_COMMIT_V1,
                            subdir="mods/juniper-classic",
                            sha256=CLASSIC_MOD_SHA_V1,
                        ),
                    ],
                    "settings": {"optional_module": True},
                },
            ]
        )
        member_set_result = check_pack_choices(
            mods,
            [make_juniper_core_pack(), make_juniper_bonus_pack(), mutated_order_pack],
            accepted_history=accepted_history,
        )
        self.assertFalse(member_set_result.is_valid)
        self.assertIn(
            "history_member_set_changed", {error.code for error in member_set_result.errors}
        )

        # Exact member application order mutation on nondefault choice with same member set
        two_optional_pack = make_juniper_pack(
            choices=[
                {"id": "standard", "members": [], "settings": {}},
                {
                    "id": "expanded",
                    "members": [
                        make_mod_pin(
                            "juniper-optional",
                            version="1.0.0",
                            commit=OPTIONAL_COMMIT_V1,
                            subdir="mods/juniper-optional",
                            sha256=OPTIONAL_SHA_V1,
                        ),
                        make_mod_pin(
                            "juniper-classic",
                            version="1.0.0",
                            commit=CLASSIC_MOD_COMMIT_V1,
                            subdir="mods/juniper-classic",
                            sha256=CLASSIC_MOD_SHA_V1,
                        ),
                    ],
                    "settings": {"optional_module": True},
                },
            ]
        )
        baseline_order_res = check_pack_choices(
            mods, [make_juniper_core_pack(), two_optional_pack]
        )
        assert baseline_order_res.is_valid and baseline_order_res.advisory_catalog is not None
        order_history, order_errs = parse_accepted_choices_history(
            baseline_order_res.advisory_catalog.to_accepted_history_dict()
        )
        assert order_history is not None and order_errs == ()

        swapped_order_pack = copy.deepcopy(two_optional_pack)
        swapped_order_pack["choices"][1]["members"].reverse()  # type: ignore[index]
        order_mutated_result = check_pack_choices(
            mods,
            [make_juniper_core_pack(), swapped_order_pack],
            accepted_history=order_history,
        )
        self.assertFalse(order_mutated_result.is_valid)
        self.assertTrue(
            any(
                error.code == "history_member_order_changed"
                and error.combination == "juniper-pack@1.0.0#expanded"
                for error in order_mutated_result.errors
            )
        )

        # Mutate only nondefault nested pin version (juniper-bonus 1.0.0 -> 1.1.0 with newer optional)
        bonus_v2 = make_juniper_bonus_pack(
            version="1.1.0",
            commit=BONUS_COMMIT_V2,
            optional_version="1.1.0",
            optional_commit=OPTIONAL_COMMIT_V2,
            optional_sha256=OPTIONAL_SHA_V2,
        )
        nested_pin_mutated_pack = make_juniper_pack()
        nested_pin_mutated_pack["choices"][1]["members"] = [  # type: ignore[index]
            make_nested_pack_pin(
                "juniper-bonus",
                version="1.1.0",
                commit=BONUS_COMMIT_V2,
                subdir="packs/juniper-bonus",
            )
        ]
        nested_pin_result = check_pack_choices(
            mods,
            [
                make_juniper_core_pack(),
                make_juniper_bonus_pack(),
                bonus_v2,
                nested_pin_mutated_pack,
            ],
            accepted_history=accepted_history,
        )
        self.assertFalse(nested_pin_result.is_valid)
        nested_codes = {error.code for error in nested_pin_result.errors}
        self.assertIn("history_nested_pin_changed", nested_codes)
        self.assertIn("history_member_version_changed", nested_codes)

        # Mutate choice set (remove nondefault choice under existing version)
        dropped_choice_pack = make_juniper_pack(
            choices=[{"id": "standard", "members": [], "settings": {}}]
        )
        dropped_choice_result = check_pack_choices(
            mods,
            [make_juniper_core_pack(), make_juniper_bonus_pack(), dropped_choice_pack],
            accepted_history=accepted_history,
        )
        self.assertFalse(dropped_choice_result.is_valid)
        self.assertIn(
            "history_choice_set_changed",
            {error.code for error in dropped_choice_result.errors},
        )

        # Mutate default_choice under existing version
        flipped_default_pack = make_juniper_pack(default_choice="expanded")
        flipped_default_result = check_pack_choices(
            mods,
            [make_juniper_core_pack(), make_juniper_bonus_pack(), flipped_default_pack],
            accepted_history=accepted_history,
        )
        self.assertFalse(flipped_default_result.is_valid)
        self.assertIn(
            "history_default_choice_changed",
            {error.code for error in flipped_default_result.errors},
        )

        # Mutate nested subpack setting under existing parent version
        mutated_bonus_setting = make_juniper_bonus_pack(presets={"bonus_encounters": False})
        nested_setting_result = check_pack_choices(
            mods,
            [make_juniper_core_pack(), mutated_bonus_setting, make_juniper_pack()],
            accepted_history=accepted_history,
        )
        self.assertFalse(nested_setting_result.is_valid)
        self.assertTrue(
            any(
                error.code == "history_setting_changed"
                and error.combination == "juniper-pack@1.0.0#expanded"
                for error in nested_setting_result.errors
            )
        )

    def test_external_history_loader_rejects_history_inside_candidate_repo(self) -> None:
        accepted = make_accepted_juniper_history()
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = Path(temp_dir) / "candidate-repo"
            repo_root.mkdir()
            inside_history = repo_root / "accepted-history.json"
            inside_history.write_text(
                json.dumps(
                    {
                        "packs": [pack.to_advisory_dict() for pack in accepted.packs],
                        "approved_origins": accepted.origin_map(),
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            outside_history = Path(temp_dir) / "external-history.json"
            outside_history.write_text(
                inside_history.read_text(encoding="utf-8"), encoding="utf-8"
            )

            rejected, rejected_errors = load_external_choices_history(
                inside_history, forbidden_root=repo_root
            )
            self.assertIsNone(rejected)
            self.assertIn("baseline_inside_candidate", {e.code for e in rejected_errors})

            loaded, loaded_errors = load_external_choices_history(
                outside_history, forbidden_root=repo_root
            )
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded_errors, ())


class NoDriftHistoryBridgeAndLegacyTests(unittest.TestCase):
    def test_newer_member_releases_and_shuffled_inputs_cause_zero_drift(self) -> None:
        accepted_history = make_accepted_juniper_history()
        mods = make_juniper_reviewed_mods()
        mods.append(
            make_reviewed_mod(
                "juniper-shared",
                version="2.0.0",
                name="Juniper Shared",
                commit="1919191919191919191919191919191919191919",
                subdir="mods/juniper-shared",
                sha256="91" * 32,
            )
        )

        bonus_v2 = make_juniper_bonus_pack(
            version="1.1.0",
            commit=BONUS_COMMIT_V2,
            optional_version="1.1.0",
            optional_commit=OPTIONAL_COMMIT_V2,
            optional_sha256=OPTIONAL_SHA_V2,
        )
        juniper_v2 = make_juniper_pack(
            version="1.1.0",
            commit=PACK_COMMIT_V2,
            choices=[
                {
                    "id": "expanded",
                    "label": "Expanded Juniper 1.1",
                    "members": [
                        make_nested_pack_pin(
                            "juniper-bonus",
                            version="1.1.0",
                            commit=BONUS_COMMIT_V2,
                            subdir="packs/juniper-bonus",
                        )
                    ],
                    "settings": {"optional_module": True},
                },
                {
                    "id": "standard",
                    "label": "Standard Juniper 1.1",
                    "members": [],
                    "settings": {},
                },
            ],
        )

        # Notice juniper-core@1.0.0 is resolved directly from external accepted_history when omitted!
        packs_order_a = [
            make_juniper_bonus_pack(),
            make_juniper_pack(),
            bonus_v2,
            juniper_v2,
        ]
        packs_order_b = list(reversed(packs_order_a))
        packs_order_b[0] = copy.deepcopy(packs_order_b[0])
        packs_order_b[0]["presets"] = {
            "optional_module": False,
            "level_cap": 50,
            "difficulty": "standard",
        }

        result_a = check_pack_choices(
            mods,
            packs_order_a,
            accepted_history=accepted_history,
        )
        result_b = check_pack_choices(
            list(reversed(mods)),
            packs_order_b,
            accepted_history=accepted_history,
        )

        self.assertTrue(result_a.is_valid, [error.format_line() for error in result_a.errors])
        self.assertTrue(result_b.is_valid, [error.format_line() for error in result_b.errors])
        assert result_a.advisory_catalog is not None
        assert result_b.advisory_catalog is not None

        bytes_a = result_a.advisory_catalog.render_json().encode("utf-8")
        bytes_b = result_b.advisory_catalog.render_json().encode("utf-8")
        self.assertEqual(bytes_a, bytes_b)

        v1_from_rebuilt = {
            (pack.pack_id, pack.version): pack for pack in result_a.advisory_catalog.packs
        }[("juniper-pack", "1.0.0")]
        v1_from_accepted = {
            (pack.pack_id, pack.version): pack for pack in accepted_history.packs
        }[("juniper-pack", "1.0.0")]
        self.assertEqual(v1_from_rebuilt, v1_from_accepted)
        self.assertEqual(v1_from_rebuilt.default_choice, "standard")

        v2_from_rebuilt = {
            (pack.pack_id, pack.version): pack for pack in result_a.advisory_catalog.packs
        }[("juniper-pack", "1.1.0")]
        self.assertEqual(
            [member.version for member in v2_from_rebuilt.choice_map()["expanded"].members],
            ["1.0.0", "1.0.0", "1.1.0"],
        )

    def test_bridges_v2_normalized_history_and_rejects_withdrawn_or_unapproved_origins(
        self,
    ) -> None:
        v2_catalog = NormalizedCatalog(
            mods=(
                ModHistory(
                    schema_version=2,
                    mod_id="juniper-shared",
                    name="Juniper Shared",
                    description="Shared synthetic Juniper library.",
                    authors=("synthetic",),
                    tags=("library",),
                    releases=(
                        ReleaseRecord(
                            version="0.9.0",
                            status="withdrawn",
                            sha256=SHARED_SHA_V0,
                            withdrawal=WithdrawalInfo(
                                reason="superseded_by_fix",
                                superseded_by="1.0.0",
                            ),
                        ),
                        ReleaseRecord(
                            version="1.0.0",
                            status="active",
                            repository=JUNIPER_MODS_REPO,
                            commit=SHARED_COMMIT_V1,
                            subdir="mods/juniper-shared",
                            requires=(),
                            engine_min="0.1.0",
                            sha256=SHARED_SHA_V1,
                        ),
                    ),
                ),
                ModHistory(
                    schema_version=2,
                    mod_id="juniper-base",
                    name="Juniper Base",
                    description="Base synthetic Juniper mod.",
                    authors=("synthetic",),
                    tags=("gameplay",),
                    releases=(
                        ReleaseRecord(
                            version="1.0.0",
                            status="active",
                            repository=JUNIPER_MODS_REPO,
                            commit=BASE_COMMIT_V1,
                            subdir="mods/juniper-base",
                            requires=("juniper-shared",),
                            engine_min="0.1.0",
                            sha256=BASE_SHA_V1,
                        ),
                    ),
                ),
                ModHistory(
                    schema_version=2,
                    mod_id="juniper-optional",
                    name="Juniper Optional",
                    description="Optional synthetic Juniper mod.",
                    authors=("synthetic",),
                    tags=("gameplay",),
                    releases=(
                        ReleaseRecord(
                            version="1.0.0",
                            status="active",
                            repository=JUNIPER_MODS_REPO,
                            commit=OPTIONAL_COMMIT_V1,
                            subdir="mods/juniper-optional",
                            requires=("juniper-shared",),
                            engine_min="0.1.0",
                            sha256=OPTIONAL_SHA_V1,
                        ),
                    ),
                ),
            )
        )
        approved_mod_origins = {
            "juniper-shared": ApprovedOrigin("git", JUNIPER_MODS_REPO, "mods/juniper-shared"),
            "juniper-base": ApprovedOrigin("git", JUNIPER_MODS_REPO, "mods/juniper-base"),
            "juniper-optional": ApprovedOrigin(
                "git", JUNIPER_MODS_REPO, "mods/juniper-optional"
            ),
        }

        ok_result = check_pack_choices(
            candidate_packs=[
                make_juniper_core_pack(),
                make_juniper_bonus_pack(),
                make_juniper_pack(),
            ],
            v2_history=v2_catalog,
            approved_mod_origins=approved_mod_origins,
        )
        self.assertTrue(ok_result.is_valid, [error.format_line() for error in ok_result.errors])

        # Pinning withdrawn 0.9.0 in a nondefault choice must fail closed
        withdrawn_bonus = make_juniper_bonus_pack(
            shared_version="0.9.0",
            shared_commit=SHARED_COMMIT_V0,
            shared_sha256=SHARED_SHA_V0,
        )
        withdrawn_result = check_pack_choices(
            candidate_packs=[
                make_juniper_core_pack(),
                withdrawn_bonus,
                make_juniper_pack(),
            ],
            v2_history=v2_catalog,
            approved_mod_origins=approved_mod_origins,
        )
        self.assertFalse(withdrawn_result.is_valid)
        self.assertTrue(
            any(
                error.code == "withdrawn_member_release"
                and "mod:juniper-shared@0.9.0" in error.blocking_refs
                for error in withdrawn_result.errors
            )
        )

        # Unapproved origin fails closed via release_origins contract
        unapproved_result = check_pack_choices(
            candidate_packs=[make_juniper_core_pack()],
            v2_history=v2_catalog,
            approved_mod_origins={
                "juniper-shared": ApprovedOrigin("git", UNTRUSTED_REPO, "mods/juniper-shared"),
                "juniper-base": ApprovedOrigin("git", JUNIPER_MODS_REPO, "mods/juniper-base"),
                "juniper-optional": ApprovedOrigin(
                    "git", JUNIPER_MODS_REPO, "mods/juniper-optional"
                ),
            },
        )
        self.assertFalse(unapproved_result.is_valid)
        self.assertIn(
            "origin_validation_failed",
            {error.code for error in unapproved_result.errors},
        )

    def test_repeated_build_index_and_legacy_v1_bytes_remain_unchanged(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        expected_bytes = (repo_root / "dist" / "index.json").read_bytes()

        self.assertEqual(len(expected_bytes), PINNED_LEGACY_INDEX_SIZE)
        self.assertEqual(
            hashlib.sha256(expected_bytes).hexdigest(), PINNED_LEGACY_INDEX_SHA256
        )

        legacy_check = verify_legacy_v1_catalog_unchanged(repo_root, expected_bytes)
        self.assertTrue(
            legacy_check.matches, [error.format_line() for error in legacy_check.errors]
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            out_first = Path(temp_dir) / "index-1.json"
            out_second = Path(temp_dir) / "index-2.json"
            res_first = build_index(repo_root, out_first)
            res_second = build_index(repo_root, out_second)

            self.assertTrue(res_first.is_valid)
            self.assertTrue(res_second.is_valid)
            first_bytes = out_first.read_bytes()
            second_bytes = out_second.read_bytes()
            self.assertEqual(first_bytes, second_bytes)
            self.assertEqual(first_bytes, expected_bytes)
            self.assertEqual(
                render_index_json(res_first.manifests).encode("utf-8"), expected_bytes
            )

        # Existing pinned v1 manifests coexist with synthetic Juniper packs without ID drift
        hub_validation = validate_repository(repo_root)
        self.assertTrue(hub_validation.is_valid)
        combined_mods: list[ReviewedModRelease | dict[str, object]] = [
            ReviewedModRelease.from_hub_manifest(manifest)
            for manifest in hub_validation.manifests
        ]
        combined_mods.extend(make_juniper_reviewed_mods())
        coexist_result = check_pack_choices(
            combined_mods,
            [make_juniper_core_pack(), make_juniper_bonus_pack(), make_juniper_pack()],
        )
        self.assertTrue(
            coexist_result.is_valid,
            [error.format_line() for error in coexist_result.errors],
        )

    def test_cli_checks_advisory_choices_offline_without_writing_files(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        accepted = make_accepted_juniper_history()

        with tempfile.TemporaryDirectory() as temp_dir:
            workspace = Path(temp_dir)
            mods_path = workspace / "reviewed-mods.json"
            packs_path = workspace / "candidate-packs.json"
            history_path = workspace / "external-history.json"
            origins_path = workspace / "pack-origins.json"

            mods_path.write_text(
                json.dumps(make_juniper_reviewed_mods(), indent=2) + "\n",
                encoding="utf-8",
            )
            packs_path.write_text(
                json.dumps(
                    [
                        make_juniper_core_pack(),
                        make_juniper_bonus_pack(),
                        make_juniper_pack(),
                    ],
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            history_path.write_text(
                json.dumps(
                    {
                        "packs": [pack.to_advisory_dict() for pack in accepted.packs],
                        "approved_origins": accepted.origin_map(),
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            origins_path.write_text(
                json.dumps(
                    {
                        "juniper-core": JUNIPER_PACK_REPO,
                        "juniper-bonus": JUNIPER_PACK_REPO,
                        "juniper-pack": JUNIPER_PACK_REPO,
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            before_files = sorted(path.name for path in workspace.iterdir())

            stdout_ok = io.StringIO()
            stderr_ok = io.StringIO()
            with redirect_stdout(stdout_ok), redirect_stderr(stderr_ok):
                exit_ok = check_pack_choices_main(
                    [
                        "--mods",
                        str(mods_path),
                        "--packs",
                        str(packs_path),
                        "--history",
                        str(history_path),
                        "--origins",
                        str(origins_path),
                        "--verify-legacy-repo",
                        str(repo_root),
                    ]
                )

            self.assertEqual(exit_ok, 0, stderr_ok.getvalue())
            self.assertEqual(sorted(path.name for path in workspace.iterdir()), before_files)
            self.assertIn("4 choice(s), 0 errors.", stdout_ok.getvalue())

            bad_pack = make_juniper_pack()
            bad_pack["choices"][1]["settings"] = {  # type: ignore[index]
                "optional_module": True,
                "level_cap": 99,
            }
            bad_packs_path = workspace / "bad-packs.json"
            bad_packs_path.write_text(
                json.dumps(
                    [make_juniper_core_pack(), make_juniper_bonus_pack(), bad_pack],
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )

            stdout_fail = io.StringIO()
            stderr_fail = io.StringIO()
            with redirect_stdout(stdout_fail), redirect_stderr(stderr_fail):
                exit_fail = check_pack_choices_main(
                    [
                        "--mods",
                        str(mods_path),
                        "--packs",
                        str(bad_packs_path),
                        "--history",
                        str(history_path),
                    ]
                )

            self.assertEqual(exit_fail, 1)
            self.assertIn("history_setting_changed", stderr_fail.getvalue())
            self.assertIn("juniper-pack@1.0.0#expanded", stderr_fail.getvalue())


if __name__ == "__main__":
    unittest.main()
