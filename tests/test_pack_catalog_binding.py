from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from scripts.build_index import build_index, main as build_index_main
from scripts.check_pack_default import (
    ADVISORY_FORMAT,
    ADVISORY_FORMAT_VERSION,
    ENTITY_KIND_MOD,
    ENTITY_KIND_PACK,
)
from scripts.validate_hub import main as validate_hub_main, validate_repository


REPO_ROOT = Path(__file__).resolve().parent.parent

OFFICIAL_MODS_REPO = "https://github.com/example-org/tideglass-mods"
OFFICIAL_PACK_REPO = "https://github.com/example-org/tideglass-packs"
COMPETING_REPO = "https://github.com/untrusted-fork/tideglass-unofficial"

PACK_COMMIT_V1 = "1111111111111111111111111111111111111111"
PACK_COMMIT_V2 = "2222222222222222222222222222222222222222"
PACK_COMMIT_ALT = "3333333333333333333333333333333333333333"

SUPPORT_COMMIT_V1 = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
SUPPORT_COMMIT_V2 = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
CAMPAIGN_COMMIT_V1 = "cccccccccccccccccccccccccccccccccccccccc"
CAMPAIGN_COMMIT_V2 = "dddddddddddddddddddddddddddddddddddddddd"
ALPHA_COMMIT_V1 = "1212121212121212121212121212121212121212"
ALPHA_COMMIT_V2 = "1313131313131313131313131313131313131313"
BETA_COMMIT_V1 = "1414141414141414141414141414141414141414"
BETA_COMMIT_V2 = "1515151515151515151515151515151515151515"

SUPPORT_SHA_V1 = "10" * 32
SUPPORT_SHA_V2 = "20" * 32
CAMPAIGN_SHA_V1 = "30" * 32
CAMPAIGN_SHA_V2 = "40" * 32
ALPHA_SHA_V1 = "51" * 32
ALPHA_SHA_V2 = "52" * 32
BETA_SHA_V1 = "61" * 32
BETA_SHA_V2 = "62" * 32

PINNED_LEGACY_INDEX_SIZE = 11415
PINNED_LEGACY_INDEX_SHA256 = (
    "7e2f98a440f413b731561517c0bf87f18947b63f196f94a1a5ba43d2c8069eae"
)


def write_json(path: Path, payload: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=True)
        handle.write("\n")
    return path


def make_active_release(
    *,
    version: str,
    commit: str,
    sha256: str,
    repository: str = OFFICIAL_MODS_REPO,
    subdir: str | None = None,
    requires: list[str] | None = None,
    engine_min: str = "0.1.0",
) -> dict[str, object]:
    entry: dict[str, object] = {
        "version": version,
        "status": "active",
        "repository": repository,
        "commit": commit,
        "requires": [] if requires is None else list(requires),
        "engine_min": engine_min,
        "sha256": sha256,
    }
    if subdir is not None:
        entry["subdir"] = subdir
    return entry


def make_withdrawn_release(
    *,
    version: str,
    sha256: str,
    reason: str = "superseded-by-security-fix",
    superseded_by: str | None = None,
) -> dict[str, object]:
    withdrawal: dict[str, object] = {"reason": reason}
    if superseded_by is not None:
        withdrawal["superseded_by"] = superseded_by
    return {
        "version": version,
        "status": "withdrawn",
        "sha256": sha256,
        "withdrawal": withdrawal,
    }


def make_v2_mod_manifest(
    mod_id: str,
    *,
    name: str,
    releases: list[dict[str, object]],
    description: str | None = None,
) -> dict[str, object]:
    return {
        "schema_version": 2,
        "id": mod_id,
        "name": name,
        "description": description or f"Synthetic {name} module for offline binding tests.",
        "authors": ["Tideglass Maintainers"],
        "tags": ["synthetic", "tideglass"],
        "releases": releases,
    }


def make_member_pin(
    member_id: str,
    *,
    version: str,
    commit: str,
    sha256: str,
    repository: str = OFFICIAL_MODS_REPO,
    subdir: str | None = None,
) -> dict[str, object]:
    origin: dict[str, object] = {
        "repository": repository,
        "commit": commit,
    }
    if subdir is not None:
        origin["subdir"] = subdir
    return {
        "id": member_id,
        "version": version,
        "reviewed_origin": origin,
        "sha256": sha256,
    }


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
    origin: dict[str, object] = {
        "repository": repository,
        "commit": commit,
    }
    if subdir is not None:
        origin["subdir"] = subdir
    default_members = [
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
        "reviewed_origin": origin,
        "members": default_members if members is None else members,
        "presets": default_presets if presets is None else presets,
    }
    if extra_fields is not None:
        payload.update(extra_fields)
    return payload


