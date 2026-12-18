from __future__ import annotations

import ast
import copy
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from scripts.check_pack_choices import (
    ADVISORY_CHOICES_FORMAT,
    ADVISORY_CHOICES_FORMAT_VERSION,
    CANDIDATE_AUTHORITY_KEYS,
    CHOICE_ALLOWED_KEYS,
    CHOICE_REQUIRED_KEYS,
    DEFAULT_IMPLICIT_CHOICE_ID,
    DYNAMIC_CHOICE_KEYS,
    HISTORY_CHOICE_ALLOWED_KEYS,
    HISTORY_CHOICE_REQUIRED_KEYS,
    HISTORY_NESTED_PIN_ALLOWED_KEYS,
    HISTORY_NESTED_PIN_REQUIRED_KEYS,
    HISTORY_PACK_ALLOWED_KEYS,
    HISTORY_PACK_REQUIRED_KEYS,
    HISTORY_ROOT_ALLOWED_KEYS,
    HISTORY_ROOT_REQUIRED_KEYS,
    MAX_ADVISORY_BYTES,
    MAX_ADVISORY_MODS,
    MAX_ADVISORY_PACKS,
    MAX_ALLOWED_SETTINGS,
    MAX_CHOICE_LABEL_LENGTH,
    MAX_CHOICES_PER_PACK,
    MAX_EXCLUSIONS,
    MAX_INT64,
    MAX_MUTUALLY_EXCLUSIVE_GROUP_SIZE,
    MAX_MUTUALLY_EXCLUSIVE_GROUPS,
    MAX_NESTED_PINS,
    MAX_NESTED_SETTINGS_GROUPS,
    MAX_REPOSITORY_LENGTH,
    MAX_RESOLVED_MEMBERS,
    MIN_INT64,
    MIN_REPOSITORY_LENGTH,
    MOD_ALLOWED_KEYS,
    MOD_PIN_ALLOWED_KEYS,
    MOD_PIN_REQUIRED_KEYS,
    MOD_REQUIRED_KEYS,
    NESTED_PACK_PIN_ALLOWED_KEYS,
    NESTED_PACK_PIN_REQUIRED_KEYS,
    ORIGIN_ALLOWED_KEYS,
    ORIGIN_REQUIRED_KEYS,
    PACK_ALLOWED_KEYS,
    PACK_REQUIRED_KEYS,
    check_pack_choices,
    load_external_choices_history,
    parse_accepted_choices_history,
    reviewed_mods_from_v2_history,
)
from scripts.check_pack_default import (
    ENTITY_KIND_MOD,
    ENTITY_KIND_PACK,
    MAX_PACK_MEMBERS,
    MAX_PRESET_KEY_LENGTH,
    MAX_PRESET_VALUE_LENGTH,
    MAX_PRESETS,
    MAX_VERSION_LENGTH,
    RESERVED_PROFILE_SETTING_PREFIX,
)
from scripts.validate_hub import (
    MAX_AUTHOR_LENGTH,
    MAX_AUTHORS,
    MAX_DESCRIPTION_LENGTH,
    MAX_ID_LENGTH,
    MAX_NAME_LENGTH,
    MAX_SUBDIR_LENGTH,
    RESERVED_MOD_IDS,
)
from tests.test_pack_choices import (
    CORE_COMMIT_V1,
    JUNIPER_PACK_REPO,
    OPTIONAL_COMMIT_V1,
    make_accepted_juniper_history,
    make_juniper_bonus_pack,
    make_juniper_core_pack,
    make_juniper_pack,
    make_juniper_reviewed_mods,
    make_nested_pack_pin,
)

from tests.test_pack_choices_integration import make_juniper_v2_history_dict

REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = REPO_ROOT / "schemas" / "hub-pack-choices.v1.schema.json"
CHECKER_SOURCE_PATH = REPO_ROOT / "scripts" / "check_pack_choices.py"

STRUCTURAL_ONLY_ERROR_CODES = frozenset(
    {
        "dynamic_choice_forbidden",
        "empty_value",
        "invalid_authors",
        "invalid_choices",
        "invalid_commit",
        "invalid_id",
        "invalid_kind",
        "invalid_members",
        "invalid_mutually_exclusive",
        "invalid_requires",
        "invalid_setting_key",
        "invalid_settings",
        "invalid_sha256",
        "invalid_subdir",
        "invalid_text",
        "invalid_type",
        "missing_key",
        "nested_setting_forbidden",
        "reserved_id",
        "self_claimed_authority",
        "shadow_mods_forbidden",
        "too_many_choices",
        "too_many_items",
        "too_many_members",
        "too_many_mods",
        "too_many_nested_pins",
        "too_many_packs",
        "too_many_settings",
        "unknown_key",
        "unsupported_format",
    }
)


