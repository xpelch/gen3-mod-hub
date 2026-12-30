from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from scripts.check_pack_default import (
    ADVISORY_FORMAT,
    ADVISORY_FORMAT_VERSION,
    ENTITY_KIND_MOD,
    ENTITY_KIND_PACK,
    AcceptedPackBaseline,
    FlatPackDefault,
    PackMemberPin,
    ReviewedModRelease,
    ReviewedOrigin,
    check_pack_defaults,
    main as check_pack_main,
    parse_accepted_baseline,
    parse_strict_stable_version,
    verify_legacy_v1_catalog_unchanged,
)
from scripts.validate_hub import validate_repository


OFFICIAL_PACK_REPO = "https://github.com/example-org/tideglass-packs"
OFFICIAL_MODS_REPO = "https://github.com/example-org/tideglass-mods"
COMPETING_REPO = "https://github.com/untrusted-fork/tideglass-unofficial"

PACK_COMMIT_V1 = "1111111111111111111111111111111111111111"
PACK_COMMIT_V2 = "2222222222222222222222222222222222222222"
PACK_COMMIT_ALT = "3333333333333333333333333333333333333333"

SUPPORT_COMMIT_V1 = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
SUPPORT_COMMIT_V2 = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
CAMPAIGN_COMMIT_V1 = "cccccccccccccccccccccccccccccccccccccccc"
CAMPAIGN_COMMIT_V2 = "dddddddddddddddddddddddddddddddddddddddd"
EXTRA_COMMIT_V1 = "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"

SUPPORT_SHA_V1 = "10" * 32
SUPPORT_SHA_V2 = "20" * 32
CAMPAIGN_SHA_V1 = "30" * 32
CAMPAIGN_SHA_V2 = "40" * 32
EXTRA_SHA_V1 = "50" * 32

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
    repository: str = OFFICIAL_MODS_REPO,
    commit: str = SUPPORT_COMMIT_V1,
    subdir: str | None = None,
    sha256: str = SUPPORT_SHA_V1,
    requires: list[str] | None = None,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "kind": ENTITY_KIND_MOD,
        "id": mod_id,
        "version": version,
        "name": name if name is not None else f"Mod {mod_id}",
        "reviewed_origin": make_origin(repository, commit, subdir),
        "sha256": sha256,
        "requires": [] if requires is None else list(requires),
    }
    return payload


def make_member_pin(
    member_id: str,
    *,
    version: str = "1.0.0",
    repository: str = OFFICIAL_MODS_REPO,
    commit: str = SUPPORT_COMMIT_V1,
    subdir: str | None = None,
    sha256: str = SUPPORT_SHA_V1,
    extra_fields: dict[str, object] | None = None,
) -> dict[str, object]:
    pin: dict[str, object] = {
        "id": member_id,
        "version": version,
        "reviewed_origin": make_origin(repository, commit, subdir),
        "sha256": sha256,
    }
    if extra_fields is not None:
        pin.update(extra_fields)
    return pin


def make_tideglass_reviewed_mods() -> list[dict[str, object]]:
    return [
        make_reviewed_mod(
            "tideglass-support",
            version="1.0.0",
            name="Tideglass Support",
            commit=SUPPORT_COMMIT_V1,
            subdir="mods/tideglass-support",
            sha256=SUPPORT_SHA_V1,
        ),
        make_reviewed_mod(
            "tideglass-support",
            version="1.1.0",
            name="Tideglass Support",
            commit=SUPPORT_COMMIT_V2,
            subdir="mods/tideglass-support",
            sha256=SUPPORT_SHA_V2,
        ),
        make_reviewed_mod(
            "tideglass-campaign",
            version="1.0.0",
            name="Tideglass",
            commit=CAMPAIGN_COMMIT_V1,
            subdir="mods/tideglass-campaign",
            sha256=CAMPAIGN_SHA_V1,
            requires=["tideglass-support"],
        ),
        make_reviewed_mod(
            "tideglass-campaign",
            version="1.1.0",
            name="Tideglass",
            commit=CAMPAIGN_COMMIT_V2,
            subdir="mods/tideglass-campaign",
            sha256=CAMPAIGN_SHA_V2,
            requires=["tideglass-support"],
        ),
        make_reviewed_mod(
            "tideglass-extra",
            version="1.0.0",
            name="Tideglass Extra",
            commit=EXTRA_COMMIT_V1,
            subdir="mods/tideglass-extra",
            sha256=EXTRA_SHA_V1,
        ),
    ]


def make_tideglass_pack(
    *,
    pack_id: str = "tideglass-pack",
    version: str = "1.0.0",
    name: str = "Tideglass",
    repository: str = OFFICIAL_PACK_REPO,
    commit: str = PACK_COMMIT_V1,
    subdir: str | None = "packs/tideglass",
    members: list[dict[str, object]] | None = None,
    presets: dict[str, object] | None = None,
    extra_fields: dict[str, object] | None = None,
) -> dict[str, object]:
    default_members = [
        make_member_pin(
            "tideglass-support",
            version="1.0.0",
            commit=SUPPORT_COMMIT_V1,
            subdir="mods/tideglass-support",
            sha256=SUPPORT_SHA_V1,
        ),
        make_member_pin(
            "tideglass-campaign",
            version="1.0.0",
            commit=CAMPAIGN_COMMIT_V1,
            subdir="mods/tideglass-campaign",
            sha256=CAMPAIGN_SHA_V1,
        ),
    ]
    default_presets: dict[str, object] = {
        "difficulty": "standard",
        "level_cap": 50,
        "modern_split": True,
    }
    payload: dict[str, object] = {
        "kind": ENTITY_KIND_PACK,
        "id": pack_id,
        "version": version,
        "name": name,
        "reviewed_origin": make_origin(repository, commit, subdir),
        "members": default_members if members is None else members,
        "presets": default_presets if presets is None else presets,
    }
    if extra_fields is not None:
        payload.update(extra_fields)
    return payload