def create_tideglass_workspace(
    root: Path,
    *,
    withdraw_support_v1: bool = False,
) -> dict[str, Path]:
    repo_dir = root / "candidate-repo"
    external_dir = root / "external"
    output_dir = root / "outputs"
    (repo_dir / "mods").mkdir(parents=True, exist_ok=True)
    external_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    support_releases = [
        (
            make_withdrawn_release(
                version="1.0.0",
                sha256=SUPPORT_SHA_V1,
                superseded_by="1.1.0",
            )
            if withdraw_support_v1
            else make_active_release(
                version="1.0.0",
                commit=SUPPORT_COMMIT_V1,
                subdir="mods/tideglass-support",
                sha256=SUPPORT_SHA_V1,
            )
        ),
        make_active_release(
            version="1.1.0",
            commit=SUPPORT_COMMIT_V2,
            subdir="mods/tideglass-support",
            sha256=SUPPORT_SHA_V2,
        ),
    ]
    campaign_releases = [
        make_active_release(
            version="1.0.0",
            commit=CAMPAIGN_COMMIT_V1,
            subdir="mods/tideglass-campaign",
            requires=["tideglass-support"],
            sha256=CAMPAIGN_SHA_V1,
        ),
        make_active_release(
            version="1.1.0",
            commit=CAMPAIGN_COMMIT_V2,
            subdir="mods/tideglass-campaign",
            requires=["tideglass-support"],
            sha256=CAMPAIGN_SHA_V2,
        ),
    ]

    write_json(
        repo_dir / "mods" / "tideglass-support.json",
        make_v2_mod_manifest(
            "tideglass-support",
            name="Tideglass Support",
            releases=support_releases,
        ),
    )
    write_json(
        repo_dir / "mods" / "tideglass-campaign.json",
        make_v2_mod_manifest(
            "tideglass-campaign",
            name="Tideglass",
            releases=campaign_releases,
        ),
    )

    mod_origins_path = write_json(
        external_dir / "mod-origins.json",
        {
            "tideglass-support": {
                "source_kind": "git",
                "repository": OFFICIAL_MODS_REPO,
                "subdir": "mods/tideglass-support",
            },
            "tideglass-campaign": {
                "source_kind": "git",
                "repository": OFFICIAL_MODS_REPO,
                "subdir": "mods/tideglass-campaign",
            },
        },
    )
    pack_origins_path = write_json(
        external_dir / "pack-origins.json",
        {"tideglass-pack": OFFICIAL_PACK_REPO},
    )
    packs_path = write_json(
        repo_dir / "candidate-packs.json",
        [make_tideglass_pack()],
    )
    pack_baseline_path = write_json(
        external_dir / "pack-baseline.json",
        {
            "approved_origins": {"tideglass-pack": OFFICIAL_PACK_REPO},
            "packs": [make_tideglass_pack()],
        },
    )
    return {
        "repo": repo_dir,
        "external": external_dir,
        "outputs": output_dir,
        "mod_origins": mod_origins_path,
        "pack_origins": pack_origins_path,
        "packs": packs_path,
        "pack_baseline": pack_baseline_path,
        "v1_out": output_dir / "index.json",
        "v2_out": output_dir / "index.v2.json",
        "pack_out": output_dir / "pack-advisory.json",
    }


def write_sentinels(paths: dict[str, Path]) -> dict[str, bytes]:
    sentinels = {
        "v1_out": b'{"sentinel":"v1"}\n',
        "v2_out": b'{"sentinel":"v2"}\n',
        "pack_out": b'{"sentinel":"pack"}\n',
    }
    for key, content in sentinels.items():
        paths[key].parent.mkdir(parents=True, exist_ok=True)
        paths[key].write_bytes(content)
    return sentinels


