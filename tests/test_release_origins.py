from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import subprocess
import unittest
from unittest import mock
import urllib.request

from scripts.release_origins import (
    DEFAULT_SOURCE_KIND,
    HISTORY_FORMAT_VERSION,
    SUPPORTED_SOURCE_KINDS,
    ApprovedOrigin,
    validate_release_origins,
)

OFFICIAL_LANTERN_REPO = "https://official.example.invalid/studio-a/lantern.git"
COMMUNITY_COMPASS_REPO = "https://community.example.invalid/studio-b/compass.git"
COMPETING_LANTERN_REPO = "https://competitor.example.invalid/fork/lantern.git"

COMMIT_LANTERN_110 = "64610464e21adc7c17c086af2ea8c9a93384fe34"
COMMIT_COMPASS_100 = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
COMMIT_COMPETING_200 = "f0e1d2c3b4a5968778695a4b3c2d1e0f12345678"

SHA256_LANTERN_100 = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
SHA256_LANTERN_110 = "1111111111111111111111111111111111111111111111111111111111111111"
SHA256_COMPASS_100 = "2222222222222222222222222222222222222222222222222222222222222222"
SHA256_COMPETING_200 = "fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210"

ORIGINAL_DIST_INDEX_SIZE = 11415
ORIGINAL_DIST_INDEX_SHA256 = "7e2f98a440f413b731561517c0bf87f18947b63f196f94a1a5ba43d2c8069eae"


def make_active_release(
    version: str = "1.1.0",
    repository: str = OFFICIAL_LANTERN_REPO,
    commit: str = COMMIT_LANTERN_110,
    sha256: str = SHA256_LANTERN_110,
    **overrides: object,
) -> dict[str, object]:
    release: dict[str, object] = {
        "version": version,
        "status": "active",
        "source_kind": "git",
        "repository": repository,
        "commit": commit,
        "engine_min": "0.1.0",
        "requires_mods": [],
        "sha256": sha256,
    }
    release.update(overrides)
    return release


def make_withdrawn_release(
    version: str = "1.0.0",
    sha256: str = SHA256_LANTERN_100,
    **overrides: object,
) -> dict[str, object]:
    release: dict[str, object] = {
        "version": version,
        "status": "withdrawn",
        "sha256": sha256,
    }
    release.update(overrides)
    return release


def make_mod_entry(
    mod_id: str = "lantern",
    releases: list[dict[str, object]] | None = None,
    **overrides: object,
) -> dict[str, object]:
    entry: dict[str, object] = {
        "id": mod_id,
        "name": f"Mod {mod_id}",
        "description": f"Synthetic fixture for {mod_id}.",
        "authors": ["synthetic-maintainer"],
        "releases": [make_active_release()] if releases is None else releases,
    }
    entry.update(overrides)
    return entry


def make_history(mods: list[dict[str, object]]) -> dict[str, object]:
    return {
        "format": "gen3-mod-hub-history",
        "format_version": HISTORY_FORMAT_VERSION,
        "mods": mods,
    }


def make_two_synthetic_approved_origins() -> dict[str, dict[str, object]]:
    return {
        "lantern": {
            "source_kind": "git",
            "repository": OFFICIAL_LANTERN_REPO,
        },
        "compass": {
            "source_kind": "git",
            "repository": COMMUNITY_COMPASS_REPO,
            "subdir": "mods/compass",
        },
    }


