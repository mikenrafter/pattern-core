"""Pattern schema validation and precedence-aware registry loading."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from functools import cache
import json
from pathlib import Path
from typing import Any, Literal

from jsonschema import Draft202012Validator

from .languages import ensure_grammars_registered, smoke_root_for
from .types import (
    Advisory,
    PatternRecord,
    PatternValidationError,
    RoleSpec,
)


_PACKAGE_DIR = Path(__file__).resolve().parent
_SCHEMA_PATH = _PACKAGE_DIR / "schema" / "pattern.schema.json"
_BUILTIN_DIR = _PACKAGE_DIR / "patterns"


@cache
def _validator() -> Draft202012Validator:
    schema = json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def _fix_hint(err: Any) -> str:
    v = err.validator
    if v == "required":
        return "add the missing required field"
    if v == "additionalProperties":
        return "remove the unexpected property or move consumer metadata under 'ra'/'tq'"
    if v == "enum":
        return f"use one of {err.validator_value}"
    if v == "pattern":
        return f"match pattern {err.validator_value!r}"
    if v == "minimum":
        return f"set an integer >= {err.validator_value}"
    if v == "minLength":
        return "provide a non-empty string"
    if v == "oneOf":
        return "supply exactly one valid matcher shape (pattern, rule, variants, or declared_only)"
    return "adjust the value to satisfy pattern.schema.json"


def _single_config(spec: dict[str, Any]) -> dict[str, Any]:
    rule = {"pattern": spec["pattern"]} if "pattern" in spec else spec["rule"]
    cfg: dict[str, Any] = {"rule": rule}
    if "constraints" in spec:
        cfg["constraints"] = spec["constraints"]
    if "utils" in spec:
        cfg["utils"] = spec["utils"]
    return cfg


def matcher_configs(matcher: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    if matcher.get("declared_only") is True:
        return []
    if "variants" in matcher:
        return [(variant["id"], _single_config(variant)) for variant in matcher["variants"]]
    return [("default", _single_config(matcher))]


def _matcher_fix_hint(lang: str, detail: str) -> str:
    lower = detail.lower()
    if "kind" in lower and "invalid" in lower:
        return f"check tree-sitter node kind names for {lang!r}"
    if "regex" in lower:
        return "fix the regular expression syntax in the matcher rule"
    if "unknown field" in lower:
        return "use valid ast-grep rule keys (pattern, kind, regex, has, inside, all, any, not)"
    return f"fix the ast-grep matcher rule for {lang!r}"


def _compile_matcher(lang: str, matcher: dict[str, Any], source_label: str) -> list[str]:
    if lang == "dart_tq" and "dart_tq" not in ensure_grammars_registered():
        return []
    root = smoke_root_for(lang)
    problems: list[str] = []
    for variant_id, cfg in matcher_configs(matcher):
        try:
            root.find_all(config=cfg)
        except Exception as exc:
            lines = [ln.strip() for ln in str(exc).splitlines() if ln.strip()]
            detail = lines[-1] if lines else str(exc)
            loc = f"matchers.{lang}" if variant_id == "default" else f"matchers.{lang}.variants[{variant_id}]"
            problems.append(f"{source_label}: {loc}: {detail} (fix: {_matcher_fix_hint(lang, detail)})")
    return problems


def known_traits() -> dict[str, dict[str, str]]:
    """Traits a family of patterns may share, keyed by name; a pattern holds one as a `trait:<name>` tag."""
    path = Path(__file__).resolve().with_name("traits.json")
    return json.loads(path.read_text(encoding="utf-8"))["traits"]


def _validate_record(raw: Any, source_label: str) -> list[str]:
    if not isinstance(raw, dict):
        return [f"{source_label}: expected a JSON object (fix: wrap record fields in {{...}})"]
    problems: list[str] = []
    for err in sorted(_validator().iter_errors(raw), key=lambda e: list(e.path)):
        loc = ".".join(str(p) for p in err.path)
        prefix = f"{loc}: " if loc else ""
        problems.append(f"{source_label}: {prefix}{err.message} (fix: {_fix_hint(err)})")

    for tag in raw.get("tags", ()) if isinstance(raw.get("tags"), list) else ():
        if isinstance(tag, str) and tag.startswith("trait:") and tag[6:] not in known_traits():
            problems.append(f"{source_label}: tags: unknown trait {tag!r} (fix: use one of "
                            f"{sorted(known_traits())} or add it to pattern_core/traits.json)")

    matchers = raw.get("matchers")
    examples = raw.get("examples")
    polarity = raw.get("polarity")
    if isinstance(matchers, dict) and isinstance(examples, dict) and polarity in ("good", "bad", "advisory"):
        for lang, matcher in matchers.items():
            if not isinstance(matcher, dict) or matcher.get("declared_only") is True:
                continue
            if "variants" in matcher and isinstance(matcher["variants"], list):
                v_ids = [v.get("id") for v in matcher["variants"] if isinstance(v, dict)]
                if len(set(v_ids)) != len(v_ids):
                    problems.append(
                        f"{source_label}: matchers.{lang}.variants has duplicate variant IDs "
                        "(fix: give each variant a unique id)"
                    )
            lang_examples = examples.get(lang)
            if not isinstance(lang_examples, dict):
                problems.append(
                    f"{source_label}: missing examples.{lang} for matcher language {lang!r} "
                    f"(fix: add examples.{lang} with positive and negative samples)"
                )
                continue
            if polarity in ("bad", "advisory"):
                if not lang_examples.get("bad"):
                    problems.append(
                        f"{source_label}: examples.{lang}.bad is required for polarity {polarity!r} "
                        "(fix: add at least one bad example)"
                    )
                if not lang_examples.get("good"):
                    problems.append(
                        f"{source_label}: examples.{lang}.good is required for polarity {polarity!r} "
                        "(fix: add at least one good example)"
                    )
            elif polarity == "good":
                if not lang_examples.get("good"):
                    problems.append(
                        f"{source_label}: examples.{lang}.good is required for polarity 'good' "
                        "(fix: add at least one positive witness example)"
                    )
                if not lang_examples.get("non_match"):
                    problems.append(
                        f"{source_label}: examples.{lang}.non_match is required for polarity 'good' "
                        "(fix: add at least one counterexample)"
                    )

    if not problems and isinstance(matchers, dict):
        for lang, matcher in matchers.items():
            if isinstance(matcher, dict) and matcher.get("declared_only") is not True:
                problems.extend(_compile_matcher(lang, matcher, source_label))
    return problems


def _build_record(raw: dict[str, Any], dictionary: str, source: str) -> PatternRecord:
    adv = raw["advisory"]
    roles = tuple(
        RoleSpec(name=r["name"], does=r["does"], note=r.get("note"))
        for r in raw.get("roles", ())
    )
    return PatternRecord(
        id=raw["id"],
        version=raw["version"],
        name=raw["name"],
        domain=raw["domain"],
        polarity=raw["polarity"],
        default_level=raw["default_level"],
        tags=tuple(raw.get("tags", ())),
        claim=raw["claim"],
        rationale=raw.get("rationale"),
        source_meta=raw.get("source"),
        epistemic_limit=raw["epistemic_limit"],
        advisory=Advisory(
            summary=adv["summary"],
            rework=tuple(adv["rework"]),
            gaming=adv.get("gaming"),
            allowed_when=adv.get("allowed_when"),
        ),
        roles=roles,
        matchers=raw["matchers"],
        examples=raw["examples"],
        dictionary=dictionary,
        source=source,
        ra=raw.get("ra"),
        tq=raw.get("tq"),
    )


def _expand_json_paths(location: Path | Sequence[Path]) -> list[Path]:
    items = [location] if isinstance(location, (str, Path)) else list(location)
    files: list[Path] = []
    for item in items:
        p = Path(item)
        if not p.exists():
            raise PatternValidationError([f"{p}: path does not exist (fix: check the pattern file or directory path)"])
        if p.is_dir():
            files.extend(sorted(p.rglob("*.json")))
        else:
            files.append(p)
    return files


def _load_layer(
    location: Path | Sequence[Path],
    dictionary: str,
    *,
    builtin_source_label: bool = False,
) -> list[PatternRecord]:
    problems: list[str] = []
    records: list[PatternRecord] = []
    seen_ids: dict[str, str] = {}

    for path in _expand_json_paths(location):
        label = str(path)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            problems.append(f"{label}: failed to parse JSON ({exc}) (fix: ensure valid UTF-8 JSON)")
            continue

        if isinstance(data, dict) and "patterns" in data:
            if data.get("schema") != 1 or not isinstance(data.get("patterns"), list):
                problems.append(
                    f"{label}: bundle must declare schema=1 and a 'patterns' array "
                    "(fix: set schema: 1 and patterns: [...])"
                )
                continue
            extra_keys = set(data.keys()) - {"schema", "name", "patterns"}
            if extra_keys:
                problems.append(
                    f"{label}: unexpected bundle keys {sorted(extra_keys)} "
                    "(fix: keep only schema, name, and patterns)"
                )
                continue
            entries = [(f"{label}#patterns[{idx}]", item) for idx, item in enumerate(data["patterns"])]
        else:
            entries = [(label, data)]

        for entry_label, item in entries:
            entry_problems = _validate_record(item, entry_label)
            if entry_problems:
                problems.extend(entry_problems)
                continue
            pid = item["id"]
            if pid in seen_ids:
                problems.append(
                    f"{entry_label}: duplicate pattern id {pid!r} in {dictionary} layer "
                    f"(first defined in {seen_ids[pid]}) (fix: remove or rename the duplicate id)"
                )
                continue
            seen_ids[pid] = entry_label
            source = "pattern-core:builtin" if builtin_source_label else str(path)
            records.append(_build_record(item, dictionary, source))

    if problems:
        raise PatternValidationError(problems)
    return records


class PatternRegistry:
    """Loaded collection of validated pattern records."""

    def __init__(self, patterns: tuple[PatternRecord, ...]) -> None:
        self.patterns = patterns
        self._by_id: dict[str, list[PatternRecord]] = {}
        for p in patterns:
            self._by_id.setdefault(p.id, []).append(p)

    def get(self, pattern_id: str) -> PatternRecord:
        matches = self._by_id.get(pattern_id)
        if not matches:
            raise KeyError(f"unknown pattern id {pattern_id!r}")
        return matches[-1]

    def __contains__(self, pattern_id: str) -> bool:
        return pattern_id in self._by_id

    def for_language(self, language: str) -> tuple[PatternRecord, ...]:
        return tuple(p for p in self.patterns if language in p.matchers)


def load_registry(
    *,
    builtin: bool = True,
    project: Path | Sequence[Path] | None = None,
    personal: Path | Sequence[Path] | None = None,
    domains: Collection[str] | None = None,
    polarities: Collection[str] | None = None,
    languages: Collection[str] | None = None,
    override_mode: Literal["replace", "keep_all"] = "replace",
) -> PatternRegistry:
    if override_mode not in ("replace", "keep_all"):
        raise ValueError(f"override_mode must be 'replace' or 'keep_all', got {override_mode!r}")

    layers: list[tuple[str, list[PatternRecord]]] = []
    if builtin and _BUILTIN_DIR.is_dir():
        layers.append(("builtin", _load_layer(_BUILTIN_DIR, "builtin", builtin_source_label=True)))
    if project is not None:
        layers.append(("project", _load_layer(project, "project")))
    if personal is not None:
        layers.append(("personal", _load_layer(personal, "personal")))

    if override_mode == "replace":
        merged: dict[str, PatternRecord] = {}
        for _, records in layers:
            for rec in records:
                merged[rec.id] = rec
        selected = list(merged.values())
    else:
        selected = [rec for _, records in layers for rec in records]

    domain_set = set(domains) if domains is not None else None
    polarity_set = set(polarities) if polarities is not None else None
    language_set = {lang.lower() for lang in languages} if languages is not None else None

    filtered: list[PatternRecord] = []
    for rec in selected:
        if domain_set is not None and rec.domain not in domain_set:
            continue
        if polarity_set is not None and rec.polarity not in polarity_set:
            continue
        if language_set is not None and not (language_set & set(rec.matchers.keys())):
            continue
        filtered.append(rec)

    return PatternRegistry(tuple(filtered))