class PackCatalogBindingTests(unittest.TestCase):
    def test_positive_repeated_build_preserves_v1_v2_and_coexists_with_shared_display_name(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = create_tideglass_workspace(Path(tmp))
            baseline_v1 = paths["outputs"] / "no-pack-v1.json"
            baseline_v2 = paths["outputs"] / "no-pack-v2.json"

            no_pack_result = build_index(
                paths["repo"],
                baseline_v1,
                v2_output_path=baseline_v2,
                approved_origins_path=paths["mod_origins"],
            )
            self.assertTrue(
                no_pack_result.is_valid,
                [error.format_line() for error in no_pack_result.errors],
            )
            self.assertIsNone(no_pack_result.pack_advisory)

            first = build_index(
                paths["repo"],
                paths["v1_out"],
                v2_output_path=paths["v2_out"],
                approved_origins_path=paths["mod_origins"],
                packs_path=paths["packs"],
                pack_origins_path=paths["pack_origins"],
                pack_advisory_output_path=paths["pack_out"],
            )
            self.assertTrue(first.is_valid, [error.format_line() for error in first.errors])
            self.assertIsNotNone(first.pack_advisory)

            first_v1_bytes = paths["v1_out"].read_bytes()
            first_v2_bytes = paths["v2_out"].read_bytes()
            first_pack_bytes = paths["pack_out"].read_bytes()

            second = build_index(
                paths["repo"],
                paths["v1_out"],
                v2_output_path=paths["v2_out"],
                approved_origins_path=paths["mod_origins"],
                packs_path=paths["packs"],
                pack_origins_path=paths["pack_origins"],
                pack_advisory_output_path=paths["pack_out"],
            )
            self.assertTrue(second.is_valid, [error.format_line() for error in second.errors])

            self.assertEqual(paths["v1_out"].read_bytes(), first_v1_bytes)
            self.assertEqual(paths["v2_out"].read_bytes(), first_v2_bytes)
            self.assertEqual(paths["pack_out"].read_bytes(), first_pack_bytes)

            # v1 and v2 mod wire formats remain byte-for-byte identical without any pack entries
            self.assertEqual(first_v1_bytes, baseline_v1.read_bytes())
            self.assertEqual(first_v2_bytes, baseline_v2.read_bytes())

            v1_payload = json.loads(first_v1_bytes.decode("utf-8"))
            v2_payload = json.loads(first_v2_bytes.decode("utf-8"))
            self.assertNotIn("packs", v1_payload)
            self.assertNotIn("packs", v2_payload)
            self.assertEqual(
                [mod["id"] for mod in v1_payload["mods"]],
                ["tideglass-campaign", "tideglass-support"],
            )
            self.assertEqual(
                [mod["id"] for mod in v2_payload["mods"]],
                ["tideglass-campaign", "tideglass-support"],
            )

            advisory_payload = json.loads(first_pack_bytes.decode("utf-8"))
            self.assertEqual(advisory_payload["format"], ADVISORY_FORMAT)
            self.assertEqual(advisory_payload["format_version"], ADVISORY_FORMAT_VERSION)
            self.assertIs(advisory_payload["provisional"], True)

            campaign_entries = [
                mod for mod in advisory_payload["mods"] if mod["id"] == "tideglass-campaign"
            ]
            self.assertEqual(len(campaign_entries), 2)
            self.assertEqual(campaign_entries[0]["kind"], ENTITY_KIND_MOD)
            self.assertEqual(campaign_entries[0]["name"], "Tideglass")

            self.assertEqual(len(advisory_payload["packs"]), 1)
            pack_entry = advisory_payload["packs"][0]
            self.assertEqual(pack_entry["kind"], ENTITY_KIND_PACK)
            self.assertEqual(pack_entry["id"], "tideglass-pack")
            self.assertEqual(pack_entry["name"], "Tideglass")
            self.assertEqual(
                pack_entry["reviewed_origin"]["repository"],
                OFFICIAL_PACK_REPO,
            )
            self.assertEqual(
                [member["id"] for member in pack_entry["members"]],
                ["tideglass-campaign", "tideglass-support"],
            )

    def test_legacy_isolated_three_script_v1_flow_requires_no_extra_imports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            isolated = Path(tmp) / "isolated-hub"
            (isolated / "scripts").mkdir(parents=True)
            for script_name in ("validate_hub.py", "build_index.py", "verify_source.py"):
                shutil.copy2(
                    REPO_ROOT / "scripts" / script_name,
                    isolated / "scripts" / script_name,
                )
            shutil.copytree(REPO_ROOT / "mods", isolated / "mods")
            built_v1 = isolated / "dist" / "index.json"

            validate_proc = subprocess.run(
                [sys.executable, str(isolated / "scripts" / "validate_hub.py"), "--repo-root", str(isolated)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(validate_proc.returncode, 0, validate_proc.stderr)

            build_proc = subprocess.run(
                [
                    sys.executable,
                    str(isolated / "scripts" / "build_index.py"),
                    "--repo-root",
                    str(isolated),
                    "--output",
                    str(built_v1),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(build_proc.returncode, 0, build_proc.stderr)
            built_bytes = built_v1.read_bytes()
            self.assertEqual(len(built_bytes), PINNED_LEGACY_INDEX_SIZE)
            self.assertEqual(
                hashlib.sha256(built_bytes).hexdigest(),
                PINNED_LEGACY_INDEX_SHA256,
            )

    def test_accepted_pack_baseline_immutability_and_new_version_coexistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = create_tideglass_workspace(Path(tmp))

            # Unchanged accepted 1.0.0 passes with external baseline alone (authorizing tideglass-pack)
            unchanged = build_index(
                paths["repo"],
                paths["v1_out"],
                v2_output_path=paths["v2_out"],
                approved_origins_path=paths["mod_origins"],
                packs_path=paths["packs"],
                pack_baseline_path=paths["pack_baseline"],
                pack_advisory_output_path=paths["pack_out"],
            )
            self.assertTrue(unchanged.is_valid, [error.format_line() for error in unchanged.errors])

            # Adding 1.1.0 from same approved origin keeps accepted 1.0.0 intact
            next_pack = make_tideglass_pack(
                version="1.1.0",
                commit=PACK_COMMIT_V2,
                members=[
                    make_member_pin(
                        "tideglass-campaign",
                        version="1.1.0",
                        commit=CAMPAIGN_COMMIT_V2,
                        subdir="mods/tideglass-campaign",
                        sha256=CAMPAIGN_SHA_V2,
                    ),
                    make_member_pin(
                        "tideglass-support",
                        version="1.1.0",
                        commit=SUPPORT_COMMIT_V2,
                        subdir="mods/tideglass-support",
                        sha256=SUPPORT_SHA_V2,
                    ),
                ],
            )
            write_json(paths["packs"], [next_pack])
            upgraded = build_index(
                paths["repo"],
                paths["v1_out"],
                v2_output_path=paths["v2_out"],
                approved_origins_path=paths["mod_origins"],
                packs_path=paths["packs"],
                pack_baseline_path=paths["pack_baseline"],
                pack_advisory_output_path=paths["pack_out"],
            )
            self.assertTrue(upgraded.is_valid, [error.format_line() for error in upgraded.errors])
            advisory = json.loads(paths["pack_out"].read_text(encoding="utf-8"))
            self.assertEqual(
                [(pack["id"], pack["version"]) for pack in advisory["packs"]],
                [("tideglass-pack", "1.0.0"), ("tideglass-pack", "1.1.0")],
            )

            # Every individual mutation under accepted 1.0.0 is rejected and leaves outputs untouched
            mutations: list[tuple[str, dict[str, object], str]] = [
                (
                    "member_order",
                    make_tideglass_pack(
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
                        ]
                    ),
                    "baseline_member_order_changed",
                ),
                (
                    "member_version",
                    make_tideglass_pack(
                        members=[
                            make_member_pin(
                                "tideglass-campaign",
                                version="1.1.0",
                                commit=CAMPAIGN_COMMIT_V2,
                                subdir="mods/tideglass-campaign",
                                sha256=CAMPAIGN_SHA_V2,
                            ),
                            make_member_pin(
                                "tideglass-support",
                                version="1.0.0",
                                commit=SUPPORT_COMMIT_V1,
                                subdir="mods/tideglass-support",
                                sha256=SUPPORT_SHA_V1,
                            ),
                        ]
                    ),
                    "baseline_member_version_changed",
                ),
                (
                    "member_digest",
                    make_tideglass_pack(
                        members=[
                            make_member_pin(
                                "tideglass-campaign",
                                version="1.0.0",
                                commit=CAMPAIGN_COMMIT_V1,
                                subdir="mods/tideglass-campaign",
                                sha256="99" * 32,
                            ),
                            make_member_pin(
                                "tideglass-support",
                                version="1.0.0",
                                commit=SUPPORT_COMMIT_V1,
                                subdir="mods/tideglass-support",
                                sha256=SUPPORT_SHA_V1,
                            ),
                        ]
                    ),
                    "baseline_member_digest_changed",
                ),
                (
                    "pack_origin_commit",
                    make_tideglass_pack(commit=PACK_COMMIT_ALT),
                    "baseline_pack_origin_changed",
                ),
                (
                    "preset_value",
                    make_tideglass_pack(
                        presets={
                            "difficulty": "hard",
                            "level_cap": 50,
                            "modern_split": True,
                        }
                    ),
                    "baseline_preset_changed",
                ),
                (
                    "preset_bool_vs_int",
                    make_tideglass_pack(
                        presets={
                            "difficulty": "standard",
                            "level_cap": 50,
                            "modern_split": 1,
                        }
                    ),
                    "baseline_preset_changed",
                ),
                (
                    "competing_pack_repo",
                    make_tideglass_pack(repository=COMPETING_REPO),
                    "competing_origin",
                ),
            ]

            for label, mutated_pack, expected_code in mutations:
                with self.subTest(mutation=label):
                    sentinels = write_sentinels(paths)
                    write_json(paths["packs"], [mutated_pack])
                    result = build_index(
                        paths["repo"],
                        paths["v1_out"],
                        v2_output_path=paths["v2_out"],
                        approved_origins_path=paths["mod_origins"],
                        packs_path=paths["packs"],
                        pack_baseline_path=paths["pack_baseline"],
                        pack_advisory_output_path=paths["pack_out"],
                    )
                    self.assertFalse(result.is_valid)
                    self.assertIsNone(result.pack_advisory)
                    self.assertIn(expected_code, {error.code for error in result.errors})
                    for key, expected_bytes in sentinels.items():
                        self.assertEqual(paths[key].read_bytes(), expected_bytes)

    def test_refuses_missing_external_authority_borrowed_authority_and_self_claims(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = create_tideglass_workspace(Path(tmp))
            sentinels = write_sentinels(paths)

            # No external pack origins and no external pack baseline -> fail closed
            no_auth = build_index(
                paths["repo"],
                paths["v1_out"],
                v2_output_path=paths["v2_out"],
                approved_origins_path=paths["mod_origins"],
                packs_path=paths["packs"],
                pack_advisory_output_path=paths["pack_out"],
            )
            self.assertFalse(no_auth.is_valid)
            self.assertIn("missing_pack_origins", {error.code for error in no_auth.errors})
            for key, expected_bytes in sentinels.items():
                self.assertEqual(paths[key].read_bytes(), expected_bytes)

            # Unauthorized new pack id when only tideglass-pack is in external baseline
            rogue_pack = make_tideglass_pack(
                pack_id="tideglass-rogue",
                repository=COMPETING_REPO,
            )
            write_json(paths["packs"], [rogue_pack])
            unreviewed = build_index(
                paths["repo"],
                paths["v1_out"],
                v2_output_path=paths["v2_out"],
                approved_origins_path=paths["mod_origins"],
                packs_path=paths["packs"],
                pack_baseline_path=paths["pack_baseline"],
                pack_advisory_output_path=paths["pack_out"],
            )
            self.assertFalse(unreviewed.is_valid)
            self.assertIn("unreviewed_origin", {error.code for error in unreviewed.errors})

            # Member redirect to competing origin
            redirect_pack = make_tideglass_pack(
                members=[
                    make_member_pin(
                        "tideglass-campaign",
                        version="1.0.0",
                        repository=COMPETING_REPO,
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
            write_json(paths["packs"], [redirect_pack])
            redirect_result = build_index(
                paths["repo"],
                paths["v1_out"],
                v2_output_path=paths["v2_out"],
                approved_origins_path=paths["mod_origins"],
                packs_path=paths["packs"],
                pack_origins_path=paths["pack_origins"],
                pack_advisory_output_path=paths["pack_out"],
            )
            self.assertFalse(redirect_result.is_valid)
            self.assertIn("competing_origin", {error.code for error in redirect_result.errors})

            # Candidate self-claimed trust & nested choice rejected
            self_claim_pack = make_tideglass_pack(
                extra_fields={"official": True, "choices": ["tideglass-support"]}
            )
            write_json(paths["packs"], [self_claim_pack])
            self_claim_result = validate_repository(
                paths["repo"],
                approved_origins_path=paths["mod_origins"],
                packs_path=paths["packs"],
                pack_origins_path=paths["pack_origins"],
            )
            self.assertFalse(self_claim_result.is_valid)
            codes = {error.code for error in self_claim_result.errors}
            self.assertIn("self_claimed_authority", codes)
            self.assertIn("nested_choice_forbidden", codes)

            # Pack reusing mod identity rejected
            colliding_pack = make_tideglass_pack(pack_id="tideglass-campaign")
            write_json(paths["packs"], [colliding_pack])
            write_json(
                paths["pack_origins"],
                {"tideglass-campaign": OFFICIAL_PACK_REPO},
            )
            collision_result = validate_repository(
                paths["repo"],
                approved_origins_path=paths["mod_origins"],
                packs_path=paths["packs"],
                pack_origins_path=paths["pack_origins"],
            )
            self.assertFalse(collision_result.is_valid)
            self.assertIn("identity_collision", {error.code for error in collision_result.errors})

            for key, expected_bytes in sentinels.items():
                self.assertEqual(paths[key].read_bytes(), expected_bytes)

    def test_rejects_shadow_mod_list_and_requires_validated_mod_origins(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = create_tideglass_workspace(Path(tmp))
            sentinels = write_sentinels(paths)

            # Shadow mod list at top level of --packs is forbidden
            write_json(
                paths["packs"],
                {
                    "mods": [
                        {
                            "id": "shadow-mod",
                            "version": "1.0.0",
                            "name": "Shadow",
                            "reviewed_origin": {
                                "repository": COMPETING_REPO,
                                "commit": SUPPORT_COMMIT_V1,
                            },
                            "sha256": SUPPORT_SHA_V1,
                        }
                    ],
                    "packs": [make_tideglass_pack()],
                },
            )
            shadow_result = build_index(
                paths["repo"],
                paths["v1_out"],
                v2_output_path=paths["v2_out"],
                approved_origins_path=paths["mod_origins"],
                packs_path=paths["packs"],
                pack_origins_path=paths["pack_origins"],
                pack_advisory_output_path=paths["pack_out"],
            )
            self.assertFalse(shadow_result.is_valid)
            self.assertIn("shadow_mods_forbidden", {error.code for error in shadow_result.errors})

            # Valid pack candidate still fails when mod origins are unvalidated
            write_json(paths["packs"], [make_tideglass_pack()])
            unvalidated_mods = build_index(
                paths["repo"],
                paths["v1_out"],
                v2_output_path=paths["v2_out"],
                packs_path=paths["packs"],
                pack_origins_path=paths["pack_origins"],
                pack_advisory_output_path=paths["pack_out"],
            )
            self.assertFalse(unvalidated_mods.is_valid)
            self.assertIn(
                "missing_approved_origins",
                {error.code for error in unvalidated_mods.errors},
            )
            self.assertIsNone(unvalidated_mods.pack_advisory)

            for key, expected_bytes in sentinels.items():
                self.assertEqual(paths[key].read_bytes(), expected_bytes)

    def test_rejects_withdrawn_and_incompatible_pack_members_before_writes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # First build an external mod v2 baseline with support 1.0.0 active
            initial_paths = create_tideglass_workspace(root / "initial", withdraw_support_v1=False)
            mod_baseline = root / "external-mod-baseline.v2.json"
            init_res = build_index(
                initial_paths["repo"],
                initial_paths["v1_out"],
                v2_output_path=mod_baseline,
                approved_origins_path=initial_paths["mod_origins"],
            )
            self.assertTrue(init_res.is_valid, [error.format_line() for error in init_res.errors])

            # Now withdraw tideglass-support@1.0.0 (authorized) in candidate repo
            paths = create_tideglass_workspace(root / "withdrawn", withdraw_support_v1=True)
            sentinels = write_sentinels(paths)

            # Candidate pack pinning withdrawn tideglass-support@1.0.0 must fail
            withdrawn_candidate = build_index(
                paths["repo"],
                paths["v1_out"],
                v2_output_path=paths["v2_out"],
                baseline_path=mod_baseline,
                allowed_withdrawals=("tideglass-support@1.0.0",),
                approved_origins_path=paths["mod_origins"],
                packs_path=paths["packs"],
                pack_origins_path=paths["pack_origins"],
                pack_advisory_output_path=paths["pack_out"],
            )
            self.assertFalse(withdrawn_candidate.is_valid)
            self.assertIn(
                "withdrawn_pack_member",
                {error.code for error in withdrawn_candidate.errors},
            )

            # Even if candidate submits 1.1.0 with active members, an accepted baseline pack
            # whose pinned member is now withdrawn must fail closed rather than emit it
            pack_v1_1 = make_tideglass_pack(
                version="1.1.0",
                commit=PACK_COMMIT_V2,
                members=[
                    make_member_pin(
                        "tideglass-campaign",
                        version="1.1.0",
                        commit=CAMPAIGN_COMMIT_V2,
                        subdir="mods/tideglass-campaign",
                        sha256=CAMPAIGN_SHA_V2,
                    ),
                    make_member_pin(
                        "tideglass-support",
                        version="1.1.0",
                        commit=SUPPORT_COMMIT_V2,
                        subdir="mods/tideglass-support",
                        sha256=SUPPORT_SHA_V2,
                    ),
                ],
            )
            write_json(paths["packs"], [pack_v1_1])
            withdrawn_baseline_pack = build_index(
                paths["repo"],
                paths["v1_out"],
                v2_output_path=paths["v2_out"],
                baseline_path=mod_baseline,
                allowed_withdrawals=("tideglass-support@1.0.0",),
                approved_origins_path=paths["mod_origins"],
                packs_path=paths["packs"],
                pack_baseline_path=paths["pack_baseline"],
                pack_origins_path=paths["pack_origins"],
                pack_advisory_output_path=paths["pack_out"],
            )
            self.assertFalse(withdrawn_baseline_pack.is_valid)
            self.assertIn(
                "withdrawn_pack_member",
                {error.code for error in withdrawn_baseline_pack.errors},
            )

            # Missing required dependency in flat pack member pins -> incompatible
            incomplete_pack = make_tideglass_pack(
                version="1.1.0",
                commit=PACK_COMMIT_V2,
                members=[
                    make_member_pin(
                        "tideglass-campaign",
                        version="1.1.0",
                        commit=CAMPAIGN_COMMIT_V2,
                        subdir="mods/tideglass-campaign",
                        sha256=CAMPAIGN_SHA_V2,
                    ),
                ],
            )
            write_json(paths["packs"], [incomplete_pack])
            incomplete_res = build_index(
                paths["repo"],
                paths["v1_out"],
                v2_output_path=paths["v2_out"],
                baseline_path=mod_baseline,
                allowed_withdrawals=("tideglass-support@1.0.0",),
                approved_origins_path=paths["mod_origins"],
                packs_path=paths["packs"],
                pack_origins_path=paths["pack_origins"],
                pack_advisory_output_path=paths["pack_out"],
            )
            self.assertFalse(incomplete_res.is_valid)
            self.assertIn(
                "incompatible_pack_members",
                {error.code for error in incomplete_res.errors},
            )

            for key, expected_bytes in sentinels.items():
                self.assertEqual(paths[key].read_bytes(), expected_bytes)

    def test_rejects_cyclic_pinned_member_closure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            external = root / "external"
            (repo / "mods").mkdir(parents=True)
            external.mkdir(parents=True)

            write_json(
                repo / "mods" / "tideglass-alpha.json",
                make_v2_mod_manifest(
                    "tideglass-alpha",
                    name="Tideglass Alpha",
                    releases=[
                        make_active_release(
                            version="1.0.0",
                            commit=ALPHA_COMMIT_V1,
                            subdir="mods/alpha",
                            sha256=ALPHA_SHA_V1,
                        ),
                        make_active_release(
                            version="2.0.0",
                            commit=ALPHA_COMMIT_V2,
                            subdir="mods/alpha",
                            requires=["tideglass-beta"],
                            sha256=ALPHA_SHA_V2,
                        ),
                    ],
                ),
            )
            write_json(
                repo / "mods" / "tideglass-beta.json",
                make_v2_mod_manifest(
                    "tideglass-beta",
                    name="Tideglass Beta",
                    releases=[
                        make_active_release(
                            version="1.0.0",
                            commit=BETA_COMMIT_V1,
                            subdir="mods/beta",
                            sha256=BETA_SHA_V1,
                        ),
                        make_active_release(
                            version="2.0.0",
                            commit=BETA_COMMIT_V2,
                            subdir="mods/beta",
                            requires=["tideglass-alpha"],
                            sha256=BETA_SHA_V2,
                        ),
                    ],
                ),
            )
            mod_origins = write_json(
                external / "mod-origins.json",
                {
                    "tideglass-alpha": {
                        "source_kind": "git",
                        "repository": OFFICIAL_MODS_REPO,
                        "subdir": "mods/alpha",
                    },
                    "tideglass-beta": {
                        "source_kind": "git",
                        "repository": OFFICIAL_MODS_REPO,
                        "subdir": "mods/beta",
                    },
                },
            )
            pack_origins = write_json(
                external / "pack-origins.json",
                {"tideglass-cycle-pack": OFFICIAL_PACK_REPO},
            )
            packs_path = write_json(
                repo / "packs.json",
                [
                    make_tideglass_pack(
                        pack_id="tideglass-cycle-pack",
                        name="Tideglass Cycle",
                        members=[
                            make_member_pin(
                                "tideglass-alpha",
                                version="2.0.0",
                                commit=ALPHA_COMMIT_V2,
                                subdir="mods/alpha",
                                sha256=ALPHA_SHA_V2,
                            ),
                            make_member_pin(
                                "tideglass-beta",
                                version="2.0.0",
                                commit=BETA_COMMIT_V2,
                                subdir="mods/beta",
                                sha256=BETA_SHA_V2,
                            ),
                        ],
                    )
                ],
            )
            result = validate_repository(
                repo,
                approved_origins_path=mod_origins,
                packs_path=packs_path,
                pack_origins_path=pack_origins,
            )
            self.assertFalse(result.is_valid)
            self.assertIn(
                "pack_member_dependency_cycle",
                {error.code for error in result.errors},
            )

    def test_rejects_path_boundary_violations_and_aliasing_before_writes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = create_tideglass_workspace(Path(tmp))
            sentinels = write_sentinels(paths)

            # External pack baseline inside candidate repo
            inside_baseline = write_json(
                paths["repo"] / "inside-pack-baseline.json",
                json.loads(paths["pack_baseline"].read_text(encoding="utf-8")),
            )
            res_inside_base = build_index(
                paths["repo"],
                paths["v1_out"],
                v2_output_path=paths["v2_out"],
                approved_origins_path=paths["mod_origins"],
                packs_path=paths["packs"],
                pack_baseline_path=inside_baseline,
                pack_advisory_output_path=paths["pack_out"],
            )
            self.assertFalse(res_inside_base.is_valid)
            self.assertIn(
                "pack_baseline_inside_candidate",
                {error.code for error in res_inside_base.errors},
            )

            # External pack origins inside candidate repo
            inside_origins = write_json(
                paths["repo"] / "inside-pack-origins.json",
                {"tideglass-pack": OFFICIAL_PACK_REPO},
            )
            res_inside_orig = build_index(
                paths["repo"],
                paths["v1_out"],
                v2_output_path=paths["v2_out"],
                approved_origins_path=paths["mod_origins"],
                packs_path=paths["packs"],
                pack_origins_path=inside_origins,
                pack_advisory_output_path=paths["pack_out"],
            )
            self.assertFalse(res_inside_orig.is_valid)
            self.assertIn(
                "pack_origins_inside_candidate",
                {error.code for error in res_inside_orig.errors},
            )

            # pack_advisory_output aliasing v1 or v2 output
            res_alias_v1 = build_index(
                paths["repo"],
                paths["v1_out"],
                v2_output_path=paths["v2_out"],
                approved_origins_path=paths["mod_origins"],
                packs_path=paths["packs"],
                pack_origins_path=paths["pack_origins"],
                pack_advisory_output_path=paths["v1_out"],
            )
            self.assertFalse(res_alias_v1.is_valid)
            self.assertIn("pack_output_matches_v1", {error.code for error in res_alias_v1.errors})

            res_alias_v2 = build_index(
                paths["repo"],
                paths["v1_out"],
                v2_output_path=paths["v2_out"],
                approved_origins_path=paths["mod_origins"],
                packs_path=paths["packs"],
                pack_origins_path=paths["pack_origins"],
                pack_advisory_output_path=paths["v2_out"],
            )
            self.assertFalse(res_alias_v2.is_valid)
            self.assertIn("pack_output_matches_v2", {error.code for error in res_alias_v2.errors})

            # pack_advisory_output inside mods/
            disguised_pack_out = paths["repo"] / "mods" / "tideglass-pack.json"
            res_inside_mods = build_index(
                paths["repo"],
                paths["v1_out"],
                v2_output_path=paths["v2_out"],
                approved_origins_path=paths["mod_origins"],
                packs_path=paths["packs"],
                pack_origins_path=paths["pack_origins"],
                pack_advisory_output_path=disguised_pack_out,
            )
            self.assertFalse(res_inside_mods.is_valid)
            self.assertIn(
                "pack_output_inside_mods_dir",
                {error.code for error in res_inside_mods.errors},
            )
            self.assertFalse(disguised_pack_out.exists())

            # pack_advisory_output without --packs
            res_missing_packs = build_index(
                paths["repo"],
                paths["v1_out"],
                v2_output_path=paths["v2_out"],
                approved_origins_path=paths["mod_origins"],
                pack_advisory_output_path=paths["pack_out"],
            )
            self.assertFalse(res_missing_packs.is_valid)
            self.assertIn(
                "missing_pack_candidates",
                {error.code for error in res_missing_packs.errors},
            )

            # POSIX symlink & hardlink aliasing checks
            if os.name == "posix":
                symlink_pack_out = paths["outputs"] / "pack-symlink.json"
                symlink_pack_out.symlink_to(paths["v1_out"])
                res_symlink_alias = build_index(
                    paths["repo"],
                    paths["v1_out"],
                    v2_output_path=paths["v2_out"],
                    approved_origins_path=paths["mod_origins"],
                    packs_path=paths["packs"],
                    pack_origins_path=paths["pack_origins"],
                    pack_advisory_output_path=symlink_pack_out,
                )
                self.assertFalse(res_symlink_alias.is_valid)
                self.assertIn(
                    "pack_output_matches_v1",
                    {error.code for error in res_symlink_alias.errors},
                )

                hardlink_out = paths["outputs"] / "hardlink-to-baseline.json"
                os.link(paths["pack_baseline"], hardlink_out)
                baseline_before = paths["pack_baseline"].read_bytes()
                res_hardlink_input = build_index(
                    paths["repo"],
                    paths["v1_out"],
                    v2_output_path=paths["v2_out"],
                    approved_origins_path=paths["mod_origins"],
                    packs_path=paths["packs"],
                    pack_baseline_path=paths["pack_baseline"],
                    pack_advisory_output_path=hardlink_out,
                )
                self.assertFalse(res_hardlink_input.is_valid)
                self.assertIn(
                    "output_aliases_input",
                    {error.code for error in res_hardlink_input.errors},
                )
                self.assertEqual(paths["pack_baseline"].read_bytes(), baseline_before)

                symlink_baseline = paths["external"] / "symlink-into-repo.json"
                symlink_baseline.symlink_to(inside_baseline)
                res_symlink_boundary = validate_repository(
                    paths["repo"],
                    approved_origins_path=paths["mod_origins"],
                    packs_path=paths["packs"],
                    pack_baseline_path=symlink_baseline,
                )
                self.assertFalse(res_symlink_boundary.is_valid)
                self.assertIn(
                    "pack_baseline_inside_candidate",
                    {error.code for error in res_symlink_boundary.errors},
                )

            for key, expected_bytes in sentinels.items():
                self.assertEqual(paths[key].read_bytes(), expected_bytes)

    def test_cli_validate_and_build_pack_opt_in_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = create_tideglass_workspace(Path(tmp))

            stdout_buf = io.StringIO()
            stderr_buf = io.StringIO()
            with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
                val_rc = validate_hub_main(
                    [
                        "--repo-root",
                        str(paths["repo"]),
                        "--approved-origins",
                        str(paths["mod_origins"]),
                        "--packs",
                        str(paths["packs"]),
                        "--pack-baseline",
                        str(paths["pack_baseline"]),
                        "--pack-origins",
                        str(paths["pack_origins"]),
                    ]
                )
            self.assertEqual(val_rc, 0, stderr_buf.getvalue())

            stdout_buf = io.StringIO()
            stderr_buf = io.StringIO()
            with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
                build_rc = build_index_main(
                    [
                        "--repo-root",
                        str(paths["repo"]),
                        "--output",
                        str(paths["v1_out"]),
                        "--v2-output",
                        str(paths["v2_out"]),
                        "--approved-origins",
                        str(paths["mod_origins"]),
                        "--packs",
                        str(paths["packs"]),
                        "--pack-baseline",
                        str(paths["pack_baseline"]),
                        "--pack-origins",
                        str(paths["pack_origins"]),
                        "--pack-advisory-output",
                        str(paths["pack_out"]),
                    ]
                )
            self.assertEqual(build_rc, 0, stderr_buf.getvalue())
            self.assertTrue(paths["v1_out"].is_file())
            self.assertTrue(paths["v2_out"].is_file())
            self.assertTrue(paths["pack_out"].is_file())

            # Negative CLI run fails non-zero and leaves existing outputs untouched
            before_v1 = paths["v1_out"].read_bytes()
            before_v2 = paths["v2_out"].read_bytes()
            before_pack = paths["pack_out"].read_bytes()
            write_json(paths["packs"], [make_tideglass_pack(commit=PACK_COMMIT_ALT)])

            stdout_buf = io.StringIO()
            stderr_buf = io.StringIO()
            with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
                bad_rc = build_index_main(
                    [
                        "--repo-root",
                        str(paths["repo"]),
                        "--output",
                        str(paths["v1_out"]),
                        "--v2-output",
                        str(paths["v2_out"]),
                        "--approved-origins",
                        str(paths["mod_origins"]),
                        "--packs",
                        str(paths["packs"]),
                        "--pack-baseline",
                        str(paths["pack_baseline"]),
                        "--pack-origins",
                        str(paths["pack_origins"]),
                        "--pack-advisory-output",
                        str(paths["pack_out"]),
                    ]
                )
            self.assertEqual(bad_rc, 1)
            self.assertIn("baseline_pack_origin_changed", stderr_buf.getvalue())
            self.assertEqual(paths["v1_out"].read_bytes(), before_v1)
            self.assertEqual(paths["v2_out"].read_bytes(), before_v2)
            self.assertEqual(paths["pack_out"].read_bytes(), before_pack)

    def test_rejects_member_pin_drift_against_validated_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = create_tideglass_workspace(Path(tmp))
            drift_cases: list[tuple[str, dict[str, object], str]] = [
                (
                    "wrong_commit",
                    make_tideglass_pack(
                        members=[
                            make_member_pin(
                                "tideglass-campaign",
                                version="1.0.0",
                                commit=CAMPAIGN_COMMIT_V2,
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
                    ),
                    "member_origin_mismatch",
                ),
                (
                    "wrong_subdir",
                    make_tideglass_pack(
                        members=[
                            make_member_pin(
                                "tideglass-campaign",
                                version="1.0.0",
                                commit=CAMPAIGN_COMMIT_V1,
                                subdir="mods/wrong-dir",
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
                    ),
                    "member_origin_mismatch",
                ),
                (
                    "wrong_sha256",
                    make_tideglass_pack(
                        members=[
                            make_member_pin(
                                "tideglass-campaign",
                                version="1.0.0",
                                commit=CAMPAIGN_COMMIT_V1,
                                subdir="mods/tideglass-campaign",
                                sha256="ab" * 32,
                            ),
                            make_member_pin(
                                "tideglass-support",
                                version="1.0.0",
                                commit=SUPPORT_COMMIT_V1,
                                subdir="mods/tideglass-support",
                                sha256=SUPPORT_SHA_V1,
                            ),
                        ]
                    ),
                    "member_digest_mismatch",
                ),
                (
                    "unknown_version",
                    make_tideglass_pack(
                        members=[
                            make_member_pin(
                                "tideglass-campaign",
                                version="9.9.9",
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
                    ),
                    "unknown_member_version",
                ),
            ]
            for label, bad_pack, expected_code in drift_cases:
                with self.subTest(drift=label):
                    sentinels = write_sentinels(paths)
                    write_json(paths["packs"], [bad_pack])
                    result = build_index(
                        paths["repo"],
                        paths["v1_out"],
                        v2_output_path=paths["v2_out"],
                        approved_origins_path=paths["mod_origins"],
                        packs_path=paths["packs"],
                        pack_origins_path=paths["pack_origins"],
                        pack_advisory_output_path=paths["pack_out"],
                    )
                    self.assertFalse(result.is_valid)
                    self.assertIn(expected_code, {error.code for error in result.errors})
                    for key, expected_bytes in sentinels.items():
                        self.assertEqual(paths[key].read_bytes(), expected_bytes)

    def test_rejects_pack_input_cross_aliasing_and_duplicate_json_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = create_tideglass_workspace(Path(tmp))
            sentinels = write_sentinels(paths)

            # Candidate packs file placed inside mods/ is rejected
            packs_in_mods = write_json(
                paths["repo"] / "mods" / "packs-candidate.json",
                [make_tideglass_pack()],
            )
            res_in_mods = build_index(
                paths["repo"],
                paths["v1_out"],
                approved_origins_path=paths["mod_origins"],
                packs_path=packs_in_mods,
                pack_origins_path=paths["pack_origins"],
                pack_advisory_output_path=paths["pack_out"],
            )
            self.assertFalse(res_in_mods.is_valid)
            self.assertIn("packs_inside_mods_dir", {error.code for error in res_in_mods.errors})
            packs_in_mods.unlink()

            # External pack origins aliasing external pack baseline
            res_orig_base = validate_repository(
                paths["repo"],
                approved_origins_path=paths["mod_origins"],
                packs_path=paths["packs"],
                pack_baseline_path=paths["pack_baseline"],
                pack_origins_path=paths["pack_baseline"],
            )
            self.assertFalse(res_orig_base.is_valid)
            self.assertIn(
                "pack_origins_aliases_baseline",
                {error.code for error in res_orig_base.errors},
            )

            # External pack baseline aliasing candidate packs outside repo
            external_packs = write_json(
                paths["external"] / "external-candidate-packs.json",
                [make_tideglass_pack()],
            )
            res_base_cand = validate_repository(
                paths["repo"],
                approved_origins_path=paths["mod_origins"],
                packs_path=external_packs,
                pack_baseline_path=external_packs,
            )
            self.assertFalse(res_base_cand.is_valid)
            self.assertIn(
                "pack_baseline_aliases_candidate",
                {error.code for error in res_base_cand.errors},
            )

            # Duplicate JSON keys in candidate packs fail strict parsing
            paths["packs"].write_text(
                '[{"kind":"pack","id":"tideglass-pack","id":"tideglass-pack"}]\n',
                encoding="utf-8",
            )
            res_dup = build_index(
                paths["repo"],
                paths["v1_out"],
                approved_origins_path=paths["mod_origins"],
                packs_path=paths["packs"],
                pack_origins_path=paths["pack_origins"],
                pack_advisory_output_path=paths["pack_out"],
            )
            self.assertFalse(res_dup.is_valid)
            self.assertIn("invalid_pack_candidates", {error.code for error in res_dup.errors})

            for key, expected_bytes in sentinels.items():
                self.assertEqual(paths[key].read_bytes(), expected_bytes)

    def test_v1_schema_mods_with_external_baseline_and_pack_opt_in_keeps_v1_byte_identical(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "v1-repo"
            external = root / "external"
            outputs = root / "outputs"
            (repo / "mods").mkdir(parents=True)
            external.mkdir(parents=True)
            outputs.mkdir(parents=True)

            write_json(
                repo / "mods" / "tideglass-support.json",
                {
                    "schema_version": 1,
                    "id": "tideglass-support",
                    "name": "Tideglass Support",
                    "description": "Synthetic Tideglass v1 support module.",
                    "version": "1.0.0",
                    "authors": ["Tideglass Maintainers"],
                    "repository": OFFICIAL_MODS_REPO,
                    "commit": SUPPORT_COMMIT_V1,
                    "subdir": "mods/tideglass-support",
                    "requires": [],
                    "engine_min": "0.1.0",
                    "tags": ["synthetic"],
                    "sha256": SUPPORT_SHA_V1,
                },
            )
            write_json(
                repo / "mods" / "tideglass-campaign.json",
                {
                    "schema_version": 1,
                    "id": "tideglass-campaign",
                    "name": "Tideglass",
                    "description": "Synthetic Tideglass v1 campaign module.",
                    "version": "1.0.0",
                    "authors": ["Tideglass Maintainers"],
                    "repository": OFFICIAL_MODS_REPO,
                    "commit": CAMPAIGN_COMMIT_V1,
                    "subdir": "mods/tideglass-campaign",
                    "requires": ["tideglass-support"],
                    "engine_min": "0.1.0",
                    "tags": ["synthetic"],
                    "sha256": CAMPAIGN_SHA_V1,
                },
            )

            # Build plain v1 baseline first (no pack opt-in)
            external_v1_baseline = external / "accepted-v1.json"
            plain_v1 = build_index(repo, external_v1_baseline)
            self.assertTrue(plain_v1.is_valid, [error.format_line() for error in plain_v1.errors])
            plain_bytes = external_v1_baseline.read_bytes()

            packs_path = write_json(repo / "packs.json", [make_tideglass_pack()])
            pack_origins = write_json(
                external / "pack-origins.json",
                {"tideglass-pack": OFFICIAL_PACK_REPO},
            )
            v1_out = outputs / "index.json"
            pack_out = outputs / "pack-advisory.json"

            with_pack = build_index(
                repo,
                v1_out,
                baseline_path=external_v1_baseline,
                approved_origins={
                    name: {"source_kind": "git", "repository": OFFICIAL_MODS_REPO, "subdir": f"mods/{name}"}
                    for name in ("tideglass-campaign", "tideglass-support")
                },
                packs_path=packs_path,
                pack_origins_path=pack_origins,
                pack_advisory_output_path=pack_out,
            )
            self.assertTrue(with_pack.is_valid, [error.format_line() for error in with_pack.errors])
            self.assertEqual(v1_out.read_bytes(), plain_bytes)
            advisory = json.loads(pack_out.read_text(encoding="utf-8"))
            self.assertEqual(advisory["packs"][0]["id"], "tideglass-pack")
            self.assertEqual(advisory["packs"][0]["name"], "Tideglass")


if __name__ == "__main__":
    unittest.main()
