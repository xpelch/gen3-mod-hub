from __future__ import annotations

import argparse
from collections.abc import Collection, Mapping
import json
from pathlib import Path
import sys
from typing import TYPE_CHECKING

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.validate_hub import (
    INDEX_FORMAT,
    SCHEMA_VERSION,
    HubManifest,
    NormalizedCatalog,
    ValidationError,
    ValidationResult,
    _is_path_inside,
    _parse_source_pairs,
    _paths_alias,
    validate_repository,
)

if TYPE_CHECKING:
    from scripts.check_pack_choices import AdvisoryPackChoicesCatalog
    from scripts.check_pack_default import AdvisoryCatalogSnapshot


def render_index_json(manifests: tuple[HubManifest, ...]) -> str:
    sorted_manifests = sorted(manifests, key=lambda manifest: manifest.mod_id)
    payload = {
        "format": INDEX_FORMAT,
        "format_version": SCHEMA_VERSION,
        "mods": [manifest.to_index_dict() for manifest in sorted_manifests],
    }
    return json.dumps(payload, indent=2, ensure_ascii=True) + "\n"


def render_v2_index_json(catalog: NormalizedCatalog) -> str:
    return catalog.render_v2_json()


def render_pack_advisory_json(pack_advisory: AdvisoryCatalogSnapshot) -> str:
    return pack_advisory.render_json()


def render_pack_choices_advisory_json(
    pack_choices_advisory: AdvisoryPackChoicesCatalog,
) -> str:
    return pack_choices_advisory.render_json()


def render_pack_choices_history_json(
    pack_choices_advisory: AdvisoryPackChoicesCatalog,
) -> str:
    return pack_choices_advisory.render_accepted_history_json()


