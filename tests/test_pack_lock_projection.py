from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest

from scripts.check_pack_choices import (
    AcceptedPackChoicesHistory,
    ResolvedChoiceSelection,
    ResolvedNestedPin,
    ResolvedPackChoices,
    check_pack_choices,
    main as check_pack_choices_main,
    parse_accepted_choices_history,
    validate_pack_choices_binding,
)
from scripts.check_pack_default import (
    ENTITY_KIND_MOD,
    ENTITY_KIND_PACK,
    MAX_EFFECTIVE_PROFILE_CUSTOM_SETTINGS,
    OFFICIAL_PROFILE_RESERVED_PROVENANCE_SETTINGS,
    PROFILE_LOCK_MAX_CUSTOM_SETTINGS,
    PROFILE_LOCK_MAX_SETTING_KEY_BYTES,
    RESERVED_PROFILE_SETTING_PREFIX,
    AcceptedPackBaseline,
    FlatPackDefault,
    PackMemberPin,
    ReviewedOrigin,
    check_pack_defaults,
    parse_accepted_baseline,
)
from scripts.release_history import (
    ModHistory,
    NormalizedCatalog,
    ReleaseRecord,
)
from scripts.release_origins import ApprovedOrigin

PACK_REPO = "https://github.com/example-org/projection-packs"
MODS_REPO = "https://github.com/example-org/projection-mods"

SHARED_MOD_ID = "projection-shared"
SHARED_MOD_COMMIT = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
SHARED_MOD_SHA256 = "11" * 32
SHARED_MOD_SUBDIR = "mods/projection-shared"

BASE_PACK_COMMIT = "1111111111111111111111111111111111111111"
SUB_PACK_COMMIT = "2222222222222222222222222222222222222222"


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


def make_shared_reviewed_mods() -> list[dict[str, object]]:
    return [
        {
            "kind": ENTITY_KIND_MOD,
            "id": SHARED_MOD_ID,
            "version": "1.0.0",
            "name": "Projection Shared",
            "reviewed_origin": make_origin(MODS_REPO, SHARED_MOD_COMMIT, SHARED_MOD_SUBDIR),
            "sha256": SHARED_MOD_SHA256,
            "requires": [],
        }
    ]


def make_shared_mod_pin() -> dict[str, object]:
    return {
        "kind": ENTITY_KIND_MOD,
        "id": SHARED_MOD_ID,
        "version": "1.0.0",
        "reviewed_origin": make_origin(MODS_REPO, SHARED_MOD_COMMIT, SHARED_MOD_SUBDIR),
        "sha256": SHARED_MOD_SHA256,
    }


def make_nested_pack_pin(
    pack_id: str,
    *,
    version: str = "1.0.0",
    commit: str = SUB_PACK_COMMIT,
    choice: str | None = None,
) -> dict[str, object]:
    pin: dict[str, object] = {
        "kind": ENTITY_KIND_PACK,
        "id": pack_id,
        "version": version,
        "reviewed_origin": make_origin(PACK_REPO, commit, f"packs/{pack_id}"),
    }
    if choice is not None:
        pin["choice"] = choice
    return pin


def make_pack_definition(
    pack_id: str,
    *,
    version: str = "1.0.0",
    commit: str = SUB_PACK_COMMIT,
    members: list[dict[str, object]] | None = None,
    presets: dict[str, object] | None = None,
    default_choice: str | None = None,
    choices: list[dict[str, object]] | None = None,
    allowed_settings: list[str] | None = None,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "kind": ENTITY_KIND_PACK,
        "id": pack_id,
        "version": version,
        "name": f"Pack {pack_id}",
        "reviewed_origin": make_origin(PACK_REPO, commit, f"packs/{pack_id}"),
        "members": [make_shared_mod_pin()] if members is None else members,
        "presets": {} if presets is None else presets,
    }
    if default_choice is not None:
        payload["default_choice"] = default_choice
    if choices is not None:
        payload["choices"] = choices
    if allowed_settings is not None:
        payload["allowed_settings"] = allowed_settings
    return payload


def make_numbered_settings(prefix: str, count: int) -> dict[str, object]:
    return {f"{prefix}_{index:02d}": index for index in range(count)}