class ReleaseOriginsValidationTests(unittest.TestCase):
    def test_supported_source_kinds_only_includes_git(self) -> None:
        self.assertEqual(SUPPORTED_SOURCE_KINDS, frozenset({"git"}))
        self.assertEqual(DEFAULT_SOURCE_KIND, "git")

    def test_ac01_reviewed_lantern_and_second_origin_pass_deterministically_across_two_runs(
        self,
    ) -> None:
        approved_origins = make_two_synthetic_approved_origins()
        lantern_releases = [
            make_withdrawn_release(version="1.0.0", sha256=SHA256_LANTERN_100),
            make_active_release(
                version="1.1.0",
                repository=OFFICIAL_LANTERN_REPO,
                commit=COMMIT_LANTERN_110,
                sha256=SHA256_LANTERN_110,
                unknown_technical_hint={"preserved": True},
            ),
        ]
        compass_releases = [
            make_active_release(
                version="1.0.0",
                repository=COMMUNITY_COMPASS_REPO,
                commit=COMMIT_COMPASS_100,
                subdir="mods/compass",
                sha256=SHA256_COMPASS_100,
            ),
        ]
        history_first = make_history(
            [
                make_mod_entry("lantern", releases=copy.deepcopy(lantern_releases)),
                make_mod_entry("compass", releases=copy.deepcopy(compass_releases)),
            ]
        )
        history_second = make_history(
            [
                make_mod_entry("lantern", releases=copy.deepcopy(lantern_releases)),
                make_mod_entry("compass", releases=copy.deepcopy(compass_releases)),
            ]
        )
        snapshot_before = copy.deepcopy(history_first)

        errors_first = validate_release_origins(history_first, approved_origins)
        errors_second = validate_release_origins(history_second, approved_origins)

        self.assertEqual(errors_first, [])
        self.assertEqual(errors_second, [])
        self.assertEqual(history_first, snapshot_before)
        self.assertEqual(
            json.dumps(history_first, sort_keys=True),
            json.dumps(history_second, sort_keys=True),
        )

    def test_approved_origin_dataclass_and_dot_subdir_canonicalize_to_repo_root(self) -> None:
        approved_origins = {
            "lantern": ApprovedOrigin(
                source_kind="git",
                repository=OFFICIAL_LANTERN_REPO,
                subdir=None,
            ),
        }
        history = make_history(
            [
                make_mod_entry(
                    "lantern",
                    releases=[
                        make_active_release(
                            version="1.1.0",
                            repository=OFFICIAL_LANTERN_REPO,
                            commit=COMMIT_LANTERN_110,
                            subdir=".",
                            sha256=SHA256_LANTERN_110,
                        )
                    ],
                )
            ]
        )

        errors = validate_release_origins(history, approved_origins)

        self.assertEqual(errors, [])

    def test_absent_source_kind_defaults_to_legacy_git(self) -> None:
        approved_origins = {
            "lantern": {
                "source_kind": "git",
                "repository": OFFICIAL_LANTERN_REPO,
                "subdir": "mods/lantern",
            }
        }
        legacy_release = make_active_release(
            version="1.0.0",
            repository=OFFICIAL_LANTERN_REPO,
            commit=COMMIT_LANTERN_110,
            subdir="mods/lantern",
            sha256=SHA256_LANTERN_110,
        )
        legacy_release.pop("source_kind")
        history = make_history([make_mod_entry("lantern", releases=[legacy_release])])

        errors = validate_release_origins(history, approved_origins)

        self.assertEqual(errors, [])

    def test_ac02_unsupported_source_kind_is_rejected_without_downloads(self) -> None:
        approved_origins = make_two_synthetic_approved_origins()
        bad_kinds: list[object] = ["tarball", "http", "zip", "archive", "local", "GIT", "", None, 1]

        with (
            mock.patch.object(urllib.request, "urlopen", side_effect=AssertionError("network call")),
            mock.patch.object(subprocess, "Popen", side_effect=AssertionError("subprocess call")),
            mock.patch.object(subprocess, "run", side_effect=AssertionError("subprocess call")),
        ):
            for bad_kind in bad_kinds:
                with self.subTest(source_kind=bad_kind):
                    history = make_history(
                        [
                            make_mod_entry(
                                "lantern",
                                releases=[make_active_release(version="1.2.0", source_kind=bad_kind)],
                            )
                        ]
                    )

                    errors = validate_release_origins(history, approved_origins)

                    self.assertTrue(errors)
                    self.assertTrue(
                        any(
                            "mod 'lantern' release '1.2.0'" in error
                            and "[unsupported_source_kind]" in error
                            for error in errors
                        ),
                        errors,
                    )

    def test_ac02_full_pin_denial_rejects_missing_and_non_full_commits(self) -> None:
        approved_origins = make_two_synthetic_approved_origins()
        bad_commits: list[object] = [
            "main",
            "refs/heads/main",
            "refs/tags/v1.1.0",
            "v1.1.0",
            "64610464e",
            COMMIT_LANTERN_110[:-1],
            COMMIT_LANTERN_110 + "a",
            COMMIT_LANTERN_110.upper(),
            "z" * 40,
            "",
            None,
        ]

        for bad_commit in bad_commits:
            with self.subTest(commit=bad_commit):
                history = make_history(
                    [
                        make_mod_entry(
                            "lantern",
                            releases=[make_active_release(version="1.1.0", commit=bad_commit)],
                        )
                    ]
                )

                errors = validate_release_origins(history, approved_origins)

                self.assertTrue(
                    any(
                        "mod 'lantern' release '1.1.0'" in error and "[unpinned_commit]" in error
                        for error in errors
                    ),
                    errors,
                )

        missing_commit_release = make_active_release(version="1.1.0")
        missing_commit_release.pop("commit")
        missing_errors = validate_release_origins(
            make_history([make_mod_entry("lantern", releases=[missing_commit_release])]),
            approved_origins,
        )
        self.assertTrue(
            any(
                "mod 'lantern' release '1.1.0'" in error and "[unpinned_commit]" in error
                for error in missing_errors
            ),
            missing_errors,
        )

    def test_ac02_non_canonical_repository_and_invalid_subdir_are_rejected(self) -> None:
        approved_origins = make_two_synthetic_approved_origins()
        bad_repositories: list[object] = [
            "http://official.example.invalid/studio-a/lantern.git",
            "ssh://official.example.invalid/studio-a/lantern.git",
            "file:///tmp/lantern.git",
            "https://user:pass@official.example.invalid/studio-a/lantern.git",
            "https://Official.Example.Invalid/studio-a/lantern.git",
            "https://official.example.invalid:443/studio-a/lantern.git",
            "https://official.example.invalid/studio-a/lantern.git/",
            "https://official.example.invalid/studio-a/../studio-b/lantern.git",
            "https://official.example.invalid/studio-a//lantern.git",
            "https://official.example.invalid/studio-a/lantern.git?ref=main",
            "https://official.example.invalid/studio-a/lantern.git#main",
            "https://official.example.invalid/studio-a/%6cantern.git",
            "https://official.example.invalid/studio-a/lantern.git ",
            "",
            None,
        ]
        for bad_repo in bad_repositories:
            with self.subTest(repository=bad_repo):
                history = make_history(
                    [
                        make_mod_entry(
                            "lantern",
                            releases=[make_active_release(version="1.1.0", repository=bad_repo)],
                        )
                    ]
                )

                errors = validate_release_origins(history, approved_origins)

                self.assertTrue(
                    any(
                        "mod 'lantern' release '1.1.0'" in error
                        and "[invalid_repository]" in error
                        for error in errors
                    ),
                    errors,
                )

        bad_subdirs: list[object] = [
            "../escape",
            "mods/../escape",
            "/etc/passwd",
            "mods/lantern/",
            "mods\\lantern",
            "C:/mods/lantern",
            "",
            "mods//lantern",
            "./mods/lantern",
            None,
        ]
        for bad_subdir in bad_subdirs:
            with self.subTest(subdir=bad_subdir):
                history = make_history(
                    [
                        make_mod_entry(
                            "lantern",
                            releases=[make_active_release(version="1.1.0", subdir=bad_subdir)],
                        )
                    ]
                )

                errors = validate_release_origins(history, approved_origins)

                self.assertTrue(
                    any(
                        "mod 'lantern' release '1.1.0'" in error and "[invalid_subdir]" in error
                        for error in errors
                    ),
                    errors,
                )

    def test_ac03_competing_origin_with_newer_version_rejected_in_both_orders_within_mod(
        self,
    ) -> None:
        approved_origins = make_two_synthetic_approved_origins()
        official_release = make_active_release(
            version="1.1.0",
            repository=OFFICIAL_LANTERN_REPO,
            commit=COMMIT_LANTERN_110,
            sha256=SHA256_LANTERN_110,
        )
        competing_release = make_active_release(
            version="2.0.0",
            repository=COMPETING_LANTERN_REPO,
            commit=COMMIT_COMPETING_200,
            sha256=SHA256_COMPETING_200,
            official=True,
            approved=True,
            trusted=True,
            approved_origin={"source_kind": "git", "repository": COMPETING_LANTERN_REPO},
        )

        errors_official_first = validate_release_origins(
            make_history([make_mod_entry("lantern", releases=[official_release, competing_release])]),
            approved_origins,
        )
        errors_competing_first = validate_release_origins(
            make_history([make_mod_entry("lantern", releases=[competing_release, official_release])]),
            approved_origins,
        )

        self.assertEqual(errors_official_first, errors_competing_first)
        self.assertEqual(len(errors_official_first), 1)
        self.assertIn("mod 'lantern' release '2.0.0' [origin_mismatch]", errors_official_first[0])
        self.assertIn(COMPETING_LANTERN_REPO, errors_official_first[0])
        self.assertIn(OFFICIAL_LANTERN_REPO, errors_official_first[0])

    def test_ac03_competing_mod_entry_rejected_identically_in_either_order(self) -> None:
        approved_origins = make_two_synthetic_approved_origins()
        official_mod = make_mod_entry(
            "lantern",
            releases=[
                make_active_release(
                    version="1.1.0",
                    repository=OFFICIAL_LANTERN_REPO,
                    commit=COMMIT_LANTERN_110,
                    sha256=SHA256_LANTERN_110,
                )
            ],
        )
        competing_mod = make_mod_entry(
            "lantern",
            official=True,
            origin_approved=True,
            releases=[
                make_active_release(
                    version="2.0.0",
                    repository=COMMUNITY_COMPASS_REPO,
                    commit=COMMIT_COMPETING_200,
                    subdir="mods/compass",
                    sha256=SHA256_COMPETING_200,
                )
            ],
        )

        errors_official_first = validate_release_origins(
            make_history([official_mod, competing_mod]),
            approved_origins,
        )
        errors_competing_first = validate_release_origins(
            make_history([competing_mod, official_mod]),
            approved_origins,
        )

        self.assertEqual(errors_official_first, errors_competing_first)
        self.assertTrue(
            any("mod 'lantern' [duplicate_mod_id]" in error for error in errors_official_first),
            errors_official_first,
        )
        self.assertTrue(
            any(
                "mod 'lantern' release '2.0.0' [origin_mismatch]" in error
                for error in errors_official_first
            ),
            errors_official_first,
        )

    def test_ac03_same_digest_competing_claim_cannot_establish_authority(self) -> None:
        approved_origins = make_two_synthetic_approved_origins()
        official_release = make_active_release(
            version="1.1.0",
            repository=OFFICIAL_LANTERN_REPO,
            commit=COMMIT_LANTERN_110,
            sha256=SHA256_LANTERN_110,
        )
        same_digest_newer = make_active_release(
            version="2.0.0",
            repository=COMPETING_LANTERN_REPO,
            commit=COMMIT_COMPETING_200,
            sha256=SHA256_LANTERN_110,
        )
        same_digest_same_version = make_active_release(
            version="1.1.0",
            repository=COMPETING_LANTERN_REPO,
            commit=COMMIT_COMPETING_200,
            sha256=SHA256_LANTERN_110,
        )

        newer_errors_a = validate_release_origins(
            make_history([make_mod_entry("lantern", releases=[official_release, same_digest_newer])]),
            approved_origins,
        )
        newer_errors_b = validate_release_origins(
            make_history([make_mod_entry("lantern", releases=[same_digest_newer, official_release])]),
            approved_origins,
        )
        same_ver_errors_a = validate_release_origins(
            make_history(
                [make_mod_entry("lantern", releases=[official_release, same_digest_same_version])]
            ),
            approved_origins,
        )
        same_ver_errors_b = validate_release_origins(
            make_history(
                [make_mod_entry("lantern", releases=[same_digest_same_version, official_release])]
            ),
            approved_origins,
        )

        self.assertEqual(newer_errors_a, newer_errors_b)
        self.assertEqual(len(newer_errors_a), 1)
        self.assertIn("mod 'lantern' release '2.0.0' [origin_mismatch]", newer_errors_a[0])

        self.assertEqual(same_ver_errors_a, same_ver_errors_b)
        self.assertTrue(
            any("[duplicate_release_version]" in error for error in same_ver_errors_a),
            same_ver_errors_a,
        )
        self.assertTrue(
            any("[origin_mismatch]" in error for error in same_ver_errors_a),
            same_ver_errors_a,
        )

    def test_no_self_conferral_when_mod_not_in_approved_origins(self) -> None:
        history = make_history(
            [
                make_mod_entry(
                    "lantern",
                    official=True,
                    approved=True,
                    trusted=True,
                    approved_origins={
                        "lantern": {"source_kind": "git", "repository": OFFICIAL_LANTERN_REPO}
                    },
                    releases=[
                        make_active_release(
                            version="1.1.0",
                            repository=OFFICIAL_LANTERN_REPO,
                            commit=COMMIT_LANTERN_110,
                            sha256=SHA256_LANTERN_110,
                            official=True,
                            approved=True,
                        )
                    ],
                )
            ]
        )

        errors = validate_release_origins(history, approved_origins={})

        self.assertEqual(len(errors), 1)
        self.assertIn("mod 'lantern' release '1.1.0' [unapproved_origin]", errors[0])

    def test_subdir_mismatch_within_same_repository_is_rejected(self) -> None:
        approved_origins = {
            "compass": {
                "source_kind": "git",
                "repository": COMMUNITY_COMPASS_REPO,
                "subdir": "mods/compass",
            }
        }
        wrong_subdir_release = make_active_release(
            version="1.0.0",
            repository=COMMUNITY_COMPASS_REPO,
            commit=COMMIT_COMPASS_100,
            subdir="mods/other",
            sha256=SHA256_COMPASS_100,
        )

        errors = validate_release_origins(
            make_history([make_mod_entry("compass", releases=[wrong_subdir_release])]),
            approved_origins,
        )

        self.assertEqual(len(errors), 1)
        self.assertIn("mod 'compass' release '1.0.0' [origin_mismatch]", errors[0])

    def test_withdrawn_tombstone_rejects_live_locators(self) -> None:
        approved_origins = make_two_synthetic_approved_origins()
        tombstone_with_locator = make_withdrawn_release(
            version="1.0.0",
            sha256=SHA256_LANTERN_100,
            repository=OFFICIAL_LANTERN_REPO,
            commit=COMMIT_LANTERN_110,
        )

        errors = validate_release_origins(
            make_history([make_mod_entry("lantern", releases=[tombstone_with_locator])]),
            approved_origins,
        )

        self.assertEqual(len(errors), 2)
        self.assertTrue(
            all("[tombstone_live_locator]" in error for error in errors),
            errors,
        )

    def test_approved_origins_rejects_transfers_and_extra_fields(self) -> None:
        multi_origin_attempt = {
            "lantern": [
                {"source_kind": "git", "repository": OFFICIAL_LANTERN_REPO},
                {"source_kind": "git", "repository": COMPETING_LANTERN_REPO},
            ]
        }
        extra_field_attempt = {
            "lantern": {
                "source_kind": "git",
                "repository": OFFICIAL_LANTERN_REPO,
                "commit": COMMIT_LANTERN_110,
            }
        }
        history = make_history([make_mod_entry("lantern")])

        multi_errors = validate_release_origins(history, multi_origin_attempt)
        extra_errors = validate_release_origins(history, extra_field_attempt)

        self.assertTrue(
            any("approved_origins 'lantern' [invalid_approved_origin]" in error for error in multi_errors),
            multi_errors,
        )
        self.assertTrue(
            any("approved_origins 'lantern' [unexpected_origin_field]" in error for error in extra_errors),
            extra_errors,
        )

    def test_boundary_validation_rejects_malformed_history_versions_and_digests(self) -> None:
        approved_origins = make_two_synthetic_approved_origins()

        self.assertTrue(
            any("history [invalid_type]" in error for error in validate_release_origins("bad", {}))
        )
        self.assertTrue(
            any(
                "approved_origins [invalid_type]" in error
                for error in validate_release_origins(make_history([]), [])
            )
        )
        self.assertTrue(
            any(
                "history [invalid_format_version]" in error
                for error in validate_release_origins({"format_version": 1, "mods": []}, {})
            )
        )
        self.assertTrue(
            any(
                "history [invalid_format_version]" in error
                for error in validate_release_origins({"format_version": True, "mods": []}, {})
            )
        )

        bad_versions: list[object] = [
            "1.0.0-alpha.1",
            "1.0.0+build.1",
            "01.0.0",
            "1.0",
            "18446744073709551616.0.0",
            "1." + ("0" * 31),
            "",
            None,
        ]
        for bad_version in bad_versions:
            with self.subTest(version=bad_version):
                errors = validate_release_origins(
                    make_history(
                        [
                            make_mod_entry(
                                "lantern",
                                releases=[make_active_release(version=bad_version)],
                            )
                        ]
                    ),
                    approved_origins,
                )
                self.assertTrue(
                    any("[invalid_version]" in error for error in errors),
                    errors,
                )

        bad_digest_errors = validate_release_origins(
            make_history(
                [
                    make_mod_entry(
                        "lantern",
                        releases=[make_active_release(sha256="deadbeef")],
                    )
                ]
            ),
            approved_origins,
        )
        self.assertTrue(
            any("mod 'lantern' release '1.1.0' [invalid_sha256]" in error for error in bad_digest_errors),
            bad_digest_errors,
        )

        bad_status_errors = validate_release_origins(
            make_history(
                [
                    make_mod_entry(
                        "lantern",
                        releases=[make_active_release(status="pending")],
                    )
                ]
            ),
            approved_origins,
        )
        self.assertTrue(
            any("mod 'lantern' release '1.1.0' [invalid_status]" in error for error in bad_status_errors),
            bad_status_errors,
        )

        unapproved_tombstone_errors = validate_release_origins(
            make_history(
                [
                    make_mod_entry(
                        "lantern",
                        releases=[make_withdrawn_release(version="1.0.0", sha256=SHA256_LANTERN_100)],
                    )
                ]
            ),
            approved_origins={},
        )
        self.assertTrue(
            any(
                "mod 'lantern' release '1.0.0' [unapproved_origin]" in error
                for error in unapproved_tombstone_errors
            ),
            unapproved_tombstone_errors,
        )

    def test_ac04_legacy_git_pointers_from_exported_manifests_remain_intact(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        dist_index_path = repo_root / "dist" / "index.json"
        dist_bytes = dist_index_path.read_bytes()
        self.assertEqual(len(dist_bytes), ORIGINAL_DIST_INDEX_SIZE)
        self.assertEqual(hashlib.sha256(dist_bytes).hexdigest(), ORIGINAL_DIST_INDEX_SHA256)

        legacy_mods: list[dict[str, object]] = []
        fixture_origins: dict[str, dict[str, object]] = {}
        for manifest_path in sorted((repo_root / "mods").glob("*.json")):
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            release: dict[str, object] = {
                "version": manifest["version"],
                "status": "active",
                "repository": manifest["repository"],
                "commit": manifest["commit"],
                "engine_min": manifest["engine_min"],
                "requires_mods": list(manifest["requires"]),
                "sha256": manifest["sha256"],
            }
            origin: dict[str, object] = {
                "source_kind": "git",
                "repository": manifest["repository"],
            }
            if "subdir" in manifest:
                release["subdir"] = manifest["subdir"]
                origin["subdir"] = manifest["subdir"]

            legacy_mods.append(
                {
                    "id": manifest["id"],
                    "name": manifest["name"],
                    "description": manifest["description"],
                    "authors": list(manifest["authors"]),
                    "tags": list(manifest["tags"]),
                    "releases": [release],
                }
            )
            fixture_origins[manifest["id"]] = origin

        history = make_history(legacy_mods)
        snapshot = copy.deepcopy(history)

        errors = validate_release_origins(history, fixture_origins)

        self.assertEqual(errors, [])
        self.assertEqual(history, snapshot)
        self.assertGreaterEqual(len(legacy_mods), 3)
        for mod_entry in history["mods"]:
            release = mod_entry["releases"][0]
            self.assertEqual(len(release["commit"]), 40)
            self.assertEqual(len(release["sha256"]), 64)


if __name__ == "__main__":
    unittest.main()