def _check_output_paths(
    repo_root: Path,
    mods_dir: Path | None,
    output_path: Path,
    v2_output_path: Path | None,
    pack_advisory_output_path: Path | None,
    input_paths: tuple[tuple[str, Path | None], ...],
    packs_path: Path | None,
    *,
    pack_choices_advisory_output_path: Path | None = None,
    pack_choices_history_output_path: Path | None = None,
    pack_choices_path: Path | None = None,
    source_stores: tuple[Mapping[str, Path] | None, ...] = (),
) -> list[ValidationError]:
    errors: list[ValidationError] = []
    resolved_mods_dir = (mods_dir or (repo_root.resolve() / "mods")).resolve()

    if v2_output_path is not None and _paths_alias(v2_output_path, output_path):
        errors.append(
            ValidationError(
                str(v2_output_path),
                "v2_output_matches_v1",
                "v2 history output must be separate from the legacy v1 output",
            )
        )
    if pack_advisory_output_path is not None:
        if _paths_alias(pack_advisory_output_path, output_path):
            errors.append(
                ValidationError(
                    str(pack_advisory_output_path),
                    "pack_output_matches_v1",
                    "pack advisory output must be separate from the legacy v1 output",
                )
            )
        if v2_output_path is not None and _paths_alias(
            pack_advisory_output_path, v2_output_path
        ):
            errors.append(
                ValidationError(
                    str(pack_advisory_output_path),
                    "pack_output_matches_v2",
                    "pack advisory output must be separate from the v2 history output",
                )
            )
        if _is_path_inside(pack_advisory_output_path, resolved_mods_dir):
            errors.append(
                ValidationError(
                    str(pack_advisory_output_path),
                    "pack_output_inside_mods_dir",
                    "pack advisory output must reside outside the mods/ directory",
                )
            )
        if packs_path is None:
            errors.append(
                ValidationError(
                    "--pack-advisory-output",
                    "missing_pack_candidates",
                    "'--pack-advisory-output' requires '--packs' candidate pack input",
                )
            )
    if pack_choices_advisory_output_path is not None:
        if _paths_alias(pack_choices_advisory_output_path, output_path):
            errors.append(
                ValidationError(
                    str(pack_choices_advisory_output_path),
                    "pack_choices_output_matches_v1",
                    "nested pack choices advisory output must be separate from the legacy v1 output",
                )
            )
        if v2_output_path is not None and _paths_alias(
            pack_choices_advisory_output_path, v2_output_path
        ):
            errors.append(
                ValidationError(
                    str(pack_choices_advisory_output_path),
                    "pack_choices_output_matches_v2",
                    "nested pack choices advisory output must be separate from the v2 history output",
                )
            )
        if pack_advisory_output_path is not None and _paths_alias(
            pack_choices_advisory_output_path, pack_advisory_output_path
        ):
            errors.append(
                ValidationError(
                    str(pack_choices_advisory_output_path),
                    "pack_choices_output_matches_flat_pack",
                    "nested pack choices advisory output must stay separate from the flat pack advisory output",
                )
            )
        if _is_path_inside(pack_choices_advisory_output_path, resolved_mods_dir):
            errors.append(
                ValidationError(
                    str(pack_choices_advisory_output_path),
                    "pack_choices_output_inside_mods_dir",
                    "nested pack choices advisory output must reside outside the mods/ directory",
                )
            )
        if pack_choices_path is None:
            errors.append(
                ValidationError(
                    "--pack-choices-advisory-output",
                    "missing_pack_choices_candidates",
                    "'--pack-choices-advisory-output' requires '--pack-choices' candidate input",
                )
            )
    if pack_choices_history_output_path is not None:
        if _paths_alias(pack_choices_history_output_path, output_path):
            errors.append(
                ValidationError(
                    str(pack_choices_history_output_path),
                    "pack_choices_history_output_matches_v1",
                    "nested pack choices history output must be separate from the legacy v1 output",
                )
            )
        if v2_output_path is not None and _paths_alias(
            pack_choices_history_output_path, v2_output_path
        ):
            errors.append(
                ValidationError(
                    str(pack_choices_history_output_path),
                    "pack_choices_history_output_matches_v2",
                    "nested pack choices history output must be separate from the v2 history output",
                )
            )
        if pack_advisory_output_path is not None and _paths_alias(
            pack_choices_history_output_path, pack_advisory_output_path
        ):
            errors.append(
                ValidationError(
                    str(pack_choices_history_output_path),
                    "pack_choices_history_output_matches_flat_pack",
                    "nested pack choices history output must stay separate from the flat pack advisory output",
                )
            )
        if pack_choices_advisory_output_path is not None and _paths_alias(
            pack_choices_history_output_path, pack_choices_advisory_output_path
        ):
            errors.append(
                ValidationError(
                    str(pack_choices_history_output_path),
                    "pack_choices_history_output_matches_advisory",
                    "nested pack choices history output must stay separate from the nested pack choices advisory output",
                )
            )
        if _is_path_inside(pack_choices_history_output_path, resolved_mods_dir):
            errors.append(
                ValidationError(
                    str(pack_choices_history_output_path),
                    "pack_choices_history_output_inside_mods_dir",
                    "nested pack choices history output must reside outside the mods/ directory",
                )
            )
        if pack_choices_path is None:
            errors.append(
                ValidationError(
                    "--pack-choices-history-output",
                    "missing_pack_choices_candidates",
                    "'--pack-choices-history-output' requires '--pack-choices' candidate input",
                )
            )

    named_outputs: list[tuple[str, Path]] = [("v1 output", output_path)]
    if v2_output_path is not None:
        named_outputs.append(("v2 output", v2_output_path))
    if pack_advisory_output_path is not None:
        named_outputs.append(("pack advisory output", pack_advisory_output_path))
    if pack_choices_advisory_output_path is not None:
        named_outputs.append(
            ("pack choices advisory output", pack_choices_advisory_output_path)
        )
    if pack_choices_history_output_path is not None:
        named_outputs.append(
            ("pack choices history output", pack_choices_history_output_path)
        )

    for out_label, out_path in named_outputs:
        if out_path.exists() and out_path.is_dir():
            errors.append(
                ValidationError(
                    str(out_path),
                    "output_is_directory",
                    f"{out_label} path points to an existing directory",
                )
            )
        for in_label, in_path in input_paths:
            if in_path is not None and _paths_alias(out_path, in_path):
                errors.append(
                    ValidationError(
                        str(out_path),
                        "output_aliases_input",
                        f"{out_label} must not alias {in_label} ({in_path})",
                    )
                )
        for source_map in source_stores:
            if source_map is None:
                continue
            for source_url, source_dir in sorted(source_map.items()):
                if _is_path_inside(out_path, source_dir):
                    errors.append(
                        ValidationError(
                            str(out_path),
                            "output_aliases_input",
                            f"{out_label} must not reside inside bound source store for '{source_url}'",
                        )
                    )

    return errors