def _json_type_matches(expected_type: str, value: object) -> bool:
    if expected_type == "object":
        return isinstance(value, dict)
    if expected_type == "array":
        return isinstance(value, list)
    if expected_type == "string":
        return isinstance(value, str)
    if expected_type == "boolean":
        return isinstance(value, bool)
    if expected_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected_type == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected_type == "null":
        return value is None
    raise AssertionError(f"Unsupported JSON Schema type: {expected_type!r}")


def _strict_json_equal(left: object, right: object) -> bool:
    if type(left) is bool or type(right) is bool:
        return type(left) is type(right) and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return left == right
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(
            _strict_json_equal(a, b) for a, b in zip(left, right)
        )
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(
            _strict_json_equal(left[key], right[key]) for key in left
        )
    return type(left) is type(right) and left == right


def _resolve_ref(root_schema: dict[str, object], ref: str) -> dict[str, object]:
    if not ref.startswith("#/"):
        raise AssertionError(f"External or non-pointer $ref unsupported offline: {ref!r}")
    current: object = root_schema
    for part in ref[2:].split("/"):
        assert isinstance(current, dict), f"Invalid $ref path: {ref!r}"
        current = current[part]
    assert isinstance(current, dict), f"$ref target must be an object: {ref!r}"
    return current


def _validate_against_schema(
    value: object,
    schema: dict[str, object],
    root_schema: dict[str, object],
    path: str = "$",
) -> list[str]:
    errors: list[str] = []

    if "$ref" in schema:
        ref = schema["$ref"]
        assert isinstance(ref, str)
        errors.extend(
            _validate_against_schema(value, _resolve_ref(root_schema, ref), root_schema, path)
        )

    if "const" in schema and not _strict_json_equal(value, schema["const"]):
        errors.append(f"{path}: expected const {schema['const']!r}, got {value!r}")

    if "enum" in schema:
        enum_values = schema["enum"]
        assert isinstance(enum_values, list)
        if not any(_strict_json_equal(value, item) for item in enum_values):
            errors.append(f"{path}: value {value!r} not in enum")

    if "type" in schema:
        expected_type = schema["type"]
        assert isinstance(expected_type, str)
        if not _json_type_matches(expected_type, value):
            errors.append(f"{path}: expected type {expected_type!r}, got {type(value).__name__}")
            return errors

    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append(f"{path}: length {len(value)} < minLength {schema['minLength']}")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errors.append(f"{path}: length {len(value)} > maxLength {schema['maxLength']}")
        if "pattern" in schema:
            pattern = schema["pattern"]
            assert isinstance(pattern, str)
            if re.search(pattern, value) is None:
                errors.append(f"{path}: string {value!r} does not match pattern {pattern!r}")

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: value {value} < minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: value {value} > maximum {schema['maximum']}")

    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(f"{path}: {len(value)} items < minItems {schema['minItems']}")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{path}: {len(value)} items > maxItems {schema['maxItems']}")
        if schema.get("uniqueItems") is True:
            for index, item in enumerate(value):
                for earlier in value[:index]:
                    if _strict_json_equal(earlier, item):
                        errors.append(f"{path}[{index}]: duplicate item {item!r}")
                        break
        if "items" in schema:
            item_schema = schema["items"]
            assert isinstance(item_schema, dict)
            for index, item in enumerate(value):
                errors.extend(
                    _validate_against_schema(item, item_schema, root_schema, f"{path}[{index}]")
                )

    if isinstance(value, dict):
        if "minProperties" in schema and len(value) < schema["minProperties"]:
            errors.append(f"{path}: {len(value)} props < minProperties {schema['minProperties']}")
        if "maxProperties" in schema and len(value) > schema["maxProperties"]:
            errors.append(f"{path}: {len(value)} props > maxProperties {schema['maxProperties']}")
        if "required" in schema:
            required = schema["required"]
            assert isinstance(required, list)
            for key in required:
                if key not in value:
                    errors.append(f"{path}: missing required key {key!r}")
        if "propertyNames" in schema:
            prop_name_schema = schema["propertyNames"]
            assert isinstance(prop_name_schema, dict)
            for key in value:
                errors.extend(
                    _validate_against_schema(key, prop_name_schema, root_schema, f"{path}<key:{key}>")
                )
        properties = schema.get("properties", {})
        assert isinstance(properties, dict)
        for key, prop_schema in properties.items():
            if key in value:
                assert isinstance(prop_schema, dict)
                errors.extend(
                    _validate_against_schema(value[key], prop_schema, root_schema, f"{path}.{key}")
                )
        if "additionalProperties" in schema:
            additional = schema["additionalProperties"]
            for key, item in value.items():
                if key in properties:
                    continue
                if additional is False:
                    errors.append(f"{path}: unexpected additional property {key!r}")
                elif isinstance(additional, dict):
                    errors.extend(
                        _validate_against_schema(item, additional, root_schema, f"{path}.{key}")
                    )

    if "allOf" in schema:
        subschemas = schema["allOf"]
        assert isinstance(subschemas, list)
        for subschema in subschemas:
            assert isinstance(subschema, dict)
            errors.extend(_validate_against_schema(value, subschema, root_schema, path))

    if "anyOf" in schema:
        subschemas = schema["anyOf"]
        assert isinstance(subschemas, list)
        if not any(
            not _validate_against_schema(value, subschema, root_schema, path)
            for subschema in subschemas
            if isinstance(subschema, dict)
        ):
            errors.append(f"{path}: value did not match anyOf")

    if "oneOf" in schema:
        subschemas = schema["oneOf"]
        assert isinstance(subschemas, list)
        match_count = sum(
            1
            for subschema in subschemas
            if isinstance(subschema, dict)
            and not _validate_against_schema(value, subschema, root_schema, path)
        )
        if match_count != 1:
            errors.append(f"{path}: expected exactly 1 oneOf match, got {match_count}")

    if "not" in schema:
        negated = schema["not"]
        assert isinstance(negated, dict)
        if not _validate_against_schema(value, negated, root_schema, path):
            errors.append(f"{path}: value unexpectedly matched 'not' schema")

    if "if" in schema:
        condition = schema["if"]
        assert isinstance(condition, dict)
        if not _validate_against_schema(value, condition, root_schema, path):
            if "then" in schema:
                then_schema = schema["then"]
                assert isinstance(then_schema, dict)
                errors.extend(_validate_against_schema(value, then_schema, root_schema, path))
        elif "else" in schema:
            else_schema = schema["else"]
            assert isinstance(else_schema, dict)
            errors.extend(_validate_against_schema(value, else_schema, root_schema, path))

    return errors