def make_accepted_baseline(
    packs: list[dict[str, object]] | None = None,
    approved_origins: dict[str, str] | None = None,
):
    raw_baseline: dict[str, object] = {
        "packs": [make_tideglass_pack()] if packs is None else packs,
    }
    if approved_origins is not None:
        raw_baseline["approved_origins"] = approved_origins
    baseline, errors = parse_accepted_baseline(raw_baseline)
    assert baseline is not None, [error.format_line() for error in errors]
    assert errors == ()
    return baseline


class StrictStableVersionTests(unittest.TestCase):
    def test_valid_canonical_stable_versions_are_accepted(self) -> None:
        valid_versions = [
            ("0.0.0", (0, 0, 0)),
            ("0.1.0", (0, 1, 0)),
            ("1.0.0", (1, 0, 0)),
            ("18446744073709551615.0.0", (18446744073709551615, 0, 0)),
            ("9999999999.9999999999.9999999999", (9999999999, 9999999999, 9999999999)),
        ]
        for raw_version, expected_tuple in valid_versions:
            with self.subTest(version=raw_version):
                parsed = parse_strict_stable_version(raw_version)

                self.assertIsNotNone(parsed)
                assert parsed is not None
                self.assertEqual(parsed.raw, raw_version)
                self.assertEqual(parsed.as_tuple, expected_tuple)

    def test_prerelease_build_leading_zeros_and_overflow_are_rejected(self) -> None:
        invalid_versions: list[object] = [
            "1.0.0-alpha.1",
            "1.0.0-rc.1",
            "1.0.0+build.1",
            "1.0.0-rc.1+build.1",
            "01.0.0",
            "1.02.0",
            "1.0.00",
            "1.0",
            "1.0.0.0",
            "v1.0.0",
            " 1.0.0",
            "1.0.0 ",
            "18446744073709551616.0.0",
            "99999999999.9999999999.9999999999",
            "\u0661.0.0",
            100,
            None,
            True,
        ]
        for raw_version in invalid_versions:
            with self.subTest(version=raw_version):
                self.assertIsNone(parse_strict_stable_version(raw_version))


class SharedDisplayNameAndIdentityTests(unittest.TestCase):
    def test_tideglass_pack_and_tideglass_campaign_coexist_with_distinct_identities(self) -> None:
        reviewed_mods = make_tideglass_reviewed_mods()
        candidate_pack = make_tideglass_pack(
            pack_id="tideglass-pack",
            name="Tideglass",
            members=[
                make_member_pin(
                    "tideglass-campaign",
                    version="1.0.0",
                    commit=CAMPAIGN_COMMIT_V1,
                    subdir="mods/tideglass-campaign",
                    sha256=CAMPAIGN_SHA_V1,
                ),
                make_member_pin(
                    "tideglass-support",
                    version="1.0.0",
                    commit=SUPPORT_COMMIT_V1,
                    subdir="mods/tideglass-support",
                    sha256=SUPPORT_SHA_V1,
                ),
            ],
        )

        result = check_pack_defaults(reviewed_mods, [candidate_pack])

        self.assertTrue(result.is_valid, [error.format_line() for error in result.errors])
        self.assertIsNotNone(result.advisory_catalog)
        assert result.advisory_catalog is not None

        payload = result.advisory_catalog.to_dict()
        self.assertEqual(payload["format"], ADVISORY_FORMAT)
        self.assertEqual(payload["format_version"], ADVISORY_FORMAT_VERSION)
        self.assertIs(payload["provisional"], True)

        mods_by_id = {entry["id"]: entry for entry in payload["mods"]}
        packs_by_id = {entry["id"]: entry for entry in payload["packs"]}

        self.assertEqual(mods_by_id["tideglass-campaign"]["kind"], ENTITY_KIND_MOD)
        self.assertEqual(mods_by_id["tideglass-campaign"]["name"], "Tideglass")
        self.assertEqual(packs_by_id["tideglass-pack"]["kind"], ENTITY_KIND_PACK)
        self.assertEqual(packs_by_id["tideglass-pack"]["name"], "Tideglass")
        self.assertEqual(
            packs_by_id["tideglass-pack"]["reviewed_origin"]["repository"],
            OFFICIAL_PACK_REPO,
        )
        self.assertEqual(
            [member["id"] for member in packs_by_id["tideglass-pack"]["members"]],
            ["tideglass-campaign", "tideglass-support"],
        )

    def test_pack_reusing_campaign_mod_identity_is_rejected(self) -> None:
        reviewed_mods = make_tideglass_reviewed_mods()
        colliding_pack = make_tideglass_pack(pack_id="tideglass-campaign", name="Tideglass")

        result = check_pack_defaults(reviewed_mods, [colliding_pack])

        self.assertFalse(result.is_valid)
        self.assertIsNone(result.advisory_catalog)
        self.assertIn("identity_collision", {error.code for error in result.errors})

    def test_pack_rejects_duplicate_or_unknown_members_and_digest_mismatch(self) -> None:
        reviewed_mods = make_tideglass_reviewed_mods()
        bad_pack = make_tideglass_pack(
            members=[
                make_member_pin(
                    "tideglass-support",
                    version="1.0.0",
                    commit=SUPPORT_COMMIT_V1,
                    subdir="mods/tideglass-support",
                    sha256="99" * 32,
                ),
                make_member_pin(
                    "tideglass-support",
                    version="1.0.0",
                    commit=SUPPORT_COMMIT_V1,
                    subdir="mods/tideglass-support",
                    sha256=SUPPORT_SHA_V1,
                ),
                make_member_pin(
                    "missing-module",
                    version="1.0.0",
                    commit=EXTRA_COMMIT_V1,
                    subdir="mods/missing-module",
                    sha256=EXTRA_SHA_V1,
                ),
            ]
        )

        result = check_pack_defaults(reviewed_mods, [bad_pack])

        self.assertFalse(result.is_valid)
        codes = {error.code for error in result.errors}
        self.assertIn("member_digest_mismatch", codes)
        self.assertIn("duplicate_member", codes)
        self.assertIn("unknown_member", codes)

    def test_prerelease_or_build_versions_in_pack_or_member_are_rejected(self) -> None:
        reviewed_mods = make_tideglass_reviewed_mods()
        prerelease_pack = make_tideglass_pack(version="1.0.0-rc.1")
        build_meta_pack = make_tideglass_pack(version="1.0.0+b1")

        result_pre = check_pack_defaults(reviewed_mods, [prerelease_pack])
        result_build = check_pack_defaults(reviewed_mods, [build_meta_pack])

        self.assertFalse(result_pre.is_valid)
        self.assertIn("invalid_version", {error.code for error in result_pre.errors})
        self.assertFalse(result_build.is_valid)
        self.assertIn("invalid_version", {error.code for error in result_build.errors})


