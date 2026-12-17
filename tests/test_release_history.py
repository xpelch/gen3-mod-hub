from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from scripts.build_index import build_index
from scripts.release_history import (
    MAX_UINT64,
    ModHistory,
    NormalizedCatalog,
    ReleaseRecord,
    WithdrawalInfo,
    compare_against_baseline,
    load_baseline_catalog,
    parse_canonical_version,
    parse_withdrawal_authorizations,
    project_v1_manifests,
)
from scripts.validate_hub import validate_mod_manifest_file, validate_repository
from tests.test_hub import (
    LANTERN_COMMIT_100,
    LANTERN_COMMIT_110,
    LANTERN_REPO,
    LANTERN_SHA256_100,
    LANTERN_SHA256_110,
    make_active_release,
    make_manifest,
    make_v2_manifest,
    make_withdrawn_release,
    write_json,
    write_manifest,
)


def make_release_record(version: str = "1.0.0", **overrides: object) -> ReleaseRecord:
    defaults: dict[str, object] = {
        "version": version,
        "status": "active",
        "sha256": LANTERN_SHA256_100,
        "repository": LANTERN_REPO,
        "commit": LANTERN_COMMIT_100,
        "subdir": "mods/lantern",
        "requires": (),
        "engine_min": "0.1.0",
    }
    defaults.update(overrides)
    return ReleaseRecord(**defaults)  # type: ignore[arg-type]