def _extract_checker_symbols() -> tuple[set[str], set[str]]:
    tree = ast.parse(CHECKER_SOURCE_PATH.read_text(encoding="utf-8"))
    functions: set[str] = set()
    error_codes: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            functions.add(node.name)
            alternatives = {
                item.targets[0].id: item.value
                for item in ast.walk(node)
                if isinstance(item, ast.Assign) and isinstance(item.targets[0], ast.Name)
                and isinstance(item.value, ast.IfExp)
            }
            for call in ast.walk(node):
                if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name):
                    continue
                if call.func.id != "PackChoiceValidationError" or len(call.args) < 2:
                    continue
                code = call.args[1]
                if isinstance(code, ast.Name):
                    code = alternatives[code.id]
                if isinstance(code, ast.Attribute) and ast.unparse(code) == "boundary_error.code":
                    # The external path checker returns a ValidationError verbatim.
                    boundary = ast.parse((REPO_ROOT / "scripts/validate_hub.py").read_text(encoding="utf-8"))
                    helper = next(fn for fn in boundary.body if isinstance(fn, ast.FunctionDef)
                                  and fn.name == "check_external_baseline_path")
                    for result in ast.walk(helper):
                        if isinstance(result, ast.Call) and ast.unparse(result.func) == "ValidationError":
                            error_codes.add(ast.literal_eval(result.args[1]))
                elif isinstance(code, ast.JoinedStr):
                    # Cross-checks forward the flat validator's own diagnostic namespace.
                    if not (
                        len(code.values) == 2 and isinstance(code.values[0], ast.Constant)
                        and code.values[0].value == "flat_default_"
                        and isinstance(code.values[1], ast.FormattedValue)
                        and ast.unparse(code.values[1].value) in {"baseline_error.code", "flat_error.code"}
                    ):
                        raise AssertionError(f"Unmapped dynamic diagnostic: {ast.unparse(code)}")
                elif isinstance(code, ast.IfExp):
                    error_codes.update((ast.literal_eval(code.body), ast.literal_eval(code.orelse)))
                else:
                    error_codes.add(ast.literal_eval(code))
    return functions, error_codes


def _extract_test_methods(rel_path: str) -> dict[str, set[str]]:
    tree = ast.parse((REPO_ROOT / rel_path).read_text(encoding="utf-8"))
    methods: dict[str, set[str]] = {}
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            for member in node.body:
                if isinstance(member, ast.FunctionDef):
                    methods[f"{node.name}::{member.name}"] = {
                        term.value for term in ast.walk(member)
                        if isinstance(term, ast.Constant) and isinstance(term.value, str)
                    }
    return methods


class PackChoicesSchemaDriftTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        with SCHEMA_PATH.open("r", encoding="utf-8") as handle:
            cls.schema: dict[str, object] = json.load(handle)
        cls.defs: dict[str, dict[str, object]] = cls.schema["$defs"]  # type: ignore[assignment]

    def _assert_object_contract(
        self,
        object_schema: dict[str, object],
        expected_required: frozenset[str],
        expected_allowed: frozenset[str],
    ) -> None:
        self.assertEqual(object_schema["type"], "object")
        self.assertIs(object_schema["additionalProperties"], False)
        self.assertEqual(set(object_schema["required"]), set(expected_required))  # type: ignore[arg-type]
        self.assertEqual(set(object_schema["properties"]), set(expected_allowed))  # type: ignore[arg-type]

    def test_schema_header_and_provisional_status_remain_locked(self) -> None:
        self.assertEqual(
            self.schema["$schema"], "https://json-schema.org/draft/2020-12/schema"
        )
        self.assertEqual(
            self.schema["$id"],
            "https://github.com/xpelch/gen3-mod-hub/schemas/hub-pack-choices.v1.schema.json",
        )
        props = self.schema["properties"]
        assert isinstance(props, dict)
        self.assertEqual(props["format"]["const"], ADVISORY_CHOICES_FORMAT)
        self.assertEqual(props["format_version"]["const"], ADVISORY_CHOICES_FORMAT_VERSION)
        self.assertIs(props["provisional"]["const"], True)

        for output_def_name in ("advisoryCatalogOutput", "acceptedHistoryOutput"):
            output_def = self.defs[output_def_name]
            self.assertIn("provisional", output_def["required"])  # type: ignore[operator]
            self.assertIs(output_def["properties"]["provisional"]["const"], True)  # type: ignore[index]

    def test_object_key_sets_match_check_pack_choices_constants(self) -> None:
        self._assert_object_contract(
            self.schema, HISTORY_ROOT_REQUIRED_KEYS, HISTORY_ROOT_ALLOWED_KEYS
        )
        self._assert_object_contract(
            self.defs["historyPack"], HISTORY_PACK_REQUIRED_KEYS, HISTORY_PACK_ALLOWED_KEYS
        )
        self._assert_object_contract(
            self.defs["historyChoice"],
            HISTORY_CHOICE_REQUIRED_KEYS,
            HISTORY_CHOICE_ALLOWED_KEYS,
        )
        self._assert_object_contract(
            self.defs["historyNestedPin"],
            HISTORY_NESTED_PIN_REQUIRED_KEYS,
            HISTORY_NESTED_PIN_ALLOWED_KEYS,
        )
        self._assert_object_contract(
            self.defs["historyReviewedMod"], MOD_REQUIRED_KEYS, MOD_ALLOWED_KEYS
        )
        self._assert_object_contract(
            self.defs["reviewedOrigin"], ORIGIN_REQUIRED_KEYS, ORIGIN_ALLOWED_KEYS
        )
        self._assert_object_contract(
            self.defs["modPin"], MOD_PIN_REQUIRED_KEYS, MOD_PIN_ALLOWED_KEYS
        )
        self._assert_object_contract(
            self.defs["nestedPackPin"],
            NESTED_PACK_PIN_REQUIRED_KEYS,
            NESTED_PACK_PIN_ALLOWED_KEYS,
        )
        self._assert_object_contract(
            self.defs["choiceDefinition"], CHOICE_REQUIRED_KEYS, CHOICE_ALLOWED_KEYS
        )
        self._assert_object_contract(
            self.defs["candidatePack"], PACK_REQUIRED_KEYS, PACK_ALLOWED_KEYS
        )
        self._assert_object_contract(
            self.defs["advisoryCatalogOutput"],
            frozenset({"format", "format_version", "provisional", "mods", "packs"}),
            frozenset({"format", "format_version", "provisional", "mods", "packs"}),
        )
        self._assert_object_contract(
            self.defs["acceptedHistoryOutput"],
            frozenset({"format", "format_version", "provisional", "approved_origins", "packs"}),
            frozenset({"format", "format_version", "provisional", "approved_origins", "packs"}),
        )

    def test_bounds_enums_and_forbidden_sets_match_validators(self) -> None:
        self.assertEqual(self.defs["slug"]["maxLength"], MAX_ID_LENGTH)
        self.assertEqual(set(self.defs["slug"]["not"]["enum"]), set(RESERVED_MOD_IDS))  # type: ignore[index]
        self.assertEqual(self.defs["canonicalVersion"]["maxLength"], MAX_VERSION_LENGTH)
        self.assertEqual(self.defs["repositoryUrl"]["minLength"], MIN_REPOSITORY_LENGTH)
        self.assertEqual(self.defs["repositoryUrl"]["maxLength"], MAX_REPOSITORY_LENGTH)
        self.assertEqual(self.defs["subdir"]["maxLength"], MAX_SUBDIR_LENGTH)
        self.assertEqual(self.defs["nonEmptyControlFreeName"]["maxLength"], MAX_NAME_LENGTH)
        self.assertEqual(
            self.defs["nonEmptyControlFreeDescription"]["maxLength"], MAX_DESCRIPTION_LENGTH
        )
        self.assertEqual(
            self.defs["nonEmptyControlFreeLabel"]["maxLength"], MAX_CHOICE_LABEL_LENGTH
        )
        self.assertEqual(self.defs["authors"]["maxItems"], MAX_AUTHORS)
        self.assertEqual(self.defs["authors"]["items"]["maxLength"], MAX_AUTHOR_LENGTH)  # type: ignore[index]

        self.assertEqual(
            set(self.defs["forbiddenSettingKey"]["enum"]),  # type: ignore[arg-type]
            set(CANDIDATE_AUTHORITY_KEYS | DYNAMIC_CHOICE_KEYS),
        )
        self.assertEqual(self.defs["presetKey"]["maxLength"], MAX_PRESET_KEY_LENGTH)
        self.assertEqual(self.defs["allowedSettingKey"]["maxLength"], MAX_PRESET_KEY_LENGTH)
        self.assertIn(
            f"^{re.escape(RESERVED_PROFILE_SETTING_PREFIX)}",
            self.defs["allowedSettingKey"]["not"]["anyOf"][1]["pattern"],  # type: ignore[index]
        )

        int_branch = self.defs["presetValue"]["oneOf"][1]  # type: ignore[index]
        str_branch = self.defs["presetValue"]["oneOf"][2]  # type: ignore[index]
        self.assertEqual(int_branch["minimum"], MIN_INT64)
        self.assertEqual(int_branch["maximum"], MAX_INT64)
        self.assertEqual(str_branch["maxLength"], MAX_PRESET_VALUE_LENGTH)

        self.assertEqual(self.defs["flatSettings"]["maxProperties"], MAX_PRESETS)
        self.assertEqual(self.defs["nestedSettings"]["maxProperties"], MAX_NESTED_SETTINGS_GROUPS)
        self.assertEqual(self.defs["approvedOriginsMap"]["maxProperties"], MAX_ADVISORY_PACKS)

        self.assertEqual(self.schema["properties"]["mods"]["maxItems"], MAX_ADVISORY_MODS)  # type: ignore[index]
        self.assertEqual(self.schema["properties"]["packs"]["maxItems"], MAX_ADVISORY_PACKS)  # type: ignore[index]
        self.assertEqual(
            self.defs["historyReviewedMod"]["properties"]["requires"]["maxItems"], MAX_PACK_MEMBERS  # type: ignore[index]
        )
        self.assertEqual(
            self.defs["historyReviewedMod"]["properties"]["required_features"]["maxItems"], 0  # type: ignore[index]
        )
        self.assertEqual(
            self.defs["historyChoice"]["properties"]["members"]["maxItems"], MAX_RESOLVED_MEMBERS  # type: ignore[index]
        )
        self.assertEqual(
            self.defs["historyChoice"]["properties"]["nested_pins"]["maxItems"], MAX_NESTED_PINS  # type: ignore[index]
        )
        self.assertEqual(
            self.defs["historyPack"]["properties"]["choices"]["maxItems"], MAX_CHOICES_PER_PACK  # type: ignore[index]
        )
        self.assertEqual(
            self.defs["candidatePack"]["properties"]["members"]["maxItems"], MAX_PACK_MEMBERS  # type: ignore[index]
        )
        self.assertEqual(
            self.defs["candidatePack"]["properties"]["choices"]["maxItems"], MAX_CHOICES_PER_PACK  # type: ignore[index]
        )
        self.assertEqual(
            self.defs["candidatePack"]["properties"]["excludes"]["maxItems"], MAX_EXCLUSIONS  # type: ignore[index]
        )
        self.assertEqual(
            self.defs["candidatePack"]["properties"]["mutually_exclusive"]["maxItems"],  # type: ignore[index]
            MAX_MUTUALLY_EXCLUSIVE_GROUPS,
        )
        self.assertEqual(
            self.defs["candidatePack"]["properties"]["mutually_exclusive"]["items"]["maxItems"],  # type: ignore[index]
            MAX_MUTUALLY_EXCLUSIVE_GROUP_SIZE,
        )
        self.assertEqual(
            self.defs["candidatePack"]["properties"]["allowed_settings"]["maxItems"],  # type: ignore[index]
            MAX_ALLOWED_SETTINGS,
        )
        self.assertEqual(
            self.defs["candidatePack"]["else"]["properties"]["default_choice"]["const"],  # type: ignore[index]
            DEFAULT_IMPLICIT_CHOICE_ID,
        )
        self.assertEqual(self.defs["modPin"]["properties"]["kind"]["const"], ENTITY_KIND_MOD)  # type: ignore[index]
        self.assertEqual(
            self.defs["nestedPackPin"]["properties"]["kind"]["const"], ENTITY_KIND_PACK  # type: ignore[index]
        )

    def test_all_schema_regexes_compile_and_match_boundary_samples(self) -> None:
        def walk_patterns(node: object, path: str = "$") -> None:
            if isinstance(node, dict):
                if "pattern" in node:
                    pattern = node["pattern"]
                    self.assertIsInstance(pattern, str, path)
                    re.compile(pattern)
                for key, value in node.items():
                    walk_patterns(value, f"{path}.{key}")
            elif isinstance(node, list):
                for index, item in enumerate(node):
                    walk_patterns(item, f"{path}[{index}]")

        walk_patterns(self.schema)

        for valid_subdir in (".", "packs/juniper", "a/.hidden", "a/b..c", "mod-1_a"):
            self.assertEqual(
                _validate_against_schema(valid_subdir, self.defs["subdir"], self.schema),
                [],
                valid_subdir,
            )
        for bad_subdir in ("..", "./a", "a/.", "a/../b", "/a", "a/", "a//b", "a\\b", "C:/a"):
            self.assertTrue(
                _validate_against_schema(bad_subdir, self.defs["subdir"], self.schema),
                bad_subdir,
            )

        for valid_url in (
            JUNIPER_PACK_REPO,
            "https://example.invalid/reviewed.git",
            "https://127.0.0.1:8443/repo",
        ):
            self.assertEqual(
                _validate_against_schema(valid_url, self.defs["repositoryUrl"], self.schema),
                [],
                valid_url,
            )
        for bad_url in (
            "http://example.invalid/repo",
            "https://user:pass@example.invalid/repo",
            "https://example.invalid/repo?ref=main",
            "https://example.invalid/repo#frag",
            "https://example.invalid/repo/",
            "https://example.invalid/../repo",
            "https://Example.Invalid/repo",
            "https://example.invalid:0/repo",
        ):
            self.assertTrue(
                _validate_against_schema(bad_url, self.defs["repositoryUrl"], self.schema),
                bad_url,
            )

        for bad_text in ("", "   ", "bad\nline", "bad\tline", "bad\x00byte", "bad\x7fdel"):
            self.assertTrue(
                _validate_against_schema(
                    bad_text, self.defs["nonEmptyControlFreeName"], self.schema
                ),
                repr(bad_text),
            )

    def test_history_rejects_duplicate_member_and_nested_pins(self) -> None:
        for field, expected in (("members", "duplicate_member"), ("nested_pins", "duplicate_nested_pin")):
            with self.subTest(field=field):
                history = make_accepted_juniper_history()
                packs = [pack.to_advisory_dict() for pack in history.packs]
                parent = next(pack for pack in packs if pack["id"] == "juniper-pack")
                choice = next(item for item in parent["choices"] if item["id"] == "expanded")
                choice[field].append(copy.deepcopy(choice[field][0]))
                parsed, errors = parse_accepted_choices_history(
                    {"packs": packs, "approved_origins": history.origin_map()}
                )
                self.assertIsNone(parsed)
                self.assertIn(expected, {error.code for error in errors})

    def test_duplicate_choice_id(self) -> None:
        pack = make_juniper_pack()
        pack["choices"].append(copy.deepcopy(pack["choices"][0]))
        self.assertIn("duplicate_choice", self._errors_for(pack))

    def test_duplicate_release_keys(self) -> None:
        mods = make_juniper_reviewed_mods()
        core = make_juniper_core_pack()
        duplicate_mod = check_pack_choices([*mods, mods[0]], [core])
        duplicate_pack = check_pack_choices(mods, [core, core])
        self.assertIn("duplicate_mod_release", {e.code for e in duplicate_mod.errors})
        self.assertIn("duplicate_pack_release", {e.code for e in duplicate_pack.errors})
        history = make_juniper_v2_history_dict()
        history["mods"].append(copy.deepcopy(history["mods"][0]))
        extracted = reviewed_mods_from_v2_history(history)
        self.assertIn("duplicate_mod_id", {e.code for e in extracted.errors})

    def test_pack_cannot_reuse_a_mod_id(self) -> None:
        pack = make_juniper_core_pack()
        pack["id"] = "juniper-shared"
        self.assertIn("identity_collision", self._errors_for(pack))

    def _errors_for(self, pack: dict[str, object]) -> set[str]:
        result = check_pack_choices(make_juniper_reviewed_mods(), [pack])
        self.assertFalse(result.is_valid)
        self.assertIsNone(result.advisory_catalog)
        return {error.code for error in result.errors}

    def test_noncanonical_repository_port(self) -> None:
        for port in (443, 65536):
            with self.subTest(port=port):
                pack = make_juniper_core_pack()
                pack["reviewed_origin"]["repository"] = f"https://example.invalid:{port}/packs"
                self.assertIn("invalid_repository", self._errors_for(pack))

    def test_utf8_and_version_bounds(self) -> None:
        pack = make_juniper_core_pack()
        pack["name"] = "é" * (MAX_NAME_LENGTH // 2)
        self.assertTrue(check_pack_choices(make_juniper_reviewed_mods(), [pack]).is_valid)
        pack["name"] += "x"
        self.assertIn("value_too_long", self._errors_for(pack))
        self.assertIn("invalid_authors", self._errors_for(dict(make_juniper_core_pack(), authors=[])))
        overflow = dict(make_juniper_core_pack(), version=f"{2**64}.0.0")
        self.assertIn("invalid_version", self._errors_for(overflow))

    def test_external_and_rendered_size_budgets(self) -> None:
        self.assertEqual(MAX_ADVISORY_BYTES, 4 * 1024 * 1024)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "external.json"
            with path.open("wb") as stream:
                stream.truncate(MAX_ADVISORY_BYTES + 1)
            parsed, errors = load_external_choices_history(path)
            self.assertIsNone(parsed)
            self.assertIn("history_too_large", {e.code for e in errors})

        # Exercise the actual serializer at the boundary without a 4 MiB fixture.
        pack = make_juniper_core_pack()
        pack["name"] = "Juniper é"
        mods = make_juniper_reviewed_mods()
        catalog = check_pack_choices(mods, [pack]).advisory_catalog
        self.assertIsNotNone(catalog)
        size = len(catalog.render_json().encode("utf-8"))
        with patch("scripts.check_pack_choices.MAX_ADVISORY_BYTES", size):
            self.assertTrue(check_pack_choices(mods, [pack]).is_valid)
        with patch("scripts.check_pack_choices.MAX_ADVISORY_BYTES", size - 1):
            self.assertIn("advisory_size_exceeded", self._errors_for(pack))

    def test_semantic_constraint_mapping_stays_aligned_with_checker_and_tests(self) -> None:
        mappings = self.schema["x-semantic-constraints"]
        assert isinstance(mappings, list)
        checker_functions, checker_error_codes = _extract_checker_symbols()
        mapped_error_codes: set[str] = set()
        seen_ids: set[str] = set()
        test_methods_cache: dict[str, dict[str, set[str]]] = {}

        for entry in mappings:
            assert isinstance(entry, dict)
            constraint_id = entry["id"]
            self.assertNotIn(constraint_id, seen_ids)
            seen_ids.add(constraint_id)

            for func_name in entry["enforced_by"]:
                self.assertIn(func_name, checker_functions, f"{constraint_id}: {func_name}")
            for code in entry["error_codes"]:
                self.assertIn(code, checker_error_codes, f"{constraint_id}: {code}")
                mapped_error_codes.add(code)
            cited_literals: set[str] = set()
            for test_ref in entry["covered_by"]:
                rel_path, class_name, method_name = test_ref.split("::")
                if rel_path not in test_methods_cache:
                    test_methods_cache[rel_path] = _extract_test_methods(rel_path)
                self.assertIn(
                    f"{class_name}::{method_name}",
                    test_methods_cache[rel_path],
                    f"{constraint_id}: {test_ref}",
                )

                cited_literals.update(test_methods_cache[rel_path][f"{class_name}::{method_name}"])
            # Distinguish direct diagnostic probes from broader semantic examples.
            direct = set(entry["tested_codes"])
            self.assertTrue(direct, constraint_id)
            self.assertEqual(direct, cited_literals.intersection(entry["error_codes"]), constraint_id)

        unmapped_codes = checker_error_codes - STRUCTURAL_ONLY_ERROR_CODES - mapped_error_codes
        self.assertEqual(
            sorted(unmapped_codes),
            [],
            "Every non-structural PackChoiceValidationError code must be mapped in x-semantic-constraints",
        )

    def test_frozen_juniper_candidates_and_emitted_catalogs_validate_structurally(self) -> None:
        core_pack = make_juniper_core_pack()
        bonus_pack = make_juniper_bonus_pack()
        juniper_pack = make_juniper_pack()
        candidates = [core_pack, bonus_pack, juniper_pack]

        self.assertEqual(
            _validate_against_schema(candidates, self.defs["candidatePackArray"], self.schema),
            [],
        )

        result = check_pack_choices(make_juniper_reviewed_mods(), candidates)
        self.assertTrue(result.is_valid, [error.format_line() for error in result.errors])
        assert result.advisory_catalog is not None

        advisory_dict = result.advisory_catalog.to_dict()
        history_dict = result.advisory_catalog.to_accepted_history_dict()

        self.assertEqual(_validate_against_schema(advisory_dict, self.schema, self.schema), [])
        self.assertEqual(
            _validate_against_schema(
                advisory_dict, self.defs["advisoryCatalogOutput"], self.schema
            ),
            [],
        )
        self.assertEqual(_validate_against_schema(history_dict, self.schema, self.schema), [])
        self.assertEqual(
            _validate_against_schema(
                history_dict, self.defs["acceptedHistoryOutput"], self.schema
            ),
            [],
        )

    def test_structural_rejections_catch_contract_drift_and_provisional_downgrade(self) -> None:
        result = check_pack_choices(
            make_juniper_reviewed_mods(),
            [make_juniper_core_pack(), make_juniper_bonus_pack(), make_juniper_pack()],
        )
        self.assertTrue(result.is_valid)
        assert result.advisory_catalog is not None
        valid_history = result.advisory_catalog.to_accepted_history_dict()
        valid_advisory = result.advisory_catalog.to_dict()
        valid_pack = make_juniper_pack()

        non_provisional = copy.deepcopy(valid_history)
        non_provisional["provisional"] = False
        self.assertTrue(_validate_against_schema(non_provisional, self.schema, self.schema))

        with_extra_root = copy.deepcopy(valid_history)
        with_extra_root["unexpected"] = True
        self.assertTrue(_validate_against_schema(with_extra_root, self.schema, self.schema))

        advisory_with_origins = copy.deepcopy(valid_advisory)
        advisory_with_origins["approved_origins"] = {"juniper-pack": JUNIPER_PACK_REPO}
        self.assertTrue(
            _validate_against_schema(
                advisory_with_origins, self.defs["advisoryCatalogOutput"], self.schema
            )
        )

        nested_pin_in_history_members = copy.deepcopy(valid_history)
        nested_pin_in_history_members["packs"][2]["choices"][0]["members"].append(  # type: ignore[index]
            make_nested_pack_pin("juniper-core", commit=CORE_COMMIT_V1)
        )
        self.assertTrue(
            _validate_against_schema(nested_pin_in_history_members, self.schema, self.schema)
        )

        non_empty_features_in_history_mod = copy.deepcopy(valid_advisory)
        non_empty_features_in_history_mod["mods"][0]["required_features"] = [  # type: ignore[index]
            "content.format.3"
        ]
        self.assertTrue(
            _validate_against_schema(
                non_empty_features_in_history_mod,
                self.defs["advisoryCatalogOutput"],
                self.schema,
            )
        )

        pack_with_authority_key = copy.deepcopy(valid_pack)
        pack_with_authority_key["approved_origins"] = {"juniper-pack": JUNIPER_PACK_REPO}
        self.assertTrue(
            _validate_against_schema(
                pack_with_authority_key, self.defs["candidatePack"], self.schema
            )
        )

        pack_with_dynamic_setting = copy.deepcopy(valid_pack)
        pack_with_dynamic_setting["presets"]["options"] = True  # type: ignore[index]
        self.assertTrue(
            _validate_against_schema(
                pack_with_dynamic_setting, self.defs["candidatePack"], self.schema
            )
        )

        pack_choices_without_default = copy.deepcopy(valid_pack)
        del pack_choices_without_default["default_choice"]
        self.assertTrue(
            _validate_against_schema(
                pack_choices_without_default, self.defs["candidatePack"], self.schema
            )
        )

        flat_pack_empty_members = make_juniper_core_pack(members=[])
        self.assertTrue(
            _validate_against_schema(
                flat_pack_empty_members, self.defs["candidatePack"], self.schema
            )
        )

        flat_pack_custom_default = make_juniper_core_pack(
            extra_fields={"default_choice": "standard"}
        )
        self.assertTrue(
            _validate_against_schema(
                flat_pack_custom_default, self.defs["candidatePack"], self.schema
            )
        )

        pack_with_reserved_setting = make_juniper_core_pack(
            extra_fields={"allowed_settings": ["profile.kind"]}
        )
        self.assertTrue(
            _validate_against_schema(
                pack_with_reserved_setting, self.defs["candidatePack"], self.schema
            )
        )

        pack_with_reserved_id = make_juniper_core_pack()
        pack_with_reserved_id["id"] = "pokemon"
        self.assertTrue(
            _validate_against_schema(
                pack_with_reserved_id, self.defs["candidatePack"], self.schema
            )
        )

        pack_with_nested_preset = make_juniper_core_pack(
            presets={"nested": {"flag": True}}
        )
        self.assertTrue(
            _validate_against_schema(
                pack_with_nested_preset, self.defs["candidatePack"], self.schema
            )
        )
        history_bool_version = copy.deepcopy(valid_history)
        history_bool_version["format_version"] = True
        self.assertTrue(_validate_against_schema(history_bool_version, self.schema, self.schema))

        # Sanity: nested pack pin without explicit choice is valid on candidatePack.
        pack_optional_choice_pin = make_juniper_pack(
            choices=[
                {
                    "id": "standard",
                    "members": [
                        make_nested_pack_pin(
                            "juniper-bonus",
                            commit=OPTIONAL_COMMIT_V1,
                            subdir="packs/juniper-bonus",
                        )
                    ],
                    "settings": {},
                }
            ],
            default_choice="standard",
        )
        self.assertEqual(
            _validate_against_schema(
                pack_optional_choice_pin, self.defs["candidatePack"], self.schema
            ),
            [],
        )


if __name__ == "__main__":
    unittest.main()