class ImmutableBaselineTests(unittest.TestCase):
    def test_unchanged_accepted_pack_version_passes_idempotently(self) -> None:
        reviewed_mods = make_tideglass_reviewed_mods()
        baseline = make_accepted_baseline()

        result = check_pack_defaults(
            reviewed_mods,
            [make_tideglass_pack()],
            accepted_baseline=baseline,
        )

        self.assertTrue(result.is_valid, [error.format_line() for error in result.errors])

    def test_new_pack_version_from_same_origin_keeps_accepted_version_intact(self) -> None:
        reviewed_mods = make_tideglass_reviewed_mods()
        baseline = make_accepted_baseline()
        next_release = make_tideglass_pack(
            version="1.1.0",
            commit=PACK_COMMIT_V2,
            members=[
                make_member_pin(
                    "tideglass-support",
                    version="1.1.0",
                    commit=SUPPORT_COMMIT_V2,
                    subdir="mods/tideglass-support",
                    sha256=SUPPORT_SHA_V2,
                ),
                make_member_pin(
                    "tideglass-campaign",
                    version="1.1.0",
                    commit=CAMPAIGN_COMMIT_V2,
                    subdir="mods/tideglass-campaign",
                    sha256=CAMPAIGN_SHA_V2,
                ),
            ],
        )

        result = check_pack_defaults(
            reviewed_mods,
            [next_release],
            accepted_baseline=baseline,
        )

        self.assertTrue(result.is_valid, [error.format_line() for error in result.errors])
        assert result.advisory_catalog is not None
        versions = [
            pack.version
            for pack in result.advisory_catalog.packs
            if pack.pack_id == "tideglass-pack"
        ]
        self.assertEqual(versions, ["1.0.0", "1.1.0"])

    def test_each_individual_mutation_under_accepted_version_is_rejected_and_identified(self) -> None:
        reviewed_mods = make_tideglass_reviewed_mods()
        baseline = make_accepted_baseline()

        added_member_pack = make_tideglass_pack(
            members=[
                make_member_pin(
                    "tideglass-support",
                    version="1.0.0",
                    commit=SUPPORT_COMMIT_V1,
                    subdir="mods/tideglass-support",
                    sha256=SUPPORT_SHA_V1,
                ),
                make_member_pin(
                    "tideglass-campaign",
                    version="1.0.0",
                    commit=CAMPAIGN_COMMIT_V1,
                    subdir="mods/tideglass-campaign",
                    sha256=CAMPAIGN_SHA_V1,
                ),
                make_member_pin(
                    "tideglass-extra",
                    version="1.0.0",
                    commit=EXTRA_COMMIT_V1,
                    subdir="mods/tideglass-extra",
                    sha256=EXTRA_SHA_V1,
                ),
            ]
        )

        reordered_pack = make_tideglass_pack(
            members=[
                make_member_pin(
                    "tideglass-campaign",
                    version="1.0.0",
                    commit=CAMPAIGN_COMMIT_V1,
                    subdir="mods/tideglass-campaign",
                    sha256=CAMPAIGN_SHA_V1,
                ),
                make_member_pin(
                    "tideglass-support",
                    version="1.0.0",
                    commit=SUPPORT_COMMIT_V1,
                    subdir="mods/tideglass-support",
                    sha256=SUPPORT_SHA_V1,
                ),
            ]
        )

        member_version_changed_pack = make_tideglass_pack(
            members=[
                make_member_pin(
                    "tideglass-support",
                    version="1.1.0",
                    commit=SUPPORT_COMMIT_V2,
                    subdir="mods/tideglass-support",
                    sha256=SUPPORT_SHA_V2,
                ),
                make_member_pin(
                    "tideglass-campaign",
                    version="1.0.0",
                    commit=CAMPAIGN_COMMIT_V1,
                    subdir="mods/tideglass-campaign",
                    sha256=CAMPAIGN_SHA_V1,
                ),
            ]
        )

        member_source_changed_pack = make_tideglass_pack(
            members=[
                make_member_pin(
                    "tideglass-support",
                    version="1.0.0",
                    commit=SUPPORT_COMMIT_V2,
                    subdir="mods/tideglass-support",
                    sha256=SUPPORT_SHA_V1,
                ),
                make_member_pin(
                    "tideglass-campaign",
                    version="1.0.0",
                    commit=CAMPAIGN_COMMIT_V1,
                    subdir="mods/tideglass-campaign",
                    sha256=CAMPAIGN_SHA_V1,
                ),
            ]
        )

        member_digest_changed_pack = make_tideglass_pack(
            members=[
                make_member_pin(
                    "tideglass-support",
                    version="1.0.0",
                    commit=SUPPORT_COMMIT_V1,
                    subdir="mods/tideglass-support",
                    sha256=SUPPORT_SHA_V2,
                ),
                make_member_pin(
                    "tideglass-campaign",
                    version="1.0.0",
                    commit=CAMPAIGN_COMMIT_V1,
                    subdir="mods/tideglass-campaign",
                    sha256=CAMPAIGN_SHA_V1,
                ),
            ]
        )

        preset_changed_pack = make_tideglass_pack(
            presets={
                "difficulty": "hard",
                "level_cap": 50,
                "modern_split": True,
            }
        )

        preset_bool_vs_int_pack = make_tideglass_pack(
            presets={
                "difficulty": "standard",
                "level_cap": 50,
                "modern_split": 1,
            }
        )

        pack_origin_commit_changed = make_tideglass_pack(commit=PACK_COMMIT_ALT)
        pack_origin_subdir_changed = make_tideglass_pack(subdir="packs/tideglass-alt")

        removed_member_pack = make_tideglass_pack(
            members=[
                make_member_pin(
                    "tideglass-support",
                    version="1.0.0",
                    commit=SUPPORT_COMMIT_V1,
                    subdir="mods/tideglass-support",
                    sha256=SUPPORT_SHA_V1,
                )
            ]
        )

        member_subdir_changed_pack = make_tideglass_pack(
            members=[
                make_member_pin(
                    "tideglass-support",
                    version="1.0.0",
                    commit=SUPPORT_COMMIT_V1,
                    subdir="mods/tideglass-support-v2",
                    sha256=SUPPORT_SHA_V1,
                ),
                make_member_pin(
                    "tideglass-campaign",
                    version="1.0.0",
                    commit=CAMPAIGN_COMMIT_V1,
                    subdir="mods/tideglass-campaign",
                    sha256=CAMPAIGN_SHA_V1,
                ),
            ]
        )

        preset_added_pack = make_tideglass_pack(
            presets={
                "difficulty": "standard",
                "level_cap": 50,
                "modern_split": True,
                "exp_share": "party",
            }
        )

        preset_removed_pack = make_tideglass_pack(
            presets={
                "difficulty": "standard",
                "level_cap": 50,
            }
        )

        cases = [
            ("member_added", added_member_pack, "baseline_member_set_changed", "tideglass-extra"),
            ("member_removed", removed_member_pack, "baseline_member_set_changed", "tideglass-campaign"),
            ("member_order", reordered_pack, "baseline_member_order_changed", "tideglass-campaign"),
            (
                "member_version",
                member_version_changed_pack,
                "baseline_member_version_changed",
                "tideglass-support",
            ),
            (
                "member_source",
                member_source_changed_pack,
                "baseline_member_origin_changed",
                "tideglass-support",
            ),
            (
                "member_subdir",
                member_subdir_changed_pack,
                "baseline_member_origin_changed",
                "subdir",
            ),
            (
                "member_digest",
                member_digest_changed_pack,
                "baseline_member_digest_changed",
                "tideglass-support",
            ),
            ("preset_value", preset_changed_pack, "baseline_preset_changed", "difficulty"),
            ("preset_added", preset_added_pack, "baseline_preset_changed", "exp_share"),
            ("preset_removed", preset_removed_pack, "baseline_preset_changed", "modern_split"),
            ("preset_bool_vs_int", preset_bool_vs_int_pack, "baseline_preset_changed", "modern_split"),
            ("pack_origin_commit", pack_origin_commit_changed, "baseline_pack_origin_changed", "commit"),
            ("pack_origin_subdir", pack_origin_subdir_changed, "baseline_pack_origin_changed", "subdir"),
        ]

        for label, mutated_pack, expected_code, expected_token in cases:
            with self.subTest(mutation=label):
                result = check_pack_defaults(
                    reviewed_mods,
                    [mutated_pack],
                    accepted_baseline=baseline,
                )

                self.assertFalse(result.is_valid)
                self.assertIsNone(result.advisory_catalog)
                matching = [error for error in result.errors if error.code == expected_code]
                self.assertTrue(
                    matching,
                    f"expected {expected_code}, got {[error.format_line() for error in result.errors]}",
                )
                self.assertTrue(
                    any(expected_token in error.message for error in matching),
                    f"expected {expected_token!r} in {[error.message for error in matching]}",
                )