def make_shared_v2_catalog() -> tuple[NormalizedCatalog, dict[str, ApprovedOrigin]]:
    catalog = NormalizedCatalog(
        mods=(
            ModHistory(
                schema_version=2,
                mod_id=SHARED_MOD_ID,
                name="Projection Shared",
                description="Shared synthetic library for profile lock projection checks.",
                authors=("synthetic",),
                tags=("library",),
                releases=(
                    ReleaseRecord(
                        version="1.0.0",
                        status="active",
                        repository=MODS_REPO,
                        commit=SHARED_MOD_COMMIT,
                        subdir=SHARED_MOD_SUBDIR,
                        requires=(),
                        engine_min="0.1.0",
                        sha256=SHARED_MOD_SHA256,
                    ),
                ),
            ),
        )
    )
    approved_mod_origins = {
        SHARED_MOD_ID: ApprovedOrigin("git", MODS_REPO, SHARED_MOD_SUBDIR),
    }
    return catalog, approved_mod_origins


class PackLockProjectionTests(unittest.TestCase):
    def test_projection_constants_match_profile_lock_and_launcher_contract(self) -> None:
        self.assertEqual(PROFILE_LOCK_MAX_SETTING_KEY_BYTES, 64)
        self.assertEqual(PROFILE_LOCK_MAX_CUSTOM_SETTINGS, 128)
        self.assertEqual(OFFICIAL_PROFILE_RESERVED_PROVENANCE_SETTINGS, 1)
        self.assertEqual(MAX_EFFECTIVE_PROFILE_CUSTOM_SETTINGS, 127)
        self.assertEqual(RESERVED_PROFILE_SETTING_PREFIX, "profile.")

    def test_nested_qualified_key_accepts_64_bytes_and_rejects_65_bytes(self) -> None:
        mods = make_shared_reviewed_mods()
        sub_pack_id = "sub-pack-len-twenty0"
        self.assertEqual(len(sub_pack_id), 20)

        key_43_bytes = "k" + ("a" * 42)
        key_44_bytes = "k" + ("a" * 43)
        self.assertEqual(len(f"{sub_pack_id}:{key_43_bytes}".encode("utf-8")), 64)
        self.assertEqual(len(f"{sub_pack_id}:{key_44_bytes}".encode("utf-8")), 65)

        sub_pack_exact = make_pack_definition(
            sub_pack_id,
            presets={key_43_bytes: True},
        )
        parent_exact = make_pack_definition(
            "parent-exact",
            commit=BASE_PACK_COMMIT,
            members=[make_nested_pack_pin(sub_pack_id)],
            presets={"parent_flag": True},
        )
        exact_result = check_pack_choices(mods, [sub_pack_exact, parent_exact])
        self.assertTrue(
            exact_result.is_valid,
            [error.format_line() for error in exact_result.errors],
        )
        self.assertIsNotNone(exact_result.advisory_catalog)
        assert exact_result.advisory_catalog is not None

        parent_resolved = next(
            pack
            for pack in exact_result.advisory_catalog.packs
            if pack.pack_id == "parent-exact"
        )
        self.assertEqual(
            parent_resolved.default_selection().nested_settings_dict()[sub_pack_id],
            {key_43_bytes: True},
        )
        history_roundtrip, history_errors = parse_accepted_choices_history(
            exact_result.advisory_catalog.to_accepted_history_dict()
        )
        self.assertIsNotNone(history_roundtrip)
        self.assertEqual(history_errors, ())

        # A 44-byte key is valid for the sub-pack when selected directly (44 <= 64),
        # but overflows to 65 bytes once qualified as "<sub_pack_id>:<key>" in a parent choice.
        sub_pack_overflow = make_pack_definition(
            sub_pack_id,
            presets={key_44_bytes: True},
        )
        standalone_result = check_pack_choices(mods, [sub_pack_overflow])
        self.assertTrue(
            standalone_result.is_valid,
            [error.format_line() for error in standalone_result.errors],
        )

        parent_overflow = make_pack_definition(
            "parent-overflow",
            commit=BASE_PACK_COMMIT,
            members=[make_nested_pack_pin(sub_pack_id)],
            presets={"parent_flag": True},
        )
        overflow_result = check_pack_choices(mods, [sub_pack_overflow, parent_overflow])
        self.assertFalse(overflow_result.is_valid)
        self.assertIsNone(overflow_result.advisory_catalog)
        self.assertTrue(
            any(
                error.code == "projected_setting_key_too_long"
                and error.combination == "parent-overflow@1.0.0#default"
                and f"{sub_pack_id}:{key_44_bytes}" in error.message
                for error in overflow_result.errors
            ),
            [error.format_line() for error in overflow_result.errors],
        )

        # Accepted history parser also rejects a 65-byte qualified nested setting key.
        tampered_history = exact_result.advisory_catalog.to_accepted_history_dict()
        tampered_packs = tampered_history["packs"]
        assert isinstance(tampered_packs, list)
        for raw_pack in tampered_packs:
            assert isinstance(raw_pack, dict)
            if raw_pack["id"] == "parent-exact":
                raw_choices = raw_pack["choices"]
                assert isinstance(raw_choices, list)
                raw_nested_settings = raw_choices[0]["nested_settings"]
                assert isinstance(raw_nested_settings, dict)
                raw_nested_settings[sub_pack_id] = {key_44_bytes: True}
        rejected_history, rejected_errors = parse_accepted_choices_history(tampered_history)
        self.assertIsNone(rejected_history)
        self.assertTrue(
            any(error.code == "projected_setting_key_too_long" for error in rejected_errors),
            [error.format_line() for error in rejected_errors],
        )

    def test_top_level_key_accepts_64_bytes_and_rejects_65_bytes_in_flat_and_choices(
        self,
    ) -> None:
        mods = make_shared_reviewed_mods()
        key_64_bytes = "k" + ("b" * 63)
        key_65_bytes = "k" + ("b" * 64)
        self.assertEqual(len(key_64_bytes.encode("utf-8")), 64)
        self.assertEqual(len(key_65_bytes.encode("utf-8")), 65)

        flat_ok = make_pack_definition("flat-key-64", presets={key_64_bytes: "ok"})
        flat_bad = make_pack_definition("flat-key-65", presets={key_65_bytes: "bad"})

        flat_ok_result = check_pack_defaults(mods, [flat_ok])
        self.assertTrue(
            flat_ok_result.is_valid,
            [error.format_line() for error in flat_ok_result.errors],
        )
        flat_bad_result = check_pack_defaults(mods, [flat_bad])
        self.assertFalse(flat_bad_result.is_valid)
        self.assertIsNone(flat_bad_result.advisory_catalog)
        self.assertIn("invalid_preset_key", {error.code for error in flat_bad_result.errors})

        choices_ok_result = check_pack_choices(mods, [flat_ok])
        self.assertTrue(
            choices_ok_result.is_valid,
            [error.format_line() for error in choices_ok_result.errors],
        )
        choices_bad_result = check_pack_choices(mods, [flat_bad])
        self.assertFalse(choices_bad_result.is_valid)
        self.assertIsNone(choices_bad_result.advisory_catalog)
        self.assertIn("invalid_setting_key", {error.code for error in choices_bad_result.errors})

    def test_aggregate_custom_settings_accepts_127_with_empty_groups_and_rejects_128(
        self,
    ) -> None:
        mods = make_shared_reviewed_mods()
        sub_alpha = make_pack_definition("sub-alpha", presets=make_numbered_settings("alpha", 32))
        sub_beta = make_pack_definition("sub-beta", presets=make_numbered_settings("beta", 32))
        sub_gamma = make_pack_definition("sub-gamma", presets=make_numbered_settings("gamma", 32))
        sub_empty = make_pack_definition("sub-empty", presets={})

        # 31 top-level + (32 * 3) nested + 0 from empty group = 127 (+1 profile.kind = 128).
        parent_127 = make_pack_definition(
            "parent-budget",
            commit=BASE_PACK_COMMIT,
            members=[
                make_nested_pack_pin("sub-alpha"),
                make_nested_pack_pin("sub-beta"),
                make_nested_pack_pin("sub-gamma"),
                make_nested_pack_pin("sub-empty"),
            ],
            presets=make_numbered_settings("root", 31),
        )
        accepted_result = check_pack_choices(
            mods,
            [sub_alpha, sub_beta, sub_gamma, sub_empty, parent_127],
        )
        self.assertTrue(
            accepted_result.is_valid,
            [error.format_line() for error in accepted_result.errors],
        )
        self.assertIsNotNone(accepted_result.advisory_catalog)
        assert accepted_result.advisory_catalog is not None

        parent_resolved = next(
            pack
            for pack in accepted_result.advisory_catalog.packs
            if pack.pack_id == "parent-budget"
        )
        default_selection = parent_resolved.default_selection()
        self.assertEqual(len(default_selection.settings), 31)
        nested_dict = default_selection.nested_settings_dict()
        self.assertEqual(nested_dict["sub-empty"], {})
        total_projected = len(default_selection.settings) + sum(
            len(group_settings) for group_settings in nested_dict.values()
        )
        self.assertEqual(total_projected, MAX_EFFECTIVE_PROFILE_CUSTOM_SETTINGS)

        parsed_history, history_errors = parse_accepted_choices_history(
            accepted_result.advisory_catalog.to_accepted_history_dict()
        )
        self.assertIsNotNone(parsed_history)
        self.assertEqual(history_errors, ())

        # 32 top-level + (32 * 3) nested = 128 (+1 profile.kind = 129 > 128) must fail closed.
        parent_128 = make_pack_definition(
            "parent-budget",
            commit=BASE_PACK_COMMIT,
            members=[
                make_nested_pack_pin("sub-alpha"),
                make_nested_pack_pin("sub-beta"),
                make_nested_pack_pin("sub-gamma"),
                make_nested_pack_pin("sub-empty"),
            ],
            presets=make_numbered_settings("root", 32),
        )
        rejected_result = check_pack_choices(
            mods,
            [sub_alpha, sub_beta, sub_gamma, sub_empty, parent_128],
        )
        self.assertFalse(rejected_result.is_valid)
        self.assertIsNone(rejected_result.advisory_catalog)
        self.assertTrue(
            any(
                error.code == "too_many_projected_settings"
                and error.combination == "parent-budget@1.0.0#default"
                for error in rejected_result.errors
            ),
            [error.format_line() for error in rejected_result.errors],
        )

        # Accepted history parser must also reject 128 projected entries.
        overflow_history = accepted_result.advisory_catalog.to_accepted_history_dict()
        overflow_packs = overflow_history["packs"]
        assert isinstance(overflow_packs, list)
        for raw_pack in overflow_packs:
            assert isinstance(raw_pack, dict)
            if raw_pack["id"] == "parent-budget":
                raw_choices = raw_pack["choices"]
                assert isinstance(raw_choices, list)
                raw_choices[0]["settings"] = make_numbered_settings("root", 32)
        rejected_history, rejected_history_errors = parse_accepted_choices_history(
            overflow_history
        )
        self.assertIsNone(rejected_history)
        self.assertTrue(
            any(
                error.code == "too_many_projected_settings"
                for error in rejected_history_errors
            ),
            [error.format_line() for error in rejected_history_errors],
        )

    def test_sibling_alternatives_have_independent_127_budgets(self) -> None:
        mods = make_shared_reviewed_mods()
        sub_a1 = make_pack_definition("sub-a1", presets=make_numbered_settings("a1", 32))
        sub_a2 = make_pack_definition("sub-a2", presets=make_numbered_settings("a2", 32))
        sub_a3 = make_pack_definition("sub-a3", presets=make_numbered_settings("a3", 32))
        sub_b1 = make_pack_definition("sub-b1", presets=make_numbered_settings("b1", 32))
        sub_b2 = make_pack_definition("sub-b2", presets=make_numbered_settings("b2", 32))
        sub_b3 = make_pack_definition("sub-b3", presets=make_numbered_settings("b3", 32))
        sub_b4 = make_pack_definition("sub-b4", presets={"b4_extra": True})

        # Each sibling branch has 31 top-level + 96 nested = 127 settings.
        # Combined distinct settings across branches exceed 220, which must NOT be summed.
        parent_ok = make_pack_definition(
            "parent-siblings",
            commit=BASE_PACK_COMMIT,
            members=[],
            presets=make_numbered_settings("shared_root", 31),
            default_choice="branch-alpha",
            choices=[
                {
                    "id": "branch-alpha",
                    "members": [
                        make_nested_pack_pin("sub-a1"),
                        make_nested_pack_pin("sub-a2"),
                        make_nested_pack_pin("sub-a3"),
                    ],
                },
                {
                    "id": "branch-beta",
                    "members": [
                        make_nested_pack_pin("sub-b1"),
                        make_nested_pack_pin("sub-b2"),
                        make_nested_pack_pin("sub-b3"),
                    ],
                },
            ],
        )
        candidate_packs = [sub_a1, sub_a2, sub_a3, sub_b1, sub_b2, sub_b3, parent_ok]
        ok_result = check_pack_choices(mods, candidate_packs)
        self.assertTrue(
            ok_result.is_valid,
            [error.format_line() for error in ok_result.errors],
        )
        self.assertIsNotNone(ok_result.advisory_catalog)
        assert ok_result.advisory_catalog is not None

        # Shuffled pack order yields byte-identical advisory output.
        shuffled_result = check_pack_choices(mods, list(reversed(candidate_packs)))
        self.assertTrue(shuffled_result.is_valid)
        assert shuffled_result.advisory_catalog is not None
        self.assertEqual(
            ok_result.advisory_catalog.render_json(),
            shuffled_result.advisory_catalog.render_json(),
        )

        # Adding one extra setting to branch-beta overflows only branch-beta (128 > 127).
        parent_overflow_beta = make_pack_definition(
            "parent-siblings",
            commit=BASE_PACK_COMMIT,
            members=[],
            presets=make_numbered_settings("shared_root", 31),
            default_choice="branch-alpha",
            choices=[
                {
                    "id": "branch-alpha",
                    "members": [
                        make_nested_pack_pin("sub-a1"),
                        make_nested_pack_pin("sub-a2"),
                        make_nested_pack_pin("sub-a3"),
                    ],
                },
                {
                    "id": "branch-beta",
                    "members": [
                        make_nested_pack_pin("sub-b1"),
                        make_nested_pack_pin("sub-b2"),
                        make_nested_pack_pin("sub-b3"),
                        make_nested_pack_pin("sub-b4"),
                    ],
                },
            ],
        )
        overflow_result = check_pack_choices(
            mods,
            [sub_a1, sub_a2, sub_a3, sub_b1, sub_b2, sub_b3, sub_b4, parent_overflow_beta],
        )
        self.assertFalse(overflow_result.is_valid)
        self.assertIsNone(overflow_result.advisory_catalog)
        overflow_combinations = {
            error.combination
            for error in overflow_result.errors
            if error.code == "too_many_projected_settings"
        }
        self.assertEqual(overflow_combinations, {"parent-siblings@1.0.0#branch-beta"})

    def test_reserved_profile_namespace_rejected_across_flat_choices_and_history(self) -> None:
        mods = make_shared_reviewed_mods()
        for reserved_key in ("profile.kind", "profile.parent_id", "profile.custom", "profile."):
            reserved_pack = make_pack_definition(
                "reserved-pack",
                presets={reserved_key: "official"},
            )

            flat_result = check_pack_defaults(mods, [reserved_pack])
            self.assertFalse(flat_result.is_valid, reserved_key)
            self.assertIsNone(flat_result.advisory_catalog)
            self.assertIn(
                "reserved_preset_key",
                {error.code for error in flat_result.errors},
            )

            baseline_parsed, baseline_errors = parse_accepted_baseline(
                {"packs": [reserved_pack]}
            )
            self.assertIsNone(baseline_parsed)
            self.assertIn(
                "reserved_preset_key",
                {error.code for error in baseline_errors},
            )

            choices_result = check_pack_choices(mods, [reserved_pack])
            self.assertFalse(choices_result.is_valid, reserved_key)
            self.assertIsNone(choices_result.advisory_catalog)
            self.assertIn(
                "reserved_setting_key",
                {error.code for error in choices_result.errors},
            )

        # In-memory AcceptedPackBaseline with reserved profile.* key must also fail closed.
        invalid_in_memory_baseline = AcceptedPackBaseline(
            packs=(
                FlatPackDefault(
                    pack_id="reserved-baseline",
                    version="1.0.0",
                    name="Reserved Baseline",
                    reviewed_origin=ReviewedOrigin(
                        PACK_REPO, BASE_PACK_COMMIT, "packs/reserved-baseline"
                    ),
                    members=(
                        PackMemberPin(
                            member_id=SHARED_MOD_ID,
                            version="1.0.0",
                            reviewed_origin=ReviewedOrigin(
                                MODS_REPO, SHARED_MOD_COMMIT, SHARED_MOD_SUBDIR
                            ),
                            sha256=SHARED_MOD_SHA256,
                        ),
                    ),
                    presets=(("profile.kind", "official"),),
                ),
            )
        )
        in_memory_flat_result = check_pack_defaults(
            mods, [], accepted_baseline=invalid_in_memory_baseline
        )
        self.assertFalse(in_memory_flat_result.is_valid)
        self.assertIn(
            "reserved_preset_key",
            {error.code for error in in_memory_flat_result.errors},
        )

        # allowed_settings declaring profile.* must also be rejected.
        allowed_reserved_pack = make_pack_definition(
            "allowed-reserved-pack",
            presets={},
            allowed_settings=["profile.kind"],
        )
        allowed_result = check_pack_choices(mods, [allowed_reserved_pack])
        self.assertFalse(allowed_result.is_valid)
        self.assertIn(
            "reserved_setting_key",
            {error.code for error in allowed_result.errors},
        )

        # Non-reserved lookalikes that do NOT start with "profile." remain accepted.
        safe_pack = make_pack_definition(
            "safe-lookalike-pack",
            presets={
                "profile": "standard",
                "profile_mode": True,
                "custom.profile.kind": "story",
            },
        )
        safe_flat_result = check_pack_defaults(mods, [safe_pack])
        self.assertTrue(
            safe_flat_result.is_valid,
            [error.format_line() for error in safe_flat_result.errors],
        )
        safe_choices_result = check_pack_choices(mods, [safe_pack])
        self.assertTrue(
            safe_choices_result.is_valid,
            [error.format_line() for error in safe_choices_result.errors],
        )
        assert safe_choices_result.advisory_catalog is not None

        # Accepted choices history with top-level profile.* must be rejected.
        bad_history = safe_choices_result.advisory_catalog.to_accepted_history_dict()
        bad_packs = bad_history["packs"]
        assert isinstance(bad_packs, list)
        bad_packs[0]["choices"][0]["settings"] = {"profile.kind": "official"}
        parsed_bad_history, bad_history_errors = parse_accepted_choices_history(bad_history)
        self.assertIsNone(parsed_bad_history)
        self.assertIn(
            "reserved_setting_key",
            {error.code for error in bad_history_errors},
        )

    def test_projected_key_collision_rejected_on_in_memory_history_selection(self) -> None:
        mods = make_shared_reviewed_mods()
        member_pin = PackMemberPin(
            member_id=SHARED_MOD_ID,
            version="1.0.0",
            reviewed_origin=ReviewedOrigin(MODS_REPO, SHARED_MOD_COMMIT, SHARED_MOD_SUBDIR),
            sha256=SHARED_MOD_SHA256,
        )
        sub_origin = ReviewedOrigin(PACK_REPO, SUB_PACK_COMMIT, "packs/sub-collide")
        parent_origin = ReviewedOrigin(PACK_REPO, BASE_PACK_COMMIT, "packs/parent-collide")

        colliding_history = AcceptedPackChoicesHistory(
            packs=(
                ResolvedPackChoices(
                    pack_id="parent-collide",
                    version="1.0.0",
                    name="Parent Collide",
                    reviewed_origin=parent_origin,
                    default_choice="default",
                    choices=(
                        ResolvedChoiceSelection(
                            choice_id="default",
                            members=(member_pin,),
                            settings=(("sub-collide:mode", "top"),),
                            nested_pins=(
                                ResolvedNestedPin(
                                    pack_id="sub-collide",
                                    version="1.0.0",
                                    reviewed_origin=sub_origin,
                                    choice_id="default",
                                ),
                            ),
                            nested_settings=(("sub-collide", (("mode", "nested"),)),),
                        ),
                    ),
                ),
            ),
            approved_origins=(("parent-collide", PACK_REPO),),
        )

        result = check_pack_choices(mods, [], accepted_history=colliding_history)
        self.assertFalse(result.is_valid)
        self.assertIsNone(result.advisory_catalog)
        self.assertTrue(
            any(
                error.code == "conflicting_projected_setting"
                and error.combination == "parent-collide@1.0.0#default"
                and "sub-collide:mode" in error.message
                for error in result.errors
            ),
            [error.format_line() for error in result.errors],
        )

    def test_v2_binding_and_cli_fail_before_writing_invalid_projection_outputs(self) -> None:
        v2_catalog, approved_mod_origins = make_shared_v2_catalog()
        sub_pack_id = "sub-pack-len-twenty0"
        key_43_bytes = "k" + ("c" * 42)
        key_44_bytes = "k" + ("c" * 43)

        sub_valid = make_pack_definition(sub_pack_id, presets={key_43_bytes: True})
        parent_valid = make_pack_definition(
            "parent-cli",
            commit=BASE_PACK_COMMIT,
            members=[make_nested_pack_pin(sub_pack_id)],
            presets={"root_toggle": True},
        )
        origins = {sub_pack_id: PACK_REPO, "parent-cli": PACK_REPO}

        advisory, binding_errors = validate_pack_choices_binding(
            v2_catalog,
            [sub_valid, parent_valid],
            accepted_choices_history=None,
            resolved_pack_origins=origins,
            approved_mod_origins=approved_mod_origins,
            packs_label="pack_choices.json",
        )
        self.assertIsNotNone(advisory)
        self.assertEqual(binding_errors, [])

        sub_invalid = make_pack_definition(sub_pack_id, presets={key_44_bytes: True})
        rejected_advisory, rejected_binding_errors = validate_pack_choices_binding(
            v2_catalog,
            [sub_invalid, parent_valid],
            accepted_choices_history=None,
            resolved_pack_origins=origins,
            approved_mod_origins=approved_mod_origins,
            packs_label="pack_choices.json",
        )
        self.assertIsNone(rejected_advisory)
        self.assertTrue(
            any(
                error.code == "projected_setting_key_too_long"
                for error in rejected_binding_errors
            ),
            [error.format_line() for error in rejected_binding_errors],
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            temp_root = Path(temp_dir)
            mods_path = temp_root / "mods.json"
            origins_path = temp_root / "origins.json"
            valid_packs_path = temp_root / "valid_packs.json"
            invalid_packs_path = temp_root / "invalid_packs.json"
            output_path = temp_root / "advisory.json"
            history_output_path = temp_root / "history.json"
            missing_output_path = temp_root / "never_created.json"

            mods_path.write_text(
                json.dumps(make_shared_reviewed_mods(), indent=2) + "\n",
                encoding="utf-8",
            )
            origins_path.write_text(
                json.dumps(origins, indent=2) + "\n",
                encoding="utf-8",
            )
            valid_packs_path.write_text(
                json.dumps([sub_valid, parent_valid], indent=2) + "\n",
                encoding="utf-8",
            )
            invalid_packs_path.write_text(
                json.dumps([sub_invalid, parent_valid], indent=2) + "\n",
                encoding="utf-8",
            )

            stdout_ok = io.StringIO()
            stderr_ok = io.StringIO()
            with redirect_stdout(stdout_ok), redirect_stderr(stderr_ok):
                ok_exit = check_pack_choices_main(
                    [
                        "--mods",
                        str(mods_path),
                        "--packs",
                        str(valid_packs_path),
                        "--origins",
                        str(origins_path),
                        "--output",
                        str(output_path),
                        "--history-output",
                        str(history_output_path),
                    ]
                )
            self.assertEqual(ok_exit, 0, stderr_ok.getvalue())
            prior_output_bytes = output_path.read_bytes()
            prior_history_bytes = history_output_path.read_bytes()

            stdout_bad = io.StringIO()
            stderr_bad = io.StringIO()
            with redirect_stdout(stdout_bad), redirect_stderr(stderr_bad):
                bad_exit = check_pack_choices_main(
                    [
                        "--mods",
                        str(mods_path),
                        "--packs",
                        str(invalid_packs_path),
                        "--origins",
                        str(origins_path),
                        "--output",
                        str(output_path),
                        "--history-output",
                        str(history_output_path),
                    ]
                )
            self.assertEqual(bad_exit, 1)
            self.assertIn("projected_setting_key_too_long", stderr_bad.getvalue())
            self.assertEqual(output_path.read_bytes(), prior_output_bytes)
            self.assertEqual(history_output_path.read_bytes(), prior_history_bytes)

            stdout_fresh = io.StringIO()
            stderr_fresh = io.StringIO()
            with redirect_stdout(stdout_fresh), redirect_stderr(stderr_fresh):
                fresh_exit = check_pack_choices_main(
                    [
                        "--mods",
                        str(mods_path),
                        "--packs",
                        str(invalid_packs_path),
                        "--origins",
                        str(origins_path),
                        "--output",
                        str(missing_output_path),
                    ]
                )
            self.assertEqual(fresh_exit, 1)
            self.assertFalse(missing_output_path.exists())


if __name__ == "__main__":
    unittest.main()