class CanonicalVersionContractTests(unittest.TestCase):
    def test_accepts_canonical_major_minor_patch_within_uint64_and_32_ascii_bytes(self) -> None:
        valid_cases = [
            ("0.0.0", (0, 0, 0)),
            ("0.1.0", (0, 1, 0)),
            ("1.2.10", (1, 2, 10)),
            (f"{MAX_UINT64}.0.0", (MAX_UINT64, 0, 0)),
            ("9999999999.9999999999.9999999999", (9999999999, 9999999999, 9999999999)),
        ]
        for raw, expected in valid_cases:
            with self.subTest(version=raw):
                self.assertEqual(parse_canonical_version(raw), expected)

        self.assertLess(parse_canonical_version("1.2.0"), parse_canonical_version("1.10.0"))

    def test_rejects_prerelease_build_leading_zeros_overflow_and_overlong_versions(self) -> None:
        invalid_cases: list[object] = [
            "",
            "1.0",
            "1.0.0.0",
            "01.0.0",
            "1.02.0",
            "1.0.03",
            "1.0.0-alpha.1",
            "1.1.0-rc.1",
            "1.0.0-01",
            "1.0.0+b1",
            "1.0.0+b2",
            "1.0.0\n",
            " 1.0.0",
            f"{MAX_UINT64 + 1}.0.0",
            "12345678901.12345678901.123456789",  # 33 ASCII bytes > 32
            "1.0.\u0660",  # non-ASCII digit
            100,
        ]
        for raw in invalid_cases:
            with self.subTest(version=raw):
                self.assertIsNone(parse_canonical_version(raw))

    V1_SCHEMA_MAX_VERSION_LENGTH = 64

    @staticmethod
    def _approved_origins() -> dict[str, object]:
        return {
            "alpha": {
                "source_kind": "git",
                "repository": "https://github.com/xpelch/gen3-mods",
                "subdir": "mods/alpha",
            },
            "lantern": {
                "source_kind": "git",
                "repository": LANTERN_REPO,
                "subdir": "mods/lantern",
            },
        }

    def _assert_v1_legacy_semver_standalone_only(
        self,
        field_name: str,
        expected_code: str,
        legacy_value: str,
    ) -> None:
        approved_origins = self._approved_origins()
        manifest_payload = (
            make_manifest("alpha", version=legacy_value)
            if field_name == "version"
            else make_manifest("alpha", version="1.0.0", engine_min=legacy_value)
        )

        with tempfile.TemporaryDirectory() as outer_dir:
            outer = Path(outer_dir)
            repo_root = outer / "repo"
            manifest_path = write_manifest(repo_root, "alpha.json", manifest_payload)

            standalone_result = validate_repository(repo_root)
            self.assertTrue(
                standalone_result.is_valid,
                [error.format_line() for error in standalone_result.errors],
            )
            self.assertEqual(len(standalone_result.manifests), 1)
            self.assertEqual(getattr(standalone_result.manifests[0], field_name), legacy_value)
            self.assertEqual(standalone_result.history.mods, ())

            standalone_v1_out = outer / "out-v1" / "index.json"
            standalone_build = build_index(repo_root, standalone_v1_out)
            self.assertTrue(
                standalone_build.is_valid,
                [error.format_line() for error in standalone_build.errors],
            )
            self.assertEqual(standalone_build.history.mods, ())
            emitted_v1 = json.loads(standalone_v1_out.read_text(encoding="utf-8"))
            self.assertEqual(emitted_v1["format_version"], 1)
            self.assertEqual(emitted_v1["mods"][0][field_name], legacy_value)

            baseline_from_v1, baseline_errors = load_baseline_catalog(standalone_v1_out)
            self.assertIsNone(baseline_from_v1)
            self.assertEqual([error.code for error in baseline_errors], ["invalid_baseline"])
            self.assertIn(field_name, baseline_errors[0].message)

            converted_history, conversion_errors = validate_mod_manifest_file(
                manifest_path, repo_root
            )
            self.assertIsNone(converted_history)
            self.assertEqual(
                [(error.path, error.code) for error in conversion_errors],
                [("mods/alpha.json", expected_code)],
            )

            require_v2_result = validate_repository(
                repo_root,
                require_v2=True,
                approved_origins=approved_origins,
            )
            self.assertFalse(require_v2_result.is_valid)
            self.assertEqual(
                [(error.path, error.code) for error in require_v2_result.errors],
                [("mods/alpha.json", expected_code)],
            )
            self.assertEqual(require_v2_result.manifests, ())
            self.assertEqual(require_v2_result.history.mods, ())

            v1_out = outer / "out-v2" / "index.json"
            v2_out = outer / "out-v2" / "index.v2.json"
            v2_build = build_index(
                repo_root,
                v1_out,
                v2_output_path=v2_out,
                approved_origins=approved_origins,
            )
            self.assertFalse(v2_build.is_valid)
            self.assertEqual(
                [(error.path, error.code) for error in v2_build.errors],
                [("mods/alpha.json", expected_code)],
            )
            self.assertEqual(v2_build.manifests, ())
            self.assertEqual(v2_build.history.mods, ())
            self.assertFalse(v1_out.exists())
            self.assertFalse(v2_out.exists())

            baseline_path = write_json(
                outer / "trusted" / "baseline.v2.json",
                {
                    "format": "gen3-mod-hub-index",
                    "format_version": 2,
                    "mods": [
                        {
                            "id": "lantern",
                            "name": "Lantern",
                            "description": "Synthetic lighting palette fixture for catalog history tests.",
                            "tags": ["lighting", "synthetic"],
                            "releases": [make_active_release("1.0.0")],
                        }
                    ],
                },
            )
            write_manifest(
                repo_root,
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

            history_validation = validate_repository(
                repo_root,
                baseline_path=baseline_path,
                approved_origins=approved_origins,
            )
            self.assertFalse(history_validation.is_valid)
            self.assertEqual(
                [(error.path, error.code) for error in history_validation.errors],
                [("mods/alpha.json", expected_code)],
            )
            self.assertEqual(history_validation.manifests, ())
            self.assertNotIn("alpha", {mod.mod_id for mod in history_validation.history.mods})

            history_v1_out = outer / "out-history" / "index.json"
            history_v2_out = outer / "out-history" / "index.v2.json"
            history_build = build_index(
                repo_root,
                history_v1_out,
                v2_output_path=history_v2_out,
                baseline_path=baseline_path,
                approved_origins=approved_origins,
            )
            self.assertFalse(history_build.is_valid)
            self.assertEqual(
                [(error.path, error.code) for error in history_build.errors],
                [("mods/alpha.json", expected_code)],
            )
            self.assertEqual(history_build.manifests, ())
            self.assertNotIn("alpha", {mod.mod_id for mod in history_build.history.mods})
            self.assertFalse(history_v1_out.exists())
            self.assertFalse(history_v2_out.exists())

    def _assert_v1_manifest_version_rejected(
        self,
        field_name: str,
        expected_code: str,
        bad_value: str,
    ) -> None:
        manifest_payload = (
            make_manifest("alpha", version=bad_value)
            if field_name == "version"
            else make_manifest("alpha", version="1.0.0", engine_min=bad_value)
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = Path(temp_dir)
            write_manifest(repo_root, "alpha.json", manifest_payload)

            result = validate_repository(repo_root)

            self.assertFalse(result.is_valid)
            self.assertEqual(
                [(error.path, error.code) for error in result.errors],
                [("mods/alpha.json", expected_code)],
            )
            self.assertEqual(result.manifests, ())
            self.assertEqual(result.history.mods, ())

    def _assert_v2_manifest_version_rejected(
        self,
        field_name: str,
        expected_code: str,
        bad_value: str,
    ) -> None:
        release = (
            make_active_release(bad_value)
            if field_name == "version"
            else make_active_release("1.0.0", engine_min=bad_value)
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = Path(temp_dir)
            write_manifest(repo_root, "lantern.json", make_v2_manifest("lantern", [release]))

            result = validate_repository(repo_root, approved_origins=self._approved_origins())

            self.assertFalse(result.is_valid)
            self.assertEqual(
                [(error.path, error.code) for error in result.errors],
                [("mods/lantern.json", expected_code)],
            )
            self.assertEqual(result.manifests, ())
            self.assertEqual(result.history.mods, ())

    def test_v1_prerelease_and_build_metadata_allowed_standalone_but_rejected_in_v2_history(
        self,
    ) -> None:
        max_len_legacy_v1 = "1.0.0+" + ("b" * 58)
        self.assertEqual(len(max_len_legacy_v1), self.V1_SCHEMA_MAX_VERSION_LENGTH)

        cases = (
            ("version", "invalid_version", "1.0.0+b1"),
            ("version", "invalid_version", "1.1.0-rc.1"),
            ("version", "invalid_version", max_len_legacy_v1),
            ("engine_min", "invalid_engine_min", "1.0.0+b1"),
            ("engine_min", "invalid_engine_min", "1.1.0-rc.1"),
            ("engine_min", "invalid_engine_min", max_len_legacy_v1),
        )
        for field_name, expected_code, legacy_value in cases:
            with self.subTest(field=field_name, value=legacy_value):
                self._assert_v1_legacy_semver_standalone_only(
                    field_name,
                    expected_code,
                    legacy_value,
                )

    def test_v1_and_v2_manifests_reject_malformed_and_out_of_bound_versions(self) -> None:
        overlong_v1 = "1.0.0+" + ("b" * 59)
        self.assertEqual(len(overlong_v1), self.V1_SCHEMA_MAX_VERSION_LENGTH + 1)

        field_cases = (
            ("version", "invalid_version"),
            ("engine_min", "invalid_engine_min"),
        )
        v1_rejected_values = (
            "01.0.0",
            overlong_v1,
            "1.0.\u0660",
            "1.0.0\n",
        )
        v2_rejected_values = (
            "1.0.0+b1",
            "1.1.0-rc.1",
            "01.0.0",
            f"{MAX_UINT64 + 1}.0.0",
            "12345678901.12345678901.123456789",
            overlong_v1,
        )

        v1_cases = tuple(
            (field_name, expected_code, bad_value)
            for field_name, expected_code in field_cases
            for bad_value in v1_rejected_values
        )
        for field_name, expected_code, bad_value in v1_cases:
            with self.subTest(schema=1, field=field_name, value=bad_value):
                self._assert_v1_manifest_version_rejected(field_name, expected_code, bad_value)

        v2_cases = tuple(
            (field_name, expected_code, bad_value)
            for field_name, expected_code in field_cases
            for bad_value in v2_rejected_values
        )
        for field_name, expected_code, bad_value in v2_cases:
            with self.subTest(schema=2, field=field_name, value=bad_value):
                self._assert_v2_manifest_version_rejected(field_name, expected_code, bad_value)


class LegacyProjectionContractTests(unittest.TestCase):
    def test_rejects_unrepresentable_release_rather_than_weakening_v1(self) -> None:
        unrepresentable = make_release_record(
            "1.0.0",
            extra_technical_fields=(("permissions", ("network",)),),
        )
        mod = ModHistory(
            schema_version=2,
            mod_id="lantern",
            name="Lantern",
            description="Synthetic fixture.",
            authors=("xpelch",),
            tags=("synthetic",),
            releases=(unrepresentable,),
        )
        catalog = NormalizedCatalog(mods=(mod,))

        # Normalized v2 history preserves unknown technical semantics.
        v2_release = catalog.to_v2_dict()["mods"][0]["releases"][0]  # type: ignore[index]
        self.assertEqual(v2_release["permissions"], ("network",))

        # Legacy v1 projection refuses rather than stripping/weakening.
        manifests, errors = project_v1_manifests(catalog)
        self.assertEqual(manifests, ())
        self.assertEqual([error.code for error in errors], ["unrepresentable_v1_projection"])

    def test_prefers_highest_compatible_older_release_when_latest_is_unrepresentable(self) -> None:
        older_clean = make_release_record("1.0.0")
        newer_non_git = make_release_record(
            "2.0.0",
            source_kind="archive",
            commit=LANTERN_COMMIT_110,
            sha256=LANTERN_SHA256_110,
        )
        mod = ModHistory(
            schema_version=2,
            mod_id="lantern",
            name="Lantern",
            description="Synthetic fixture.",
            authors=("xpelch",),
            tags=("synthetic",),
            releases=(older_clean, newer_non_git),
        )
        catalog = NormalizedCatalog(mods=(mod,))

        manifests, errors = project_v1_manifests(catalog)
        self.assertEqual(errors, [])
        self.assertEqual([(manifest.mod_id, manifest.version) for manifest in manifests], [("lantern", "1.0.0")])

    def test_rejects_dependent_of_unrepresentable_mod_when_no_fallback_exists(self) -> None:
        base_mod = ModHistory(
            schema_version=2,
            mod_id="base-lib",
            name="Base",
            description="Base lib.",
            authors=("xpelch",),
            tags=(),
            releases=(
                make_release_record(
                    "1.0.0",
                    extra_technical_fields=(("requires_ranges", {"core": ">=1.0.0"}),),
                ),
            ),
        )
        app_mod = ModHistory(
            schema_version=2,
            mod_id="app-pack",
            name="App",
            description="App pack.",
            authors=("xpelch",),
            tags=(),
            releases=(make_release_record("1.0.0", requires=("base-lib",)),),
        )
        catalog = NormalizedCatalog(mods=(app_mod, base_mod))

        manifests, errors = project_v1_manifests(catalog)
        self.assertEqual(manifests, ())
        self.assertTrue(any(error.code == "unrepresentable_v1_projection" for error in errors))

    def test_never_promotes_withdrawn_newer_release_over_older_active_release(self) -> None:
        active_100 = make_release_record("1.0.0")
        withdrawn_110 = ReleaseRecord(
            version="1.1.0",
            status="withdrawn",
            sha256=LANTERN_SHA256_110,
            withdrawal=WithdrawalInfo(reason="recalled"),
        )
        mod = ModHistory(
            schema_version=2,
            mod_id="lantern",
            name="Lantern",
            description="Synthetic fixture.",
            authors=("xpelch",),
            tags=(),
            releases=(active_100, withdrawn_110),
        )
        catalog = NormalizedCatalog(mods=(mod,))

        manifests, errors = project_v1_manifests(catalog)
        self.assertEqual(errors, [])
        self.assertEqual([(manifest.mod_id, manifest.version) for manifest in manifests], [("lantern", "1.0.0")])

    def test_cycle_falls_back_to_compatible_older_release_when_available(self) -> None:
        alpha_mod = ModHistory(
            schema_version=2,
            mod_id="alpha",
            name="Alpha",
            description="Alpha mod.",
            authors=("xpelch",),
            tags=(),
            releases=(
                make_release_record("1.0.0", requires=()),
                make_release_record(
                    "2.0.0",
                    commit=LANTERN_COMMIT_110,
                    sha256=LANTERN_SHA256_110,
                    requires=("beta",),
                ),
            ),
        )
        beta_mod = ModHistory(
            schema_version=2,
            mod_id="beta",
            name="Beta",
            description="Beta mod.",
            authors=("xpelch",),
            tags=(),
            releases=(make_release_record("1.0.0", requires=("alpha",)),),
        )
        catalog = NormalizedCatalog(mods=(alpha_mod, beta_mod))

        manifests, errors = project_v1_manifests(catalog)
        self.assertEqual(errors, [])
        self.assertEqual(
            [(manifest.mod_id, manifest.version) for manifest in manifests],
            [("alpha", "1.0.0"), ("beta", "1.0.0")],
        )


class BaselineValidationTests(unittest.TestCase):
    def test_rejects_malformed_or_missing_baseline_and_bad_withdrawal_specs(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            catalog, errors = load_baseline_catalog(root / "missing.json")
            self.assertIsNone(catalog)
            self.assertIn("invalid_baseline", {error.code for error in errors})

            bad_json = root / "dup.json"
            bad_json.write_text(
                '{"format": "gen3-mod-hub-index", "format": "gen3-mod-hub-index", "format_version": 2, "mods": []}\n',
                encoding="utf-8",
            )
            catalog_dup, errors_dup = load_baseline_catalog(bad_json)
            self.assertIsNone(catalog_dup)
            self.assertIn("invalid_baseline", {error.code for error in errors_dup})

            bad_v2 = write_json(
                root / "bad-v2.json",
                {
                    "format": "gen3-mod-hub-index",
                    "format_version": 2,
                    "mods": [
                        {
                            "id": "lantern",
                            "name": "Lantern",
                            "description": "Fixture",
                            "tags": [],
                            "releases": [
                                make_active_release("1.0.0+b1"),
                            ],
                        }
                    ],
                },
            )
            catalog_ver, errors_ver = load_baseline_catalog(bad_v2)
            self.assertIsNone(catalog_ver)
            self.assertIn("invalid_baseline", {error.code for error in errors_ver})

        parsed, auth_errors = parse_withdrawal_authorizations(["lantern", "bad_id@1.0.0", "lantern@1.0.0-rc.1"])
        self.assertEqual(parsed, frozenset())
        self.assertEqual(len(auth_errors), 3)
        self.assertTrue(all(error.code == "invalid_withdrawal_authorization" for error in auth_errors))

    def test_allow_withdrawal_without_baseline_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            write_manifest(root, "lantern.json", make_v2_manifest("lantern"))

            result = validate_repository(root, allowed_withdrawals=("lantern@1.0.0",))
            self.assertFalse(result.is_valid)
            self.assertIn("missing_baseline", {error.code for error in result.errors})

    def test_withdrawn_tombstone_immutability_rejects_digest_or_reason_changes(self) -> None:
        tombstone = ReleaseRecord(
            version="1.0.0",
            status="withdrawn",
            sha256=LANTERN_SHA256_100,
            withdrawal=WithdrawalInfo(reason="upstream_unavailable"),
        )
        changed_reason = ReleaseRecord(
            version="1.0.0",
            status="withdrawn",
            sha256=LANTERN_SHA256_100,
            withdrawal=WithdrawalInfo(reason="different_reason"),
        )
        base_cat = NormalizedCatalog(
            mods=(
                ModHistory(
                    schema_version=2,
                    mod_id="lantern",
                    name="Lantern",
                    description="Fixture",
                    authors=(),
                    tags=(),
                    releases=(tombstone,),
                ),
            )
        )
        cand_cat = NormalizedCatalog(
            mods=(
                ModHistory(
                    schema_version=2,
                    mod_id="lantern",
                    name="Lantern",
                    description="Fixture",
                    authors=("xpelch",),
                    tags=(),
                    releases=(changed_reason,),
                ),
            )
        )

        errors = compare_against_baseline(cand_cat, base_cat)
        self.assertEqual([error.code for error in errors], ["rewritten_history"])
        self.assertIn("lantern@1.0.0", errors[0].message)

    def test_withdrawn_tombstone_sha256_cannot_change_during_authorized_withdrawal(self) -> None:
        active = make_release_record("1.0.0", sha256=LANTERN_SHA256_100)
        bad_tombstone = ReleaseRecord(
            version="1.0.0",
            status="withdrawn",
            sha256=LANTERN_SHA256_110,
            withdrawal=WithdrawalInfo(reason="upstream_unavailable"),
        )
        base_cat = NormalizedCatalog(
            mods=(
                ModHistory(
                    schema_version=2,
                    mod_id="lantern",
                    name="Lantern",
                    description="Fixture",
                    authors=(),
                    tags=(),
                    releases=(active,),
                ),
            )
        )
        cand_cat = NormalizedCatalog(
            mods=(
                ModHistory(
                    schema_version=2,
                    mod_id="lantern",
                    name="Lantern",
                    description="Fixture",
                    authors=("xpelch",),
                    tags=(),
                    releases=(bad_tombstone,),
                ),
            )
        )

        errors = compare_against_baseline(
            cand_cat,
            base_cat,
            allowed_withdrawals=frozenset({("lantern", "1.0.0")}),
        )
        self.assertEqual([error.code for error in errors], ["rewritten_history"])
        self.assertIn("lantern@1.0.0", errors[0].message)


if __name__ == "__main__":
    unittest.main()