class AuthorityAndNestedChoiceRejectionTests(unittest.TestCase):
    def test_unrelated_source_cannot_replace_approved_pack_even_with_matching_label_and_version(
        self,
    ) -> None:
        reviewed_mods = make_tideglass_reviewed_mods()
        baseline = make_accepted_baseline()
        spoofed_same_version = make_tideglass_pack(
            pack_id="tideglass-pack",
            name="Tideglass",
            version="1.0.0",
            repository=COMPETING_REPO,
            commit=PACK_COMMIT_V1,
        )
        spoofed_new_version = make_tideglass_pack(
            pack_id="tideglass-pack",
            name="Tideglass",
            version="1.1.0",
            repository=COMPETING_REPO,
            commit=PACK_COMMIT_V2,
        )

        result_same = check_pack_defaults(
            reviewed_mods,
            [spoofed_same_version],
            accepted_baseline=baseline,
        )
        result_new = check_pack_defaults(
            reviewed_mods,
            [spoofed_new_version],
            accepted_baseline=baseline,
        )

        self.assertFalse(result_same.is_valid)
        self.assertIn("competing_origin", {error.code for error in result_same.errors})
        self.assertFalse(result_new.is_valid)
        self.assertIn("competing_origin", {error.code for error in result_new.errors})

    def test_pack_cannot_redirect_member_to_competing_origin(self) -> None:
        reviewed_mods = make_tideglass_reviewed_mods()
        baseline = make_accepted_baseline()
        redirected_pack = make_tideglass_pack(
            version="1.1.0",
            commit=PACK_COMMIT_V2,
            members=[
                make_member_pin(
                    "tideglass-support",
                    version="1.0.0",
                    repository=COMPETING_REPO,
                    commit=SUPPORT_COMMIT_V1,
                    subdir="mods/tideglass-support",
                    sha256=SUPPORT_SHA_V1,
                ),
                make_member_pin(
                    "tideglass-campaign",
                    version="1.0.0",
                    commit=CAMPAIGN_COMMIT_V1,
                    subdir="mods/tideglass-campaign",
                    sha256=CAMPAIGN_SHA_V1,
                ),
            ],
        )

        result = check_pack_defaults(
            reviewed_mods,
            [redirected_pack],
            accepted_baseline=baseline,
        )

        self.assertFalse(result.is_valid)
        self.assertIn("competing_origin", {error.code for error in result.errors})

    def test_competing_candidate_origins_and_unreviewed_allowlist_are_rejected(self) -> None:
        reviewed_mods = make_tideglass_reviewed_mods()
        pack_a = make_tideglass_pack(version="1.0.0", repository=OFFICIAL_PACK_REPO)
        pack_b = make_tideglass_pack(version="1.1.0", repository=COMPETING_REPO, commit=PACK_COMMIT_V2)

        competing_result = check_pack_defaults(reviewed_mods, [pack_a, pack_b])
        self.assertFalse(competing_result.is_valid)
        self.assertIn("competing_origin", {error.code for error in competing_result.errors})

        unlisted_result = check_pack_defaults(
            reviewed_mods,
            [pack_a],
            reviewed_pack_origins={"other-pack": OFFICIAL_PACK_REPO},
        )
        self.assertFalse(unlisted_result.is_valid)
        self.assertIn("unreviewed_origin", {error.code for error in unlisted_result.errors})

    def test_self_claimed_authority_and_embedded_baseline_are_rejected(self) -> None:
        reviewed_mods = make_tideglass_reviewed_mods()
        self_claim_cases = [
            make_tideglass_pack(extra_fields={"official": True}),
            make_tideglass_pack(extra_fields={"approved": True}),
            make_tideglass_pack(extra_fields={"accepted_baseline": {"packs": []}}),
            make_tideglass_pack(extra_fields={"override_origin": COMPETING_REPO}),
            make_tideglass_pack(
                members=[
                    make_member_pin(
                        "tideglass-support",
                        version="1.0.0",
                        commit=SUPPORT_COMMIT_V1,
                        subdir="mods/tideglass-support",
                        sha256=SUPPORT_SHA_V1,
                        extra_fields={"trusted": True},
                    ),
                ]
            ),
        ]

        for candidate in self_claim_cases:
            with self.subTest(candidate=candidate):
                result = check_pack_defaults(reviewed_mods, [candidate])

                self.assertFalse(result.is_valid)
                self.assertIn("self_claimed_authority", {error.code for error in result.errors})

    def test_nested_choices_and_nested_packs_are_rejected(self) -> None:
        reviewed_mods = make_tideglass_reviewed_mods()

        pack_with_choices = make_tideglass_pack(
            extra_fields={"choices": [{"id": "tideglass-extra"}]}
        )
        pack_with_member_option = make_tideglass_pack(
            members=[
                make_member_pin(
                    "tideglass-support",
                    version="1.0.0",
                    commit=SUPPORT_COMMIT_V1,
                    subdir="mods/tideglass-support",
                    sha256=SUPPORT_SHA_V1,
                    extra_fields={"optional": True},
                )
            ]
        )
        pack_with_nested_preset_dict = make_tideglass_pack(
            presets={"difficulty": {"mode": "hard"}}
        )
        pack_with_nested_preset_list = make_tideglass_pack(
            presets={"difficulty": ["standard", "hard"]}
        )
        pack_referencing_pack_kind = make_tideglass_pack(
            members=[
                make_member_pin(
                    "tideglass-support",
                    version="1.0.0",
                    commit=SUPPORT_COMMIT_V1,
                    subdir="mods/tideglass-support",
                    sha256=SUPPORT_SHA_V1,
                    extra_fields={"kind": ENTITY_KIND_PACK},
                )
            ]
        )
        pack_referencing_other_pack_id = make_tideglass_pack(
            pack_id="tideglass-meta",
            name="Tideglass Meta",
            members=[
                make_member_pin(
                    "tideglass-pack",
                    version="1.0.0",
                    repository=OFFICIAL_PACK_REPO,
                    commit=PACK_COMMIT_V1,
                    subdir="packs/tideglass",
                    sha256=SUPPORT_SHA_V1,
                )
            ],
        )

        for candidate in (
            pack_with_choices,
            pack_with_member_option,
            pack_with_nested_preset_dict,
            pack_with_nested_preset_list,
        ):
            result = check_pack_defaults(reviewed_mods, [candidate])
            self.assertFalse(result.is_valid)
            self.assertIn("nested_choice_forbidden", {error.code for error in result.errors})

        for candidate in (pack_referencing_pack_kind, pack_referencing_other_pack_id):
            result = check_pack_defaults(
                reviewed_mods,
                [make_tideglass_pack(), candidate]
                if candidate is pack_referencing_other_pack_id
                else [candidate],
            )
            self.assertFalse(result.is_valid)
            self.assertIn("nested_pack_forbidden", {error.code for error in result.errors})

    def test_structural_guards_and_baseline_consistency_fail_closed(self) -> None:
        reviewed_mods = make_tideglass_reviewed_mods()
        baseline = make_accepted_baseline()

        conflict_origins = check_pack_defaults(
            reviewed_mods,
            [make_tideglass_pack()],
            accepted_baseline=baseline,
            reviewed_pack_origins={"tideglass-pack": COMPETING_REPO},
        )
        self.assertFalse(conflict_origins.is_valid)
        self.assertIn("competing_origin", {error.code for error in conflict_origins.errors})

        reserved_pack = make_tideglass_pack(pack_id="pokemon")
        reserved_result = check_pack_defaults(reviewed_mods, [reserved_pack])
        self.assertFalse(reserved_result.is_valid)
        self.assertIn("reserved_id", {error.code for error in reserved_result.errors})

        empty_members_result = check_pack_defaults(reviewed_mods, [make_tideglass_pack(members=[])])
        self.assertFalse(empty_members_result.is_valid)
        self.assertIn("invalid_members", {error.code for error in empty_members_result.errors})

        null_subdir_pack = make_tideglass_pack()
        null_subdir_pack["reviewed_origin"] = {
            "repository": OFFICIAL_PACK_REPO,
            "commit": PACK_COMMIT_V1,
            "subdir": None,
        }
        null_subdir_result = check_pack_defaults(reviewed_mods, [null_subdir_pack])
        self.assertFalse(null_subdir_result.is_valid)
        self.assertIn("invalid_subdir", {error.code for error in null_subdir_result.errors})

        bad_baseline, baseline_errors = parse_accepted_baseline(
            {"packs": [make_tideglass_pack(extra_fields={"official": True})]}
        )
        self.assertIsNone(bad_baseline)
        self.assertIn("self_claimed_authority", {error.code for error in baseline_errors})


