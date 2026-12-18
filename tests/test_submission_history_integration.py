from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from scripts.build_index import build_index, main as build_index_main
from scripts.check_submission import (
    ReviewedOrigin,
    SubmissionHistoryModMetadata,
    build_expected_submission,
    check_submission,
    check_submission_with_history,
    connect_submission_to_history,
    load_mod_metadata_file,
    load_submission_bundle_for_catalog,
    main as check_submission_main,
)
from scripts.release_history import (
    INDEX_FORMAT,
    V2_FORMAT_VERSION,
    ModHistory,
    NormalizedCatalog,
    ReleaseRecord,
    ReleaseRequirement,
    WithdrawalInfo,
)
from scripts.validate_hub import main as validate_hub_main, validate_repository


OFFICIAL_REPOSITORY = "https://github.com/example-org/lantern-mods"
COMPETING_REPOSITORY = "https://github.com/untrusted-fork/lantern-unofficial"


def write_json(path: Path, payload: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=True)
        handle.write("\n")
    return path


def make_source_mod_document(
    mod_id: str,
    version: str,
    *,
    format_version: int = 3,
    requires: list[str] | None = None,
) -> bytes:
    metadata: dict[str, object] = {
        "id": mod_id,
        "version": version,
        "name": mod_id.replace("-", " ").title(),
        "game": "example:game/demo",
    }
    if requires is not None:
        metadata["requires"] = requires
    document = {
        "format": "gen3-content-mod",
        "format_version": format_version,
        "mod": metadata,
        "trainers": [],
    }
    return (json.dumps(document, indent=2, ensure_ascii=True) + "\n").encode("utf-8")


def make_v1_manifest(
    mod_id: str,
    *,
    version: str,
    commit: str,
    sha256: str,
    repository: str = OFFICIAL_REPOSITORY,
    subdir: str | None = None,
    requires: list[str] | None = None,
    engine_min: str = "0.1.0",
) -> dict[str, object]:
    payload: dict[str, object] = {
        "schema_version": 1,
        "id": mod_id,
        "version": version,
        "name": mod_id.replace("-", " ").title(),
        "description": f"Synthetic legacy {mod_id} manifest.",
        "authors": ["Lantern Maintainers"],
        "repository": repository,
        "commit": commit,
        "requires": [] if requires is None else list(requires),
        "engine_min": engine_min,
        "tags": ["synthetic"],
        "sha256": sha256,
    }
    if subdir is not None:
        payload["subdir"] = subdir
    return payload


def make_v2_active_release(
    *,
    version: str,
    commit: str,
    sha256: str,
    repository: str = OFFICIAL_REPOSITORY,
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
    releases: list[dict[str, object]],
    *,
    name: str | None = None,
) -> dict[str, object]:
    display_name = name or mod_id.replace("-", " ").title()
    return {
        "schema_version": 2,
        "id": mod_id,
        "name": display_name,
        "description": f"Synthetic {display_name} module.",
        "authors": ["Lantern Maintainers"],
        "tags": ["synthetic"],
        "releases": releases,
    }


class BareGitFixture:
    def __init__(self, git_dir: Path) -> None:
        self.git_dir = git_dir
        self.git_dir.parent.mkdir(parents=True, exist_ok=True)
        self.git("init", "--bare", "--template=", "--object-format=sha1")

    def git(self, *arguments: str, data: bytes = b"") -> str:
        environment = {
            key: value for key, value in os.environ.items() if not key.startswith("GIT_")
        }
        environment.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        completed = subprocess.run(
            ["git", f"--git-dir={self.git_dir}", *arguments],
            input=data,
            capture_output=True,
            env=environment,
            check=True,
        )
        return completed.stdout.decode("ascii").strip()

    def tree(self, files: dict[str, bytes | str]) -> str:
        entries: list[str] = []
        for entry_name, content in files.items():
            if isinstance(content, bytes):
                blob_id = self.git("hash-object", "-w", "--stdin", data=content)
                entries.append(f"100644 blob {blob_id}\t{entry_name}\n")
            else:
                entries.append(f"040000 tree {content}\t{entry_name}\n")
        return self.git("mktree", data="".join(entries).encode("ascii"))

    def pin_mod(
        self,
        mod_id: str,
        version: str,
        *,
        subdir: str | None = None,
        requires: list[str] | None = None,
        format_version: int = 3,
    ) -> str:
        mod_tree = self.tree(
            {
                "mod.json": make_source_mod_document(
                    mod_id,
                    version,
                    format_version=format_version,
                    requires=requires,
                )
            }
        )
        root_tree = mod_tree
        if subdir is not None:
            for segment in reversed(subdir.split("/")):
                root_tree = self.tree({segment: root_tree})
        author = "Fixture <fixture@example.invalid> 1000000000 +0000"
        raw_commit = f"tree {root_tree}\nauthor {author}\ncommitter {author}\n\nSynthetic {mod_id}@{version}\n"
        return self.git(
            "hash-object",
            "-t",
            "commit",
            "-w",
            "--stdin",
            data=raw_commit.encode("ascii"),
        )


def create_submission_files(
    staging_dir: Path,
    *,
    origin: ReviewedOrigin,
    sources: dict[str, Path],
    requires: list[dict[str, str]],
    required_features: list[str] | None = None,
    engine_min: str = "0.1.0",
) -> tuple[Path, Path, str]:
    author_path = write_json(
        staging_dir / "hub-submission.json",
        {
            "engine_min": engine_min,
            "requires": requires,
            "required_features": (
                ["content.format.3"] if required_features is None else list(required_features)
            ),
        },
    )
    expected, errors = build_expected_submission(origin, sources, author_path)
    assert expected is not None and not errors, [error.format_line() for error in errors]
    submission_path = write_json(staging_dir / "submission.json", expected.to_dict())
    return submission_path, author_path, expected.sha256


class SubmissionHistoryIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.git_repo = BareGitFixture(self.root / "stores" / "reviewed.git")
        self.sources = {OFFICIAL_REPOSITORY: self.git_repo.git_dir}

        self.wick_commit = self.git_repo.pin_mod("wick", "1.0.0", subdir="mods/wick")
        self.lantern_v10_commit = self.git_repo.pin_mod(
            "lantern",
            "1.0.0",
            subdir="mods/lantern",
            requires=["wick"],
        )
        self.lantern_v11_commit = self.git_repo.pin_mod(
            "lantern",
            "1.1.0",
            subdir="mods/lantern",
            requires=["wick"],
        )
        self.cinder_v10_commit = self.git_repo.pin_mod(
            "cinder",
            "1.0.0",
            subdir="mods/cinder",
            requires=["wick"],
        )

        self.wick_origin = ReviewedOrigin(
            repository=OFFICIAL_REPOSITORY,
            commit=self.wick_commit,
            subdir="mods/wick",
        )
        self.lantern_v10_origin = ReviewedOrigin(
            repository=OFFICIAL_REPOSITORY,
            commit=self.lantern_v10_commit,
            subdir="mods/lantern",
        )
        self.lantern_v11_origin = ReviewedOrigin(
            repository=OFFICIAL_REPOSITORY,
            commit=self.lantern_v11_commit,
            subdir="mods/lantern",
        )
        self.cinder_v10_origin = ReviewedOrigin(
            repository=OFFICIAL_REPOSITORY,
            commit=self.cinder_v10_commit,
            subdir="mods/cinder",
        )

        self.wick_submission, self.wick_author, self.wick_sha = create_submission_files(
            self.root / "staging" / "wick-100",
            origin=self.wick_origin,
            sources=self.sources,
            requires=[],
        )
        self.lantern_v10_submission, self.lantern_v10_author, self.lantern_v10_sha = (
            create_submission_files(
                self.root / "staging" / "lantern-100",
                origin=self.lantern_v10_origin,
                sources=self.sources,
                requires=[{"id": "wick", "range": ">=1.0.0,<2.0.0"}],
            )
        )
        self.lantern_v11_submission, self.lantern_v11_author, self.lantern_v11_sha = (
            create_submission_files(
                self.root / "staging" / "lantern-110",
                origin=self.lantern_v11_origin,
                sources=self.sources,
                requires=[{"id": "wick", "range": ">=1.0.0,<2.0.0"}],
            )
        )
        self.cinder_v10_submission, self.cinder_v10_author, self.cinder_v10_sha = (
            create_submission_files(
                self.root / "staging" / "cinder-100",
                origin=self.cinder_v10_origin,
                sources=self.sources,
                requires=[{"id": "wick", "range": ">=1.0.0,<2.0.0"}],
            )
        )

        self.approved_origins: dict[str, dict[str, str]] = {
            "wick": {
                "source_kind": "git",
                "repository": OFFICIAL_REPOSITORY,
                "subdir": "mods/wick",
            },
            "lantern": {
                "source_kind": "git",
                "repository": OFFICIAL_REPOSITORY,
                "subdir": "mods/lantern",
            },
            "cinder": {
                "source_kind": "git",
                "repository": OFFICIAL_REPOSITORY,
                "subdir": "mods/cinder",
            },
        }
        self.base_history = NormalizedCatalog(
            format_version=V2_FORMAT_VERSION,
            mods=(
                ModHistory(
                    schema_version=2,
                    mod_id="lantern",
                    name="Lantern",
                    description="Synthetic Lantern campaign.",
                    authors=("Lantern Maintainers",),
                    tags=("synthetic",),
                    releases=(
                        ReleaseRecord(
                            version="1.0.0",
                            status="active",
                            sha256=self.lantern_v10_sha,
                            repository=OFFICIAL_REPOSITORY,
                            commit=self.lantern_v10_commit,
                            subdir="mods/lantern",
                            requires=(
                                ReleaseRequirement(mod_id="wick", version_range=">=1.0.0,<2.0.0"),
                            ),
                            required_features=("content.format.3",),
                            engine_min="0.1.0",
                        ),
                    ),
                ),
                ModHistory(
                    schema_version=2,
                    mod_id="wick",
                    name="Wick",
                    description="Synthetic Wick dependency.",
                    authors=("Lantern Maintainers",),
                    tags=("synthetic",),
                    releases=(
                        ReleaseRecord(
                            version="1.0.0",
                            status="active",
                            sha256=self.wick_sha,
                            repository=OFFICIAL_REPOSITORY,
                            commit=self.wick_commit,
                            subdir="mods/wick",
                            requires=(),
                            required_features=("content.format.3",),
                            engine_min="0.1.0",
                        ),
                    ),
                ),
            ),
        )

    def _create_candidate_repo(self) -> dict[str, Path]:
        repo_dir = self.root / "candidate-repo"
        external_dir = self.root / "external"
        output_dir = self.root / "outputs"
        (repo_dir / "mods").mkdir(parents=True, exist_ok=True)
        external_dir.mkdir(parents=True, exist_ok=True)
        output_dir.mkdir(parents=True, exist_ok=True)

        write_json(
            repo_dir / "mods" / "wick.json",
            make_v2_manifest(
                "wick",
                [
                    make_v2_active_release(
                        version="1.0.0",
                        commit=self.wick_commit,
                        subdir="mods/wick",
                        sha256=self.wick_sha,
                        required_features=["content.format.3"],
                    )
                ],
                name="Wick",
            ),
        )
        write_json(
            repo_dir / "mods" / "lantern.json",
            make_v2_manifest(
                "lantern",
                [
                    make_v2_active_release(
                        version="1.0.0",
                        commit=self.lantern_v10_commit,
                        subdir="mods/lantern",
                        requires=[{"id": "wick", "range": ">=1.0.0,<2.0.0"}],
                        required_features=["content.format.3"],
                        sha256=self.lantern_v10_sha,
                    )
                ],
                name="Lantern",
            ),
        )

        baseline_path = external_dir / "baseline.v2.json"
        baseline_path.write_text(self.base_history.render_v2_json(), encoding="utf-8", newline="\n")
        origins_path = write_json(external_dir / "approved-origins.json", self.approved_origins)
        return {
            "repo": repo_dir,
            "external": external_dir,
            "outputs": output_dir,
            "baseline": baseline_path,
            "origins": origins_path,
            "v1_out": output_dir / "index.json",
            "v2_out": output_dir / "index.v2.json",
        }

    def test_cli_enforces_submission_range_against_pack_pin(self) -> None:
        paths = self._create_candidate_repo()
        wick_path = paths["repo"] / "mods" / "wick.json"
        wick = json.loads(wick_path.read_bytes())
        wick["releases"].append(make_v2_active_release(
            version="2.0.0", commit="2" * 40, sha256="a" * 64, subdir="mods/wick",
        ))
        write_json(wick_path, wick)
        pack_repo = "https://example.invalid/packs.git"
        members = [
            {
                "id": name, "version": version, "sha256": digest,
                "reviewed_origin": {
                    "repository": OFFICIAL_REPOSITORY, "commit": commit, "subdir": f"mods/{name}",
                },
            }
            for name, version, digest, commit in (
                ("lantern", "1.1.0", self.lantern_v11_sha, self.lantern_v11_commit),
                ("wick", "2.0.0", "a" * 64, "2" * 40),
            )
        ]
        packs = write_json(paths["repo"] / "packs.json", [{
            "kind": "pack", "id": "light-pack", "name": "Light", "version": "1.0.0",
            "reviewed_origin": {"repository": pack_repo, "commit": "3" * 40},
            "members": members, "presets": {},
        }])
        pack_origins = write_json(paths["external"] / "packs.json", {"light-pack": pack_repo})
        args = [
            "--repo-root", str(paths["repo"]), "--baseline", str(paths["baseline"]),
            "--approved-origins", str(paths["origins"]),
            "--submission", str(self.lantern_v11_submission),
            "--submission-author-input", str(self.lantern_v11_author),
            "--submission-repository", OFFICIAL_REPOSITORY,
            "--submission-commit", self.lantern_v11_commit,
            "--submission-subdir", "mods/lantern",
            "--submission-source", OFFICIAL_REPOSITORY, str(self.git_repo.git_dir),
            "--packs", str(packs), "--pack-origins", str(pack_origins),
        ]
        root = Path(__file__).resolve().parents[1]
        invocations = (
            (["-I", str(root / "scripts/validate_hub.py")], self.root),
            (["-m", "scripts.validate_hub"], root),
        )
        for invocation, cwd in invocations:
            with self.subTest(invocation=invocation, wick="2.0.0"):
                result = subprocess.run(
                    [sys.executable, "-B", *invocation, *args], cwd=cwd,
                    capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("incompatible_member_range", result.stderr)
                self.assertIn("wick@2.0.0", result.stderr)
                self.assertNotIn("Traceback", result.stderr)

        # Change only the pack's Wick pin; both versions remain in the catalog.
        compatible = json.loads(packs.read_bytes())
        pin = compatible[0]["members"][1]
        pin["version"] = "1.0.0"
        pin["sha256"] = self.wick_sha
        pin["reviewed_origin"]["commit"] = self.wick_commit
        write_json(packs, compatible)
        for invocation, cwd in invocations:
            with self.subTest(invocation=invocation, wick="1.0.0"):
                result = subprocess.run(
                    [sys.executable, "-B", *invocation, *args], cwd=cwd,
                    capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("1 pack release(s)", result.stdout)

    def test_submission_cannot_inherit_approval_from_accepted_history(self) -> None:
        result = check_submission_with_history(
            self.lantern_v11_submission,
            self.lantern_v11_author,
            self.lantern_v11_origin,
            self.sources,
            self.base_history,
            baseline=self.base_history,
        )
        self.assertFalse(result.is_valid)
        self.assertIsNone(result.history)
        self.assertIn("missing_approved_origins", {error.code for error in result.errors})

    def test_connect_and_cli_roundtrip_existing_and_new_mod_preserves_exact_requirements(
        self,
    ) -> None:
        api_result = check_submission_with_history(
            self.lantern_v11_submission,
            self.lantern_v11_author,
            self.lantern_v11_origin,
            self.sources,
            self.base_history,
            approved_origins=self.approved_origins,
            baseline=self.base_history,
        )
        self.assertTrue(api_result.is_valid, [error.format_line() for error in api_result.errors])
        assert api_result.history is not None
        lantern_history = next(mod for mod in api_result.history.mods if mod.mod_id == "lantern")
        self.assertEqual([release.version for release in lantern_history.releases], ["1.0.0", "1.1.0"])
        lantern_v11 = lantern_history.releases[1]
        self.assertEqual(
            lantern_v11.requires,
            (ReleaseRequirement(mod_id="wick", version_range=">=1.0.0,<2.0.0"),),
        )
        self.assertEqual(lantern_v11.required_features, ("content.format.3",))
        self.assertEqual(lantern_v11.sha256, self.lantern_v11_sha)

        external_dir = self.root / "cli-external"
        output_dir = self.root / "cli-outputs"
        history_path = external_dir / "history.v2.json"
        history_path.parent.mkdir(parents=True, exist_ok=True)
        history_path.write_text(self.base_history.render_v2_json(), encoding="utf-8", newline="\n")
        baseline_path = external_dir / "baseline.v2.json"
        baseline_path.write_text(self.base_history.render_v2_json(), encoding="utf-8", newline="\n")
        origins_path = write_json(external_dir / "approved-origins.json", self.approved_origins)
        record_out = output_dir / "lantern-record.json"
        history_out = output_dir / "updated-history.v2.json"

        stdout_buffer = io.StringIO()
        stderr_buffer = io.StringIO()
        with redirect_stdout(stdout_buffer), redirect_stderr(stderr_buffer):
            exit_code = check_submission_main(
                [
                    "--submission",
                    str(self.lantern_v11_submission),
                    "--author-input",
                    str(self.lantern_v11_author),
                    "--repository",
                    OFFICIAL_REPOSITORY,
                    "--commit",
                    self.lantern_v11_commit,
                    "--subdir",
                    "mods/lantern",
                    "--source",
                    OFFICIAL_REPOSITORY,
                    str(self.git_repo.git_dir),
                    "--v2-history",
                    str(history_path),
                    "--baseline",
                    str(baseline_path),
                    "--approved-origins",
                    str(origins_path),
                    "--output",
                    str(record_out),
                    "--history-output",
                    str(history_out),
                ]
            )
        self.assertEqual(exit_code, 0, stderr_buffer.getvalue())
        self.assertEqual(history_out.read_text(encoding="utf-8"), api_result.history.render_v2_json())
        written_record = json.loads(record_out.read_text(encoding="utf-8"))
        self.assertEqual(written_record["id"], "lantern")
        self.assertEqual(written_record["version"], "1.1.0")
        self.assertEqual(written_record["requires"], [{"id": "wick", "range": ">=1.0.0,<2.0.0"}])
        self.assertEqual(written_record["required_features"], ["content.format.3"])

        valid_metadata_path = write_json(
            self.root / "staging" / "cinder-metadata.json",
            {
                "name": "Cinder",
                "description": "Synthetic Cinder expansion.",
                "authors": ["Lantern Maintainers"],
                "tags": ["synthetic"],
            },
        )
        loaded_metadata, metadata_errors = load_mod_metadata_file(valid_metadata_path)
        self.assertEqual(metadata_errors, ())
        self.assertEqual(
            loaded_metadata,
            SubmissionHistoryModMetadata(
                name="Cinder",
                description="Synthetic Cinder expansion.",
                authors=("Lantern Maintainers",),
                tags=("synthetic",),
            ),
        )

        new_mod_result = load_submission_bundle_for_catalog(
            self.cinder_v10_submission,
            self.cinder_v10_author,
            self.cinder_v10_origin,
            self.sources,
            history_out,
            approved_origins=origins_path,
            baseline=baseline_path,
            new_mod_metadata_path=valid_metadata_path,
        )
        self.assertTrue(
            new_mod_result.is_valid,
            [error.format_line() for error in new_mod_result.errors],
        )
        assert new_mod_result.history is not None
        self.assertEqual([mod.mod_id for mod in new_mod_result.history.mods], ["cinder", "lantern", "wick"])

        missing_metadata_path = write_json(
            self.root / "staging" / "bad-missing-metadata.json",
            {"name": "Cinder", "authors": ["Lantern Maintainers"]},
        )
        _, missing_errors = load_mod_metadata_file(missing_metadata_path)
        self.assertIn("missing_field", {error.code for error in missing_errors})

        forbidden_metadata_path = write_json(
            self.root / "staging" / "bad-forbidden-metadata.json",
            {
                "name": "Cinder",
                "description": "Synthetic Cinder expansion.",
                "authors": ["Lantern Maintainers"],
                "official": True,
            },
        )
        _, forbidden_errors = load_mod_metadata_file(forbidden_metadata_path)
        self.assertIn("forbidden_claim_field", {error.code for error in forbidden_errors})

        no_metadata_result = check_submission_with_history(
            self.cinder_v10_submission,
            self.cinder_v10_author,
            self.cinder_v10_origin,
            self.sources,
            self.base_history,
            approved_origins=self.approved_origins,
            baseline=self.base_history,
        )
        self.assertFalse(no_metadata_result.is_valid)
        self.assertIn("missing_mod_metadata", {error.code for error in no_metadata_result.errors})

    def test_submission_history_refuses_collisions_provider_cycle_baseline_drift_and_origin_errors(
        self,
    ) -> None:
        duplicate_result = check_submission_with_history(
            self.lantern_v10_submission,
            self.lantern_v10_author,
            self.lantern_v10_origin,
            self.sources,
            self.base_history,
            approved_origins=self.approved_origins,
            baseline=self.base_history,
        )
        self.assertFalse(duplicate_result.is_valid)
        self.assertIn("duplicate_release", {error.code for error in duplicate_result.errors})

        withdrawn_history = NormalizedCatalog(
            format_version=V2_FORMAT_VERSION,
            mods=(
                ModHistory(
                    schema_version=2,
                    mod_id="lantern",
                    name="Lantern",
                    description="Synthetic Lantern campaign.",
                    authors=("Lantern Maintainers",),
                    tags=("synthetic",),
                    releases=(
                        ReleaseRecord(
                            version="1.1.0",
                            status="withdrawn",
                            sha256="aa" * 32,
                            withdrawal=WithdrawalInfo(reason="retracted-test-release"),
                        ),
                    ),
                ),
                self.base_history.mods[1],
            ),
        )
        tombstone_result = check_submission_with_history(
            self.lantern_v11_submission,
            self.lantern_v11_author,
            self.lantern_v11_origin,
            self.sources,
            withdrawn_history,
            approved_origins=self.approved_origins,
        )
        self.assertFalse(tombstone_result.is_valid)
        self.assertIn("withdrawn_release_collision", {error.code for error in tombstone_result.errors})

        out_of_range_sub, out_of_range_author, _ = create_submission_files(
            self.root / "staging" / "cinder-out-of-range",
            origin=self.cinder_v10_origin,
            sources=self.sources,
            requires=[{"id": "wick", "range": ">=2.0.0,<3.0.0"}],
        )
        cinder_metadata = SubmissionHistoryModMetadata(
            name="Cinder",
            description="Synthetic Cinder expansion.",
            authors=("Lantern Maintainers",),
            tags=("synthetic",),
        )
        provider_result = check_submission_with_history(
            out_of_range_sub,
            out_of_range_author,
            self.cinder_v10_origin,
            self.sources,
            self.base_history,
            approved_origins=self.approved_origins,
            new_mod_metadata=cinder_metadata,
        )
        self.assertFalse(provider_result.is_valid)
        self.assertIn("missing_provider", {error.code for error in provider_result.errors})

        cycle_alpha_commit = self.git_repo.pin_mod(
            "cycle-alpha",
            "1.0.0",
            subdir="mods/cycle-alpha",
            requires=["cycle-beta"],
        )
        cycle_alpha_origin = ReviewedOrigin(
            repository=OFFICIAL_REPOSITORY,
            commit=cycle_alpha_commit,
            subdir="mods/cycle-alpha",
        )
        cycle_alpha_sub, cycle_alpha_author, _ = create_submission_files(
            self.root / "staging" / "cycle-alpha",
            origin=cycle_alpha_origin,
            sources=self.sources,
            requires=[{"id": "cycle-beta", "range": ">=1.0.0,<2.0.0"}],
        )
        cycle_history = NormalizedCatalog(
            format_version=V2_FORMAT_VERSION,
            mods=(
                ModHistory(
                    schema_version=2,
                    mod_id="cycle-beta",
                    name="Cycle Beta",
                    description="Synthetic cyclic peer.",
                    authors=("Lantern Maintainers",),
                    tags=("synthetic",),
                    releases=(
                        ReleaseRecord(
                            version="1.0.0",
                            status="active",
                            sha256="bb" * 32,
                            repository=OFFICIAL_REPOSITORY,
                            commit="11" * 20,
                            subdir="mods/cycle-beta",
                            requires=(
                                ReleaseRequirement(
                                    mod_id="cycle-alpha",
                                    version_range=">=1.0.0,<2.0.0",
                                ),
                            ),
                            required_features=("content.format.3",),
                            engine_min="0.1.0",
                        ),
                    ),
                ),
            ),
        )
        cycle_origins = {
            "cycle-alpha": {
                "source_kind": "git",
                "repository": OFFICIAL_REPOSITORY,
                "subdir": "mods/cycle-alpha",
            },
            "cycle-beta": {
                "source_kind": "git",
                "repository": OFFICIAL_REPOSITORY,
                "subdir": "mods/cycle-beta",
            },
        }
        cycle_result = check_submission_with_history(
            cycle_alpha_sub,
            cycle_alpha_author,
            cycle_alpha_origin,
            self.sources,
            cycle_history,
            approved_origins=cycle_origins,
            new_mod_metadata=SubmissionHistoryModMetadata(
                name="Cycle Alpha",
                description="Synthetic cyclic mod.",
                authors=("Lantern Maintainers",),
                tags=("synthetic",),
            ),
        )
        self.assertFalse(cycle_result.is_valid)
        self.assertIn("dependency_cycle", {error.code for error in cycle_result.errors})

        validated_lantern = check_submission(
            self.lantern_v11_submission,
            self.lantern_v11_author,
            self.lantern_v11_origin,
            self.sources,
        )
        self.assertTrue(validated_lantern.is_valid)
        assert validated_lantern.record is not None

        no_origin_result = connect_submission_to_history(
            validated_lantern.record,
            self.base_history,
        )
        self.assertFalse(no_origin_result.is_valid)
        self.assertIn("missing_approved_origins", {error.code for error in no_origin_result.errors})

        unapproved_result = connect_submission_to_history(
            validated_lantern.record,
            self.base_history,
            approved_origins={"wick": self.approved_origins["wick"]},
        )
        self.assertFalse(unapproved_result.is_valid)
        self.assertIn("unapproved_origin", {error.code for error in unapproved_result.errors})

        competing_origins = {
            "wick": self.approved_origins["wick"],
            "lantern": {
                "source_kind": "git",
                "repository": COMPETING_REPOSITORY,
                "subdir": "mods/lantern",
            },
        }
        mismatch_result = connect_submission_to_history(
            validated_lantern.record,
            self.base_history,
            approved_origins=competing_origins,
        )
        self.assertFalse(mismatch_result.is_valid)
        self.assertIn("origin_mismatch", {error.code for error in mismatch_result.errors})

        drifted_baseline = NormalizedCatalog(
            format_version=V2_FORMAT_VERSION,
            mods=(
                self.base_history.mods[0],
                ModHistory(
                    schema_version=2,
                    mod_id="wick",
                    name="Wick",
                    description="Synthetic Wick dependency.",
                    authors=("Lantern Maintainers",),
                    tags=("synthetic",),
                    releases=(
                        ReleaseRecord(
                            version="1.0.0",
                            status="active",
                            sha256="cc" * 32,
                            repository=OFFICIAL_REPOSITORY,
                            commit=self.wick_commit,
                            subdir="mods/wick",
                            requires=(),
                            required_features=("content.format.3",),
                            engine_min="0.1.0",
                        ),
                    ),
                ),
            ),
        )
        drift_result = connect_submission_to_history(
            validated_lantern.record,
            self.base_history,
            approved_origins=self.approved_origins,
            baseline=drifted_baseline,
        )
        self.assertFalse(drift_result.is_valid)
        self.assertIn("rewritten_history", {error.code for error in drift_result.errors})

    def test_submission_history_cli_refuses_path_aliasing_boundaries_and_preserves_sentinels(
        self,
    ) -> None:
        repo_dir = self.root / "boundary-repo"
        (repo_dir / "mods").mkdir(parents=True, exist_ok=True)
        external_dir = self.root / "boundary-external"
        output_dir = self.root / "boundary-outputs"
        output_dir.mkdir(parents=True, exist_ok=True)

        history_path = external_dir / "history.v2.json"
        history_path.parent.mkdir(parents=True, exist_ok=True)
        history_path.write_text(self.base_history.render_v2_json(), encoding="utf-8", newline="\n")
        origins_path = write_json(external_dir / "approved-origins.json", self.approved_origins)
        inside_origins_path = write_json(repo_dir / "approved-origins.json", self.approved_origins)

        record_out = output_dir / "record.json"
        history_out = output_dir / "history-out.json"
        record_sentinel = b'{"sentinel":"record"}\n'
        history_sentinel = b'{"sentinel":"history"}\n'
        record_out.write_bytes(record_sentinel)
        history_out.write_bytes(history_sentinel)

        base_args = [
            "--submission",
            str(self.lantern_v11_submission),
            "--author-input",
            str(self.lantern_v11_author),
            "--repository",
            OFFICIAL_REPOSITORY,
            "--commit",
            self.lantern_v11_commit,
            "--subdir",
            "mods/lantern",
            "--source",
            OFFICIAL_REPOSITORY,
            str(self.git_repo.git_dir),
        ]

        cases: list[tuple[str, list[str], str]] = [
            (
                "history_output_without_v2_history",
                [*base_args, "--history-output", str(history_out)],
                "missing_v2_history",
            ),
            (
                "history_output_aliases_output",
                [
                    *base_args,
                    "--v2-history",
                    str(history_path),
                    "--approved-origins",
                    str(origins_path),
                    "--output",
                    str(record_out),
                    "--history-output",
                    str(record_out),
                ],
                "history_output_aliases_output",
            ),
            (
                "history_output_inside_mods",
                [
                    *base_args,
                    "--v2-history",
                    str(history_path),
                    "--approved-origins",
                    str(origins_path),
                    "--repo-root",
                    str(repo_dir),
                    "--history-output",
                    str(repo_dir / "mods" / "history.json"),
                ],
                "history_output_inside_mods_dir",
            ),
            (
                "approved_origins_inside_repo",
                [
                    *base_args,
                    "--v2-history",
                    str(history_path),
                    "--approved-origins",
                    str(inside_origins_path),
                    "--repo-root",
                    str(repo_dir),
                    "--output",
                    str(record_out),
                    "--history-output",
                    str(history_out),
                ],
                "approved_origins_inside_candidate",
            ),
            (
                "baseline_aliases_submission",
                [
                    *base_args,
                    "--v2-history",
                    str(history_path),
                    "--baseline",
                    str(self.lantern_v11_submission),
                    "--approved-origins",
                    str(origins_path),
                    "--output",
                    str(record_out),
                    "--history-output",
                    str(history_out),
                ],
                "baseline_aliases_candidate",
            ),
            (
                "missing_approved_origin_preserves_outputs",
                [
                    *base_args,
                    "--v2-history",
                    str(history_path),
                    "--approved-origins",
                    str(
                        write_json(
                            external_dir / "only-wick-origins.json",
                            {"wick": self.approved_origins["wick"]},
                        )
                    ),
                    "--output",
                    str(record_out),
                    "--history-output",
                    str(history_out),
                ],
                "unapproved_origin",
            ),
        ]

        for case_name, argv, expected_code in cases:
            with self.subTest(case=case_name):
                stderr_buffer = io.StringIO()
                with redirect_stdout(io.StringIO()), redirect_stderr(stderr_buffer):
                    exit_code = check_submission_main(argv)
                self.assertEqual(exit_code, 1)
                self.assertIn(expected_code, stderr_buffer.getvalue())
                self.assertEqual(record_out.read_bytes(), record_sentinel)
                self.assertEqual(history_out.read_bytes(), history_sentinel)

    def test_validate_and_build_index_opt_in_submission_overlay_and_verify_source_end_to_end(
        self,
    ) -> None:
        paths = self._create_candidate_repo()

        validation = validate_repository(
            paths["repo"],
            baseline_path=paths["baseline"],
            approved_origins_path=paths["origins"],
            submission_path=self.lantern_v11_submission,
            submission_author_input_path=self.lantern_v11_author,
            submission_repository=OFFICIAL_REPOSITORY,
            submission_commit=self.lantern_v11_commit,
            submission_subdir="mods/lantern",
            submission_sources=self.sources,
            verify_sources=self.sources,
        )
        self.assertTrue(validation.is_valid, [error.format_line() for error in validation.errors])
        self.assertIsNotNone(validation.validated_submission)
        self.assertIsNotNone(validation.source_verification)
        assert validation.source_verification is not None
        self.assertEqual(
            validation.source_verification.verified_releases,
            (("lantern", "1.0.0"), ("lantern", "1.1.0"), ("wick", "1.0.0")),
        )
        self.assertEqual(validation.manifests, ())
        self.assertTrue(validation.legacy_exclusions)

        first_build = build_index(
            paths["repo"],
            paths["v1_out"],
            v2_output_path=paths["v2_out"],
            baseline_path=paths["baseline"],
            approved_origins_path=paths["origins"],
            submission_path=self.lantern_v11_submission,
            submission_author_input_path=self.lantern_v11_author,
            submission_repository=OFFICIAL_REPOSITORY,
            submission_commit=self.lantern_v11_commit,
            submission_subdir="mods/lantern",
            submission_sources=self.sources,
            verify_sources=self.sources,
        )
        self.assertTrue(first_build.is_valid, [error.format_line() for error in first_build.errors])
        first_v1_bytes = paths["v1_out"].read_bytes()
        first_v2_bytes = paths["v2_out"].read_bytes()

        cli_args = [
            "--repo-root",
            str(paths["repo"]),
            "--baseline",
            str(paths["baseline"]),
            "--approved-origins",
            str(paths["origins"]),
            "--submission",
            str(self.lantern_v11_submission),
            "--submission-author-input",
            str(self.lantern_v11_author),
            "--submission-repository",
            OFFICIAL_REPOSITORY,
            "--submission-commit",
            self.lantern_v11_commit,
            "--submission-subdir",
            "mods/lantern",
            "--submission-source",
            OFFICIAL_REPOSITORY,
            str(self.git_repo.git_dir),
            "--verify-source",
            OFFICIAL_REPOSITORY,
            str(self.git_repo.git_dir),
        ]
        validate_stderr = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(validate_stderr):
            validate_exit = validate_hub_main(cli_args)
        self.assertEqual(validate_exit, 0, validate_stderr.getvalue())

        cli_v1_out = paths["outputs"] / "cli-index.json"
        cli_v2_out = paths["outputs"] / "cli-index.v2.json"
        build_stderr = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(build_stderr):
            build_exit = build_index_main(
                [
                    *cli_args,
                    "--output",
                    str(cli_v1_out),
                    "--v2-output",
                    str(cli_v2_out),
                ]
            )
        self.assertEqual(build_exit, 0, build_stderr.getvalue())
        self.assertEqual(cli_v1_out.read_bytes(), first_v1_bytes)
        self.assertEqual(cli_v2_out.read_bytes(), first_v2_bytes)

        v1_payload = json.loads(first_v1_bytes.decode("utf-8"))
        self.assertEqual(v1_payload["format"], INDEX_FORMAT)
        self.assertEqual(v1_payload["format_version"], 1)
        self.assertEqual(v1_payload["mods"], [])

        v2_payload = json.loads(first_v2_bytes.decode("utf-8"))
        self.assertEqual(v2_payload["format"], INDEX_FORMAT)
        self.assertEqual(v2_payload["format_version"], V2_FORMAT_VERSION)
        lantern_entry = next(mod for mod in v2_payload["mods"] if mod["id"] == "lantern")
        self.assertEqual([release["version"] for release in lantern_entry["releases"]], ["1.0.0", "1.1.0"])
        lantern_v11_entry = lantern_entry["releases"][1]
        self.assertEqual(
            lantern_v11_entry["requires"],
            [{"id": "wick", "range": ">=1.0.0,<2.0.0"}],
        )
        self.assertEqual(lantern_v11_entry["required_features"], ["content.format.3"])
        self.assertEqual(lantern_v11_entry["sha256"], self.lantern_v11_sha)

    def test_validate_and_build_index_refuse_submission_and_verify_source_failures_without_overwriting(
        self,
    ) -> None:
        paths = self._create_candidate_repo()
        v1_sentinel = b'{"sentinel":"v1"}\n'
        v2_sentinel = b'{"sentinel":"v2"}\n'
        paths["v1_out"].write_bytes(v1_sentinel)
        paths["v2_out"].write_bytes(v2_sentinel)

        no_baseline = build_index(
            paths["repo"],
            paths["v1_out"],
            v2_output_path=paths["v2_out"],
            approved_origins_path=paths["origins"],
            verify_sources=self.sources,
        )
        self.assertFalse(no_baseline.is_valid)
        self.assertIn("missing_baseline", {error.code for error in no_baseline.errors})
        self.assertEqual(paths["v1_out"].read_bytes(), v1_sentinel)
        self.assertEqual(paths["v2_out"].read_bytes(), v2_sentinel)

        other_git = BareGitFixture(self.root / "stores" / "other.git")
        conflicting_sources = build_index(
            paths["repo"],
            paths["v1_out"],
            v2_output_path=paths["v2_out"],
            baseline_path=paths["baseline"],
            approved_origins_path=paths["origins"],
            submission_path=self.lantern_v11_submission,
            submission_author_input_path=self.lantern_v11_author,
            submission_repository=OFFICIAL_REPOSITORY,
            submission_commit=self.lantern_v11_commit,
            submission_subdir="mods/lantern",
            submission_sources=self.sources,
            verify_sources={OFFICIAL_REPOSITORY: other_git.git_dir},
        )
        self.assertFalse(conflicting_sources.is_valid)
        self.assertIn(
            "conflicting_source_binding",
            {error.code for error in conflicting_sources.errors},
        )
        self.assertEqual(paths["v1_out"].read_bytes(), v1_sentinel)
        self.assertEqual(paths["v2_out"].read_bytes(), v2_sentinel)

        inside_submission = write_json(
            paths["repo"] / "mods" / "nested-submission.json",
            json.loads(self.lantern_v11_submission.read_text(encoding="utf-8")),
        )
        inside_result = validate_repository(
            paths["repo"],
            baseline_path=paths["baseline"],
            approved_origins_path=paths["origins"],
            submission_path=inside_submission,
            submission_author_input_path=self.lantern_v11_author,
            submission_repository=OFFICIAL_REPOSITORY,
            submission_commit=self.lantern_v11_commit,
            submission_subdir="mods/lantern",
            submission_sources=self.sources,
        )
        self.assertFalse(inside_result.is_valid)
        self.assertIn("submission_inside_mods_dir", {error.code for error in inside_result.errors})
        inside_submission.unlink()

        only_wick_origins = write_json(
            paths["external"] / "only-wick.json",
            {"wick": self.approved_origins["wick"]},
        )
        missing_origin = build_index(
            paths["repo"],
            paths["v1_out"],
            v2_output_path=paths["v2_out"],
            baseline_path=paths["baseline"],
            approved_origins_path=only_wick_origins,
            verify_sources=self.sources,
        )
        self.assertFalse(missing_origin.is_valid)
        self.assertIn("unapproved_origin", {error.code for error in missing_origin.errors})
        self.assertEqual(paths["v1_out"].read_bytes(), v1_sentinel)
        self.assertEqual(paths["v2_out"].read_bytes(), v2_sentinel)

        broadened_submission_data = json.loads(
            self.lantern_v11_submission.read_text(encoding="utf-8")
        )
        broadened_submission_data["requires"] = [{"id": "wick", "range": ">=1.0.0,<3.0.0"}]
        broadened_submission_path = write_json(
            self.root / "staging" / "broadened-lantern.json",
            broadened_submission_data,
        )
        broadened_result = build_index(
            paths["repo"],
            paths["v1_out"],
            v2_output_path=paths["v2_out"],
            baseline_path=paths["baseline"],
            approved_origins_path=paths["origins"],
            submission_path=broadened_submission_path,
            submission_author_input_path=self.lantern_v11_author,
            submission_repository=OFFICIAL_REPOSITORY,
            submission_commit=self.lantern_v11_commit,
            submission_subdir="mods/lantern",
            submission_sources=self.sources,
        )
        self.assertFalse(broadened_result.is_valid)
        self.assertIn(
            "altered_requirement_range",
            {error.code for error in broadened_result.errors},
        )
        self.assertEqual(paths["v1_out"].read_bytes(), v1_sentinel)
        self.assertEqual(paths["v2_out"].read_bytes(), v2_sentinel)

        # Pin mismatch on a newly appended release fails --verify-source without overwriting outputs.
        write_json(
            paths["repo"] / "mods" / "lantern.json",
            make_v2_manifest(
                "lantern",
                [
                    make_v2_active_release(
                        version="1.0.0",
                        commit=self.lantern_v10_commit,
                        subdir="mods/lantern",
                        requires=[{"id": "wick", "range": ">=1.0.0,<2.0.0"}],
                        required_features=["content.format.3"],
                        sha256=self.lantern_v10_sha,
                    ),
                    make_v2_active_release(
                        version="1.1.0",
                        commit=self.lantern_v11_commit,
                        subdir="mods/lantern",
                        requires=[{"id": "wick", "range": ">=1.0.0,<2.0.0"}],
                        required_features=["content.format.3"],
                        sha256="ff" * 32,
                    ),
                ],
                name="Lantern",
            ),
        )
        pin_mismatch = build_index(
            paths["repo"],
            paths["v1_out"],
            v2_output_path=paths["v2_out"],
            baseline_path=paths["baseline"],
            approved_origins_path=paths["origins"],
            verify_sources=self.sources,
        )
        self.assertFalse(pin_mismatch.is_valid)
        self.assertIn("invalid_source", {error.code for error in pin_mismatch.errors})
        self.assertEqual(paths["v1_out"].read_bytes(), v1_sentinel)
        self.assertEqual(paths["v2_out"].read_bytes(), v2_sentinel)

        # Conflicting required_features against format_version 3 fails --verify-source.
        write_json(
            paths["repo"] / "mods" / "lantern.json",
            make_v2_manifest(
                "lantern",
                [
                    make_v2_active_release(
                        version="1.0.0",
                        commit=self.lantern_v10_commit,
                        subdir="mods/lantern",
                        requires=[{"id": "wick", "range": ">=1.0.0,<2.0.0"}],
                        required_features=["content.format.3"],
                        sha256=self.lantern_v10_sha,
                    ),
                    make_v2_active_release(
                        version="1.1.0",
                        commit=self.lantern_v11_commit,
                        subdir="mods/lantern",
                        requires=[{"id": "wick", "range": ">=1.0.0,<2.0.0"}],
                        required_features=["content.format.2"],
                        sha256=self.lantern_v11_sha,
                    ),
                ],
                name="Lantern",
            ),
        )
        feature_mismatch = build_index(
            paths["repo"],
            paths["v1_out"],
            v2_output_path=paths["v2_out"],
            baseline_path=paths["baseline"],
            approved_origins_path=paths["origins"],
            verify_sources=self.sources,
        )
        self.assertFalse(feature_mismatch.is_valid)
        self.assertIn("invalid_source", {error.code for error in feature_mismatch.errors})
        self.assertEqual(paths["v1_out"].read_bytes(), v1_sentinel)
        self.assertEqual(paths["v2_out"].read_bytes(), v2_sentinel)

        # Reset lantern.json before testing baseline drift on wick@1.0.0 in isolation.
        write_json(
            paths["repo"] / "mods" / "lantern.json",
            make_v2_manifest(
                "lantern",
                [
                    make_v2_active_release(
                        version="1.0.0",
                        commit=self.lantern_v10_commit,
                        subdir="mods/lantern",
                        requires=[{"id": "wick", "range": ">=1.0.0,<2.0.0"}],
                        required_features=["content.format.3"],
                        sha256=self.lantern_v10_sha,
                    )
                ],
                name="Lantern",
            ),
        )
        write_json(
            paths["repo"] / "mods" / "wick.json",
            make_v2_manifest(
                "wick",
                [
                    make_v2_active_release(
                        version="1.0.0",
                        commit=self.wick_commit,
                        subdir="mods/wick",
                        required_features=["content.format.3"],
                        sha256="ee" * 32,
                    )
                ],
                name="Wick",
            ),
        )
        baseline_drift = build_index(
            paths["repo"],
            paths["v1_out"],
            v2_output_path=paths["v2_out"],
            baseline_path=paths["baseline"],
            approved_origins_path=paths["origins"],
            verify_sources=self.sources,
        )
        self.assertFalse(baseline_drift.is_valid)
        self.assertIn("rewritten_history", {error.code for error in baseline_drift.errors})
        self.assertEqual(paths["v1_out"].read_bytes(), v1_sentinel)
        self.assertEqual(paths["v2_out"].read_bytes(), v2_sentinel)

    def test_default_legacy_v1_validation_and_build_remain_unchanged_without_opt_in_flags(
        self,
    ) -> None:
        legacy_repo = self.root / "legacy-v1-repo"
        write_json(
            legacy_repo / "mods" / "wick.json",
            make_v1_manifest(
                "wick",
                version="1.0.0",
                commit=self.wick_commit,
                subdir="mods/wick",
                sha256=self.wick_sha,
            ),
        )
        write_json(
            legacy_repo / "mods" / "lantern.json",
            make_v1_manifest(
                "lantern",
                version="1.0.0",
                commit=self.lantern_v10_commit,
                subdir="mods/lantern",
                requires=["wick"],
                sha256=self.lantern_v10_sha,
            ),
        )
        first_out = self.root / "legacy-out" / "first-index.json"
        second_out = self.root / "legacy-out" / "second-index.json"

        validation = validate_repository(legacy_repo)
        self.assertTrue(validation.is_valid, [error.format_line() for error in validation.errors])
        self.assertEqual([manifest.mod_id for manifest in validation.manifests], ["lantern", "wick"])

        first_result = build_index(legacy_repo, first_out)
        second_result = build_index(legacy_repo, second_out)
        self.assertTrue(first_result.is_valid)
        self.assertTrue(second_result.is_valid)
        self.assertEqual(first_out.read_bytes(), second_out.read_bytes())

        payload = json.loads(first_out.read_text(encoding="utf-8"))
        self.assertEqual(payload["format"], INDEX_FORMAT)
        self.assertEqual(payload["format_version"], 1)
        self.assertEqual(
            [(mod["id"], mod["version"], mod["requires"]) for mod in payload["mods"]],
            [
                ("lantern", "1.0.0", ["wick"]),
                ("wick", "1.0.0", []),
            ],
        )


if __name__ == "__main__":
    unittest.main()