def build_index(
    repo_root: Path,
    output_path: Path,
    mods_dir: Path | None = None,
    *,
    v2_output_path: Path | None = None,
    baseline_path: Path | None = None,
    allowed_withdrawals: Collection[str] = (),
    approved_origins: Mapping[str, object] | None = None,
    approved_origins_path: Path | None = None,
    packs_path: Path | None = None,
    pack_baseline_path: Path | None = None,
    pack_origins: Mapping[str, str] | None = None,
    pack_origins_path: Path | None = None,
    pack_advisory_output_path: Path | None = None,
    pack_choices_path: Path | None = None,
    pack_choices_history_path: Path | None = None,
    pack_choices_origins: Mapping[str, str] | None = None,
    pack_choices_origins_path: Path | None = None,
    pack_choices_advisory_output_path: Path | None = None,
    pack_choices_history_output_path: Path | None = None,
    submission_path: Path | None = None,
    submission_author_input_path: Path | None = None,
    submission_repository: str | None = None,
    submission_commit: str | None = None,
    submission_subdir: str | None = None,
    submission_sources: Mapping[str, Path] | None = None,
    submission_mod_metadata_path: Path | None = None,
    verify_sources: Mapping[str, Path] | None = None,
) -> ValidationResult:
    path_errors = _check_output_paths(
        repo_root,
        mods_dir,
        output_path,
        v2_output_path,
        pack_advisory_output_path,
        (
            ("mod baseline", baseline_path),
            ("approved mod origins", approved_origins_path),
            ("candidate packs", packs_path),
            ("pack baseline", pack_baseline_path),
            ("approved pack origins", pack_origins_path),
            ("candidate pack choices", pack_choices_path),
            ("pack choices history", pack_choices_history_path),
            ("approved pack choices origins", pack_choices_origins_path),
            ("submission", submission_path),
            ("submission author input", submission_author_input_path),
            ("submission mod metadata", submission_mod_metadata_path),
        ),
        packs_path,
        pack_choices_advisory_output_path=pack_choices_advisory_output_path,
        pack_choices_history_output_path=pack_choices_history_output_path,
        pack_choices_path=pack_choices_path,
        source_stores=(submission_sources, verify_sources),
    )
    if path_errors:
        return ValidationResult(
            manifests=(),
            errors=tuple(path_errors),
            history=NormalizedCatalog(),
        )

    result = validate_repository(
        repo_root,
        mods_dir,
        baseline_path=baseline_path,
        allowed_withdrawals=allowed_withdrawals,
        approved_origins=approved_origins,
        approved_origins_path=approved_origins_path,
        require_v2=(
            v2_output_path is not None
            or pack_advisory_output_path is not None
            or pack_choices_advisory_output_path is not None
            or pack_choices_history_output_path is not None
        ),
        packs_path=packs_path,
        pack_baseline_path=pack_baseline_path,
        pack_origins=pack_origins,
        pack_origins_path=pack_origins_path,
        pack_choices_path=pack_choices_path,
        pack_choices_history_path=pack_choices_history_path,
        pack_choices_origins=pack_choices_origins,
        pack_choices_origins_path=pack_choices_origins_path,
        submission_path=submission_path,
        submission_author_input_path=submission_author_input_path,
        submission_repository=submission_repository,
        submission_commit=submission_commit,
        submission_subdir=submission_subdir,
        submission_sources=submission_sources,
        submission_mod_metadata_path=submission_mod_metadata_path,
        verify_sources=verify_sources,
    )
    if not result.is_valid:
        return result

    if pack_advisory_output_path is not None and result.pack_advisory is None:
        return ValidationResult(
            manifests=(),
            errors=(
                ValidationError(
                    str(pack_advisory_output_path),
                    "missing_pack_advisory",
                    "pack advisory output was requested but no validated pack advisory snapshot was produced",
                ),
            ),
            history=result.history,
            legacy_exclusions=result.legacy_exclusions,
        )

    if (
        (
            pack_choices_advisory_output_path is not None
            or pack_choices_history_output_path is not None
        )
        and result.pack_choices_advisory is None
    ):
        missing_target = (
            pack_choices_advisory_output_path
            if pack_choices_advisory_output_path is not None
            else pack_choices_history_output_path
        )
        return ValidationResult(
            manifests=(),
            errors=(
                ValidationError(
                    str(missing_target),
                    "missing_pack_choices_advisory",
                    "nested pack choices output was requested but no validated pack choices catalog was produced",
                ),
            ),
            history=result.history,
            legacy_exclusions=result.legacy_exclusions,
        )

    rendered_pack_choices_history: str | None = None
    if (
        pack_choices_history_output_path is not None
        and result.pack_choices_advisory is not None
    ):
        from scripts.check_pack_choices import (
            MAX_ADVISORY_BYTES,
            parse_accepted_choices_history,
        )

        _, history_check_errors = parse_accepted_choices_history(
            result.pack_choices_advisory.to_accepted_history_dict()
        )
        if history_check_errors:
            return ValidationResult(
                manifests=(),
                errors=tuple(
                    ValidationError(
                        f"{pack_choices_history_output_path}:{error.path}",
                        error.code,
                        error.message,
                    )
                    for error in history_check_errors
                ),
                history=result.history,
                legacy_exclusions=result.legacy_exclusions,
            )
        rendered_pack_choices_history = render_pack_choices_history_json(
            result.pack_choices_advisory
        )
        if len(rendered_pack_choices_history.encode("utf-8")) > MAX_ADVISORY_BYTES:
            return ValidationResult(
                manifests=(),
                errors=(
                    ValidationError(
                        str(pack_choices_history_output_path),
                        "history_too_large",
                        f"rendered accepted pack choices history exceeds maximum allowed size of {MAX_ADVISORY_BYTES} bytes",
                    ),
                ),
                history=result.history,
                legacy_exclusions=result.legacy_exclusions,
            )

    rendered_v1 = render_index_json(result.manifests)
    rendered_v2 = render_v2_index_json(result.history) if v2_output_path is not None else None
    rendered_pack_advisory = (
        render_pack_advisory_json(result.pack_advisory)
        if pack_advisory_output_path is not None and result.pack_advisory is not None
        else None
    )
    rendered_pack_choices_advisory = (
        render_pack_choices_advisory_json(result.pack_choices_advisory)
        if pack_choices_advisory_output_path is not None
        and result.pack_choices_advisory is not None
        else None
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(rendered_v1)

    if v2_output_path is not None and rendered_v2 is not None:
        v2_output_path.parent.mkdir(parents=True, exist_ok=True)
        with v2_output_path.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(rendered_v2)

    if pack_advisory_output_path is not None and rendered_pack_advisory is not None:
        pack_advisory_output_path.parent.mkdir(parents=True, exist_ok=True)
        with pack_advisory_output_path.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(rendered_pack_advisory)

    if (
        pack_choices_advisory_output_path is not None
        and rendered_pack_choices_advisory is not None
    ):
        pack_choices_advisory_output_path.parent.mkdir(parents=True, exist_ok=True)
        with pack_choices_advisory_output_path.open(
            "w", encoding="utf-8", newline="\n"
        ) as handle:
            handle.write(rendered_pack_choices_advisory)

    if (
        pack_choices_history_output_path is not None
        and rendered_pack_choices_history is not None
    ):
        pack_choices_history_output_path.parent.mkdir(parents=True, exist_ok=True)
        with pack_choices_history_output_path.open(
            "w", encoding="utf-8", newline="\n"
        ) as handle:
            handle.write(rendered_pack_choices_history)

    return result


def _parse_args(argv: list[str]) -> argparse.Namespace:
    default_root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(
        description="Build deterministic dist/index.json and optional v2 release history for gen3-mod-hub."
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=default_root,
        help="Repository root directory (defaults to parent of scripts/).",
    )
    parser.add_argument(
        "--mods-dir",
        type=Path,
        default=None,
        help="Optional override path to the mods/ directory.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Legacy v1 output JSON path (defaults to <repo-root>/dist/index.json).",
    )
    parser.add_argument(
        "--v2-output",
        type=Path,
        default=None,
        help="Optional separate output path for v2 release history JSON.",
    )
    parser.add_argument(
        "--baseline",
        type=Path,
        default=None,
        help="Optional path to an external accepted v1 or v2 baseline catalog outside the repo.",
    )
    parser.add_argument(
        "--approved-origins",
        type=Path,
        default=None,
        help="Optional path to an external JSON mapping of approved mod IDs to canonical Git origins outside the repo.",
    )
    parser.add_argument(
        "--allow-withdrawal",
        action="append",
        default=[],
        metavar="MOD@VERSION",
        help="Explicitly authorize transitioning an accepted release to a withdrawn tombstone.",
    )
    parser.add_argument(
        "--packs",
        type=Path,
        default=None,
        help="Optional local opt-in path to a JSON array of candidate flat pack defaults.",
    )
    parser.add_argument(
        "--pack-baseline",
        type=Path,
        default=None,
        help="Optional external accepted pack baseline JSON path outside the candidate repository.",
    )
    parser.add_argument(
        "--pack-origins",
        type=Path,
        default=None,
        help="Optional external JSON mapping of approved pack IDs to HTTPS repository URLs outside the candidate repository.",
    )
    parser.add_argument(
        "--pack-advisory-output",
        type=Path,
        default=None,
        help="Optional separate opt-in output JSON path for the provisional pack advisory catalog.",
    )
    parser.add_argument(
        "--pack-choices",
        type=Path,
        default=None,
        help="Optional local opt-in path to a JSON array of candidate nested pack choices.",
    )
    parser.add_argument(
        "--pack-choices-history",
        type=Path,
        default=None,
        help="Optional external accepted pack choices history JSON path outside the candidate repository.",
    )
    parser.add_argument(
        "--pack-choices-origins",
        type=Path,
        default=None,
        help="Optional external JSON mapping of approved nested pack IDs to HTTPS repository URLs outside the candidate repository.",
    )
    parser.add_argument(
        "--pack-choices-advisory-output",
        type=Path,
        default=None,
        help="Optional separate opt-in output JSON path for the provisional nested pack choices advisory catalog.",
    )
    parser.add_argument(
        "--pack-choices-history-output",
        type=Path,
        default=None,
        help="Optional separate opt-in output JSON path for validated accepted nested pack choices history.",
    )
    parser.add_argument(
        "--submission",
        type=Path,
        default=None,
        help="Optional local opt-in path to a generated technical submission JSON claim.",
    )
    parser.add_argument(
        "--submission-author-input",
        type=Path,
        default=None,
        help="Optional local path to hub-submission.json paired with --submission.",
    )
    parser.add_argument(
        "--submission-repository",
        type=str,
        default=None,
        help="Reviewed HTTPS Git repository URL paired with --submission.",
    )
    parser.add_argument(
        "--submission-commit",
        type=str,
        default=None,
        help="Reviewed 40-character Git commit SHA paired with --submission.",
    )
    parser.add_argument(
        "--submission-subdir",
        type=str,
        default=None,
        help="Optional relative POSIX subdirectory inside the reviewed repository paired with --submission.",
    )
    parser.add_argument(
        "--submission-source",
        action="append",
        nargs=2,
        metavar=("URL", "GIT_DIR"),
        default=[],
        help="Reviewed local bare/non-bare Git directory mapping paired with --submission.",
    )
    parser.add_argument(
        "--submission-mod-metadata",
        type=Path,
        default=None,
        help="Optional human metadata JSON for introducing a new mod via --submission.",
    )
    parser.add_argument(
        "--verify-source",
        action="append",
        nargs=2,
        metavar=("URL", "GIT_DIR"),
        default=[],
        help="Opt-in read-only local Git source mapping for verifying active v2 releases against --baseline.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    submission_sources, submission_source_error = _parse_source_pairs(
        args.submission_source, "--submission-source"
    )
    if submission_source_error is not None:
        print(submission_source_error, file=sys.stderr)
        return 1

    verify_sources, verify_source_error = _parse_source_pairs(
        args.verify_source, "--verify-source"
    )
    if verify_source_error is not None:
        print(verify_source_error, file=sys.stderr)
        return 1

    output_path = args.output or (args.repo_root.resolve() / "dist" / "index.json")
    result = build_index(
        args.repo_root,
        output_path,
        args.mods_dir,
        v2_output_path=args.v2_output,
        baseline_path=args.baseline,
        allowed_withdrawals=tuple(args.allow_withdrawal),
        approved_origins_path=args.approved_origins,
        packs_path=args.packs,
        pack_baseline_path=args.pack_baseline,
        pack_origins_path=args.pack_origins,
        pack_advisory_output_path=args.pack_advisory_output,
        pack_choices_path=args.pack_choices,
        pack_choices_history_path=args.pack_choices_history,
        pack_choices_origins_path=args.pack_choices_origins,
        pack_choices_advisory_output_path=args.pack_choices_advisory_output,
        pack_choices_history_output_path=args.pack_choices_history_output,
        submission_path=args.submission,
        submission_author_input_path=args.submission_author_input,
        submission_repository=args.submission_repository,
        submission_commit=args.submission_commit,
        submission_subdir=args.submission_subdir,
        submission_sources=submission_sources,
        submission_mod_metadata_path=args.submission_mod_metadata,
        verify_sources=verify_sources,
    )
    if not result.is_valid:
        for error in result.errors:
            print(error.format_line(), file=sys.stderr)
        print(
            f"Index build aborted: {len(result.errors)} validation error(s).",
            file=sys.stderr,
        )
        return 1

    for exclusion in result.legacy_exclusions:
        print(f"Legacy v1 exclusion: {exclusion}", file=sys.stderr)

    if (
        (
            args.pack_choices_advisory_output is not None
            or args.pack_choices_history_output is not None
        )
        and result.pack_choices_advisory is not None
    ):
        extras: list[str] = []
        if args.v2_output is not None:
            extras.append(f"{args.v2_output} ({len(result.history.mods)} v2 mod(s))")
        if args.pack_advisory_output is not None and result.pack_advisory is not None:
            extras.append(
                f"{args.pack_advisory_output} ({len(result.pack_advisory.packs)} pack release(s))"
            )
        if args.pack_choices_advisory_output is not None:
            extras.append(
                f"{args.pack_choices_advisory_output} "
                f"({len(result.pack_choices_advisory.packs)} nested pack release(s))"
            )
        if args.pack_choices_history_output is not None:
            extras.append(
                f"{args.pack_choices_history_output} "
                f"({len(result.pack_choices_advisory.packs)} accepted nested pack release(s))"
            )
        print(
            f"Built {output_path} ({len(result.manifests)} v1 mod(s)), "
            + ", ".join(extras)
            + "."
        )
    elif args.pack_advisory_output is not None and result.pack_advisory is not None:
        v2_part = (
            f", {args.v2_output} ({len(result.history.mods)} v2 mod(s))"
            if args.v2_output is not None
            else ""
        )
        print(
            f"Built {output_path} ({len(result.manifests)} v1 mod(s)){v2_part}, and "
            f"{args.pack_advisory_output} ({len(result.pack_advisory.packs)} pack release(s))."
        )
    elif args.v2_output is not None:
        print(
            f"Built {output_path} ({len(result.manifests)} v1 mod(s)) and "
            f"{args.v2_output} ({len(result.history.mods)} v2 mod(s))."
        )
    else:
        print(f"Built {output_path} with {len(result.manifests)} mod(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