class DeterminismAndLegacyByteIdentityTests(unittest.TestCase):
    def test_advisory_output_repeats_byte_for_byte_independent_of_input_order(self) -> None:
        mods_a = make_tideglass_reviewed_mods()
        mods_b = list(reversed(mods_a))

        pack_a = make_tideglass_pack(
            presets={"modern_split": True, "difficulty": "standard", "level_cap": 50}
        )
        pack_b = make_tideglass_pack(
            presets={"level_cap": 50, "modern_split": True, "difficulty": "standard"}
        )

        result_a = check_pack_defaults(mods_a, [pack_a])
        result_b = check_pack_defaults(mods_b, [pack_b])

        self.assertTrue(result_a.is_valid)
        self.assertTrue(result_b.is_valid)
        assert result_a.advisory_catalog is not None
        assert result_b.advisory_catalog is not None

        rendered_first = result_a.advisory_catalog.render_json()
        rendered_second = result_a.advisory_catalog.render_json()
        rendered_reordered = result_b.advisory_catalog.render_json()

        self.assertEqual(rendered_first.encode("utf-8"), rendered_second.encode("utf-8"))
        self.assertEqual(rendered_first.encode("utf-8"), rendered_reordered.encode("utf-8"))

    def test_actual_pinned_legacy_v1_catalog_repeats_unchanged_and_rejects_disguised_pack(
        self,
    ) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        expected_bytes = (repo_root / "dist" / "index.json").read_bytes()

        self.assertEqual(len(expected_bytes), PINNED_LEGACY_INDEX_SIZE)
        self.assertEqual(hashlib.sha256(expected_bytes).hexdigest(), PINNED_LEGACY_INDEX_SHA256)

        positive = verify_legacy_v1_catalog_unchanged(repo_root, expected_bytes)

        self.assertTrue(positive.matches, [error.format_line() for error in positive.errors])
        self.assertEqual(positive.actual_size, PINNED_LEGACY_INDEX_SIZE)
        self.assertEqual(positive.actual_sha256, PINNED_LEGACY_INDEX_SHA256)

        parsed_legacy = json.loads(expected_bytes.decode("utf-8"))
        self.assertTrue(all("kind" not in entry for entry in parsed_legacy["mods"]))
        self.assertNotIn("tideglass-pack", {entry["id"] for entry in parsed_legacy["mods"]})

        with tempfile.TemporaryDirectory() as temp_dir:
            copied_root = Path(temp_dir) / "hub-copy"
            shutil.copytree(repo_root / "mods", copied_root / "mods")

            disguised_pack_manifest = {
                "schema_version": 1,
                "id": "tideglass-pack",
                "version": "1.0.0",
                "name": "Tideglass",
                "description": "Disguised pack entry that must not leak into legacy v1 catalog.",
                "authors": ["synthetic"],
                "repository": OFFICIAL_PACK_REPO,
                "commit": PACK_COMMIT_V1,
                "subdir": "packs/tideglass",
                "requires": [],
                "engine_min": "0.1.0",
                "tags": ["pack"],
                "sha256": SUPPORT_SHA_V1,
            }
            with (copied_root / "mods" / "tideglass-pack.json").open(
                "w", encoding="utf-8", newline="\n"
            ) as handle:
                json.dump(disguised_pack_manifest, handle, indent=2)

            negative = verify_legacy_v1_catalog_unchanged(copied_root, expected_bytes)

            self.assertFalse(negative.matches)
            self.assertNotEqual(negative.actual_sha256, PINNED_LEGACY_INDEX_SHA256)
            self.assertIn("legacy_catalog_changed", {error.code for error in negative.errors})

        with tempfile.TemporaryDirectory() as temp_dir:
            mutated_root = Path(temp_dir) / "hub-mutated"
            shutil.copytree(repo_root / "mods", mutated_root / "mods")
            mechanics_path = mutated_root / "mods" / "gen4-mechanics.json"
            mechanics_data = json.loads(mechanics_path.read_text(encoding="utf-8"))
            mechanics_data["version"] = "1.1.1"
            with mechanics_path.open("w", encoding="utf-8", newline="\n") as handle:
                json.dump(mechanics_data, handle, indent=2)

            mutated_check = verify_legacy_v1_catalog_unchanged(mutated_root, expected_bytes)

            self.assertFalse(mutated_check.matches)
            self.assertIn("legacy_catalog_changed", {error.code for error in mutated_check.errors})

    def test_pinned_v1_manifests_bridge_cleanly_alongside_synthetic_tideglass_pack(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        hub_validation = validate_repository(repo_root)
        self.assertTrue(hub_validation.is_valid)

        bridged_mods: list[ReviewedModRelease | dict[str, object]] = [
            ReviewedModRelease.from_hub_manifest(manifest)
            for manifest in hub_validation.manifests
        ]
        bridged_mods.extend(make_tideglass_reviewed_mods())

        result = check_pack_defaults(bridged_mods, [make_tideglass_pack()])

        self.assertTrue(result.is_valid, [error.format_line() for error in result.errors])
        assert result.advisory_catalog is not None
        mod_ids = {mod.mod_id for mod in result.advisory_catalog.mods}
        self.assertIn("firered-deluxe", mod_ids)
        self.assertIn("tideglass-campaign", mod_ids)
        self.assertEqual([pack.pack_id for pack in result.advisory_catalog.packs], ["tideglass-pack"])

    def test_cli_checks_advisory_inputs_offline_without_writing_files(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            workspace = Path(temp_dir)
            mods_path = workspace / "reviewed-mods.json"
            packs_path = workspace / "candidate-packs.json"
            baseline_path = workspace / "accepted-baseline.json"

            mods_path.write_text(
                json.dumps(make_tideglass_reviewed_mods(), indent=2) + "\n",
                encoding="utf-8",
            )
            packs_path.write_text(
                json.dumps([make_tideglass_pack()], indent=2) + "\n",
                encoding="utf-8",
            )
            baseline_path.write_text(
                json.dumps({"packs": [make_tideglass_pack()]}, indent=2) + "\n",
                encoding="utf-8",
            )
            before_files = sorted(path.name for path in workspace.iterdir())

            stdout_ok = io.StringIO()
            stderr_ok = io.StringIO()
            with redirect_stdout(stdout_ok), redirect_stderr(stderr_ok):
                exit_ok = check_pack_main(
                    [
                        "--mods",
                        str(mods_path),
                        "--packs",
                        str(packs_path),
                        "--baseline",
                        str(baseline_path),
                    ]
                )

            self.assertEqual(exit_ok, 0, stderr_ok.getvalue())
            self.assertEqual(sorted(path.name for path in workspace.iterdir()), before_files)

            bad_packs_path = workspace / "bad-packs.json"
            bad_packs_path.write_text(
                json.dumps([make_tideglass_pack(presets={"difficulty": "changed"})], indent=2)
                + "\n",
                encoding="utf-8",
            )

            stdout_fail = io.StringIO()
            stderr_fail = io.StringIO()
            with redirect_stdout(stdout_fail), redirect_stderr(stderr_fail):
                exit_fail = check_pack_main(
                    [
                        "--mods",
                        str(mods_path),
                        "--packs",
                        str(bad_packs_path),
                        "--baseline",
                        str(baseline_path),
                    ]
                )

            self.assertEqual(exit_fail, 1)
            self.assertIn("baseline_preset_changed", stderr_fail.getvalue())


class CanonicalRepositoryUrlTests(unittest.TestCase):
    NON_CANONICAL_REPOSITORIES: tuple[tuple[str, str], ...] = (
        ("uppercase_host", "https://Example.COM/org/pack.git"),
        ("underscore_host", "https://sub_domain.example.com/org/pack.git"),
        ("trailing_dot_host", "https://example.com./org/pack.git"),
        ("explicit_default_port", "https://example.com:443/org/pack.git"),
        ("zero_port", "https://example.com:0/org/pack.git"),
        ("out_of_range_port", "https://example.com:99999/org/pack.git"),
        ("non_numeric_port", "https://example.com:abc/org/pack.git"),
        ("leading_zero_port", "https://example.com:08443/org/pack.git"),
        ("empty_port", "https://example.com:/org/pack.git"),
        ("dotdot_segment", "https://example.com/org/../other/pack.git"),
        ("dot_segment", "https://example.com/org/./pack.git"),
        ("empty_segment", "https://example.com/org//pack.git"),
        ("trailing_slash", "https://example.com/org/pack.git/"),
        ("backslash_segment", "https://example.com/org\\pack.git"),
        ("space_in_path", "https://example.com/org/bad space/pack.git"),
        ("disallowed_path_char", "https://example.com/org/pack!name.git"),
        ("malformed_ipv6_bracket", "https://[bad/org/pack.git"),
    )

    def test_valid_canonical_repository_urls_pass_across_candidates_baselines_and_allowlists(
        self,
    ) -> None:
        canonical_pack_repos = (
            "https://example.com/org/pack.git",
            "https://example.com:8443/org/pack.git",
        )
        for pack_repo in canonical_pack_repos:
            with self.subTest(repository=pack_repo):
                reviewed_mods = make_tideglass_reviewed_mods()
                candidate_pack = make_tideglass_pack(repository=pack_repo)
                baseline = make_accepted_baseline(
                    packs=[make_tideglass_pack(repository=pack_repo)],
                    approved_origins={"tideglass-pack": pack_repo},
                )

                result = check_pack_defaults(
                    reviewed_mods,
                    [candidate_pack],
                    accepted_baseline=baseline,
                    reviewed_pack_origins={"tideglass-pack": pack_repo},
                )

                self.assertTrue(result.is_valid, [error.format_line() for error in result.errors])
                self.assertIsNotNone(result.advisory_catalog)
                assert result.advisory_catalog is not None
                self.assertEqual(
                    result.advisory_catalog.packs[0].reviewed_origin.repository,
                    pack_repo,
                )

    def test_candidate_pack_rejects_non_canonical_and_malformed_repository_urls(self) -> None:
        reviewed_mods = make_tideglass_reviewed_mods()
        canonical_repo = "https://example.com/org/pack.git"
        baseline = make_accepted_baseline(
            packs=[make_tideglass_pack(repository=canonical_repo)],
            approved_origins={"tideglass-pack": canonical_repo},
        )

        for label, bad_repo in self.NON_CANONICAL_REPOSITORIES:
            with self.subTest(case=label, repository=bad_repo):
                candidate_pack = make_tideglass_pack(repository=bad_repo)

                result = check_pack_defaults(
                    reviewed_mods,
                    [candidate_pack],
                    accepted_baseline=baseline,
                    reviewed_pack_origins={"tideglass-pack": canonical_repo},
                )

                self.assertFalse(result.is_valid)
                self.assertIsNone(result.advisory_catalog)
                self.assertIn("invalid_repository", {error.code for error in result.errors})

    def test_candidate_member_and_reviewed_mod_reject_non_canonical_repository_urls(self) -> None:
        for label, bad_repo in self.NON_CANONICAL_REPOSITORIES:
            with self.subTest(case=label, repository=bad_repo):
                bad_member_pack = make_tideglass_pack(
                    members=[
                        make_member_pin(
                            "tideglass-support",
                            version="1.0.0",
                            repository=bad_repo,
                            commit=SUPPORT_COMMIT_V1,
                            subdir="mods/tideglass-support",
                            sha256=SUPPORT_SHA_V1,
                        ),
                        make_member_pin(
                            "tideglass-campaign",
                            version="1.0.0",
                            commit=CAMPAIGN_COMMIT_V1,
                            subdir="mods/tideglass-campaign",
                            sha256=CAMPAIGN_SHA_V1,
                        ),
                    ]
                )
                member_result = check_pack_defaults(
                    make_tideglass_reviewed_mods(),
                    [bad_member_pack],
                )
                self.assertFalse(member_result.is_valid)
                self.assertIsNone(member_result.advisory_catalog)
                self.assertIn("invalid_repository", {error.code for error in member_result.errors})

                bad_mod_instance = ReviewedModRelease(
                    mod_id="tideglass-support",
                    version="1.0.0",
                    name="Tideglass Support",
                    reviewed_origin=ReviewedOrigin(
                        repository=bad_repo,
                        commit=SUPPORT_COMMIT_V1,
                        subdir="mods/tideglass-support",
                    ),
                    sha256=SUPPORT_SHA_V1,
                )
                mod_result = check_pack_defaults([bad_mod_instance], [])
                self.assertFalse(mod_result.is_valid)
                self.assertIsNone(mod_result.advisory_catalog)
                self.assertIn("invalid_repository", {error.code for error in mod_result.errors})

    def test_baseline_and_origin_allowlist_reject_non_canonical_repository_urls(self) -> None:
        reviewed_mods = make_tideglass_reviewed_mods()
        valid_pack = make_tideglass_pack()

        for label, bad_repo in self.NON_CANONICAL_REPOSITORIES:
            with self.subTest(case=label, repository=bad_repo):
                bad_baseline_pack, baseline_pack_errors = parse_accepted_baseline(
                    {"packs": [make_tideglass_pack(repository=bad_repo)]}
                )
                self.assertIsNone(bad_baseline_pack)
                self.assertIn("invalid_repository", {error.code for error in baseline_pack_errors})

                bad_baseline_origins, baseline_origin_errors = parse_accepted_baseline(
                    {
                        "packs": [valid_pack],
                        "approved_origins": {"tideglass-pack": bad_repo},
                    }
                )
                self.assertIsNone(bad_baseline_origins)
                self.assertIn("invalid_repository", {error.code for error in baseline_origin_errors})

                allowlist_result = check_pack_defaults(
                    reviewed_mods,
                    [valid_pack],
                    reviewed_pack_origins={"tideglass-pack": bad_repo},
                )
                self.assertFalse(allowlist_result.is_valid)
                self.assertIsNone(allowlist_result.advisory_catalog)
                self.assertIn("invalid_repository", {error.code for error in allowlist_result.errors})

    def test_programmatic_accepted_baseline_rejects_non_canonical_repository_urls(self) -> None:
        reviewed_mods = make_tideglass_reviewed_mods()
        valid_member = PackMemberPin(
            member_id="tideglass-support",
            version="1.0.0",
            reviewed_origin=ReviewedOrigin(
                repository=OFFICIAL_MODS_REPO,
                commit=SUPPORT_COMMIT_V1,
                subdir="mods/tideglass-support",
            ),
            sha256=SUPPORT_SHA_V1,
        )
        bad_origin_pack = FlatPackDefault(
            pack_id="tideglass-pack",
            version="1.0.0",
            name="Tideglass",
            reviewed_origin=ReviewedOrigin(
                repository="https://Example.COM/org/pack.git",
                commit=PACK_COMMIT_V1,
                subdir="packs/tideglass",
            ),
            members=(valid_member,),
            presets=(("difficulty", "standard"),),
        )
        bad_baseline_from_pack = AcceptedPackBaseline(packs=(bad_origin_pack,))

        pack_result = check_pack_defaults(
            reviewed_mods,
            [],
            accepted_baseline=bad_baseline_from_pack,
        )
        self.assertFalse(pack_result.is_valid)
        self.assertIsNone(pack_result.advisory_catalog)
        self.assertIn("invalid_repository", {error.code for error in pack_result.errors})

        bad_member = PackMemberPin(
            member_id="tideglass-support",
            version="1.0.0",
            reviewed_origin=ReviewedOrigin(
                repository="https://example.com:443/org/mods.git",
                commit=SUPPORT_COMMIT_V1,
                subdir="mods/tideglass-support",
            ),
            sha256=SUPPORT_SHA_V1,
        )
        bad_member_pack = FlatPackDefault(
            pack_id="tideglass-pack",
            version="1.0.0",
            name="Tideglass",
            reviewed_origin=ReviewedOrigin(
                repository=OFFICIAL_PACK_REPO,
                commit=PACK_COMMIT_V1,
                subdir="packs/tideglass",
            ),
            members=(bad_member,),
            presets=(("difficulty", "standard"),),
        )
        member_result = check_pack_defaults(
            reviewed_mods,
            [],
            accepted_baseline=AcceptedPackBaseline(packs=(bad_member_pack,)),
        )
        self.assertFalse(member_result.is_valid)
        self.assertIsNone(member_result.advisory_catalog)
        self.assertIn("invalid_repository", {error.code for error in member_result.errors})

        bad_baseline_from_allowlist = AcceptedPackBaseline(
            packs=(),
            approved_origins=(("tideglass-pack", "https://[bad/org/pack.git"),),
        )
        allowlist_result = check_pack_defaults(
            reviewed_mods,
            [],
            accepted_baseline=bad_baseline_from_allowlist,
        )
        self.assertFalse(allowlist_result.is_valid)
        self.assertIsNone(allowlist_result.advisory_catalog)
        self.assertIn("invalid_repository", {error.code for error in allowlist_result.errors})


if __name__ == "__main__":
    unittest.main()
