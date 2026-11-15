"""Category → actual facets → filters → sorted candidates, with bounded evidence-led recovery.

Python controls API calls and rejects known conflicts. Models cannot invent category/filter IDs.
Each attempt records its choices and rejected requirements; recovery never drops hard constraints.
"""

import json

from parts_app import jlcpcb, progress, tme
from parts_app.agents import CategoryChoice, FilterPlan, SearchPlan, ask
from parts_app.requirements import (
    derived_footprint_options,
    explicit_property_checks,
    requested_value,
    requirement_checks,
    scalar,
)
from parts_app.suppliers import adapter


def category_options(discovery: dict, catalogue: list[dict]) -> list[dict]:
    """Prefer leaf categories while retaining actual names from the full supplier catalogue."""
    counts = {
        int(c["id"]): c["products_count"]
        for c in tme.nested(discovery, "counters", "categories", "elements")
    }
    parents = {c.get("parent_id") for c in catalogue if c["id"] in counts}
    return [
        {"id": c["id"], "name": c["name"], "count": counts[c["id"]]}
        for c in catalogue
        if c["id"] in counts and c["id"] not in parents
    ]


def facet_evidence(facets: list[dict], fields: dict) -> list[dict]:
    """Bound huge numeric facets, prioritizing literal and SI-equivalent BOM values."""
    literals = {tme.norm(str(v)) for v in fields.values() if str(v).strip()}
    numbers = {scalar(str(v)) for v in fields.values()} - {None}
    result = []
    used = 0
    for facet in facets:
        values = [str(v["value"]) for v in facet.get("values", []) if v.get("is_active", True)]
        values.sort(key=lambda v: (tme.norm(v) not in literals and scalar(v) not in numbers, v))
        item = {
            "parameter": facet["name"],
            "values": values[:40],
            "total_values": len(values),
            "truncated": len(values) > 40,
        }
        size = len(json.dumps(item).encode())
        if used + size <= 13000:
            result.append(item)
            used += size
    return result


def resolve_filters(facets: list[dict], selected: FilterPlan, fields: dict, mappings: dict):
    """Resolve actual labels and force known package filters even if the model omits them."""
    required = tme.common_exact_constraints(derived_footprint_options(fields, mappings))
    groups = {item.parameter: item.values for item in selected.filters}
    # Missing facets are checked again against downloaded product parameters.
    available = {tme.norm(p["name"]) for p in facets}
    for name, value in required:
        if tme.norm(name) in available:
            groups[name] = [value]
    numeric = requested_value(fields)
    for facet in facets:
        name = facet["name"]
        values = [str(v["value"]) for v in facet.get("values", [])]
        if numeric and name.lower() == numeric[0]:
            allowed = [v for v in values if scalar(v) == numeric[1]]
            if not allowed:
                raise ValueError(f"Required {numeric[0]} has no exact value in this category.")
            groups[name] = allowed
        allowed = property_filter_values(facet, fields)
        if allowed is not None:
            groups[name] = allowed
    return validate_filter_values(facets, groups)


def property_filter_values(facet: dict, fields: dict) -> list[str] | None:
    """Resolve all supported explicit BOM properties against one supplier facet."""
    checks = explicit_property_checks(fields, {"parameters": [facet]})
    relevant = {c["requirement"] for c in checks if c["outcome"] != "unknown"}
    if not relevant:
        return None
    allowed = []
    for item in facet.get("values", []):
        single = facet | {"values": [{"value": item["value"]}]}
        checks = explicit_property_checks(fields, {"parameters": [single]})
        if all(c["outcome"] == "pass" for c in checks if c["requirement"] in relevant):
            allowed.append(str(item["value"]))
    if not allowed:
        raise ValueError(f"Required BOM properties have no compatible {facet['name']} filter.")
    return allowed


def validate_filter_values(facets: list, groups: dict) -> list:
    """Reject unknown or ambiguous labels and keep remote encoding out of shared policy."""
    applied = []
    for name, values in groups.items():
        matching = [p for p in facets if tme.norm(p["name"]) == tme.norm(name)]
        if len(matching) != 1:
            raise ValueError(f"Supplier filter parameter is missing or ambiguous: {name!r}.")
        facet = matching[0]
        for value in values:
            matches = [
                v for v in facet.get("values", []) if tme.norm(str(v["value"])) == tme.norm(value)
            ]
            if not matches:
                raise ValueError(f"Supplier filter value is not available: {name}={value!r}.")
        applied.append({"parameter": name, "values": values})
    return applied


def find_candidates(
    fields: dict, plan: SearchPlan, mappings: dict, charge, *, supplier: str = "tme"
) -> tuple[dict, list]:
    """Try at most three adaptive category/filter searches under the existing spend guard."""
    source = adapter(supplier)
    if supplier == "jlcpcb" and simple_chip_requirements(fields, mappings):
        return numeric_chip_candidates(source, fields, mappings)
    history = []
    phrases = list(plan.phrases)
    for attempt in range(3):
        phrase = phrases[min(attempt, len(phrases) - 1)]
        if supplier == "jlcpcb":
            phrase = jlcpcb.bom_search_phrase(phrase, fields)
        progress.step(f"Finding {source.name} category ({attempt + 1}/3): {phrase}")
        eligible, retry = search_attempt(source, phrase, fields, mappings, history, charge=charge)
        if eligible:
            return eligible, history
        if retry:
            phrases.insert(attempt + 1, retry)
    return {}, history


def search_attempt(
    source, phrase: str, fields: dict, mappings: dict, history: list, *, charge
) -> tuple:
    """Choose a real category and facet values, then try supplier-ordered library groups."""
    categories = source.categories(phrase, fields)
    record: dict = {
        "query": phrase,
        "candidates": 0,
        "coverage": "up to three sorted pages per supplier library group",
    }
    history.append(record)
    if not categories:
        record["reason"] = "No matching categories; retrying corrected phrase."
        return {}, None
    category = ask(
        CategoryChoice,
        "Select the most specific actual category for this BOM, using only a "
        "supplied category_id. Consider mounting and function. If previous "
        "attempts failed choose a corrected category or retry_phrase. "
        "Never relax BOM requirements during recovery.",
        {
            "bom": fields,
            "categories": [[c["id"], c["name"]] for c in categories],
            "previous_attempts": history[:-1],
        },
        charge=charge,
    )
    record["category_choice"] = category.model_dump()
    if category.category_id is None:
        return {}, category.retry_phrase
    if category.category_id not in {c["id"] for c in categories}:
        raise ValueError("Agent selected a category not returned by the supplier.")
    chosen = next(c for c in categories if c["id"] == category.category_id)
    facets = source.facets(phrase, chosen)
    progress.step(f"Choosing filters from {source.name} category properties")
    selected = ask(
        FilterPlan,
        "Select filters from actual parameter names and values for every "
        "specified BOM property supported here. Use Case - inch for chip size "
        "(LEDs included), mounting, value, technology, type, required pinout, pitch, "
        "pin count and specified ratings. Do not invent unstated requirements. "
        "Multiple values within one filter are OR; different filters are AND. "
        "Use numeric unit equivalence, never approximate nominal values. "
        "Only explicit minimums allow higher ratings. If category/phrase is "
        "wrong return retry_phrase and explain. Missing facets stay unknown. "
        "Use prior failures to correct filters without relaxing requirements.",
        {
            "bom": fields,
            "footprint_options": derived_footprint_options(fields, mappings),
            "category": category.model_dump(),
            "facets": facet_evidence(facets, fields),
            "previous_attempts": history[:-1],
        },
        charge=charge,
    )
    record["filter_plan"] = selected.model_dump()
    if selected.retry_phrase:
        return {}, selected.retry_phrase
    try:
        applied = resolve_filters(facets, selected, fields, mappings)
    except ValueError as error:
        record["reason"] = str(error)
        return {}, None
    record["filters"] = applied
    progress.step(f"Loading sorted, filtered {source.name} results")
    for found in source.candidate_groups(
        phrase, fields, chosen, applied, derived_footprint_options(fields, mappings)
    ):
        eligible = record_candidates(fields, found, mappings, record)
        if eligible:
            return eligible, None
    record["reason"] = "No stocked/priced compatible results; correct category or filters."
    return {}, None


def eligible_candidates(fields: dict, found: list[dict], mappings: dict) -> tuple[dict, list]:
    """Retain uncertainty but reject every explicit conflict before commercial ranking."""
    eligible = {}
    rejected = []
    for candidate in found:
        failures = [
            c for c in requirement_checks(fields, candidate, mappings) if c["outcome"] == "fail"
        ]
        if failures:
            rejected.append({"symbol": candidate["symbol"], "conflicts": failures})
        else:
            eligible[candidate["symbol"]] = candidate
    return eligible, rejected


def simple_chip_requirements(fields: dict, mappings: dict) -> bool:
    """Limit deterministic planning to scalar passives with a known chip package.

    Additional nonempty BOM properties and compound values keep the adaptive planner;
    they may encode technology or pinout that value/package facets cannot establish.
    """
    allowed = {"Reference", "Qty", "Final Item Count", "Value", "Footprint", "Datasheet"}
    constraints = tme.common_exact_constraints(derived_footprint_options(fields, mappings))
    return (
        requested_value(fields) is not None
        and scalar(fields.get("Value", "")) is not None
        and any(name == "Case - inch" for name, _ in constraints)
        and all(key in allowed or not str(value).strip() for key, value in fields.items())
    )


def numeric_chip_candidates(source, fields: dict, mappings: dict) -> tuple[dict, list]:
    """Search up to three real categories, exhausting fee-free groups before paid groups."""
    phrase = jlcpcb.bom_search_phrase("", fields)
    progress.step(f"Finding {source.name} categories for BOM value and chip package: {phrase}")
    categories = source.categories(phrase, fields)
    if not categories:
        return {}, [
            {
                "query": phrase,
                "candidates": 0,
                "reason": "No stocked categories for the required value and chip package.",
            }
        ]
    history = []
    pending = []
    preferred = {}
    for category in sorted(categories, key=lambda c: -c.get("count", 0))[:3]:
        record = {
            "query": phrase,
            "strategy": "BOM value and chip package",
            "category_choice": {"category_id": category["id"], "reason": category["name"]},
            "coverage": "up to three categories and three pages per library group",
            "candidates": 0,
        }
        history.append(record)
        groups = numeric_category_groups(
            source, phrase, fields, category, mappings=mappings, record=record
        )
        if groups is None:
            continue
        preferred.update(record_candidates(fields, next(groups, []), mappings, record))
        pending.append((groups, record))
    if preferred:
        return preferred, history
    extended = {}
    for groups, record in pending:
        for found in groups:
            extended.update(record_candidates(fields, found, mappings, record))
    return extended, history


def numeric_category_groups(source, phrase, fields, category, *, mappings, record):
    """Resolve only BOM-backed filters; retain each category's encoded library iterator."""
    progress.step(f"Reading {source.name} value/package facets: {category['name']}")
    facets = source.facets(phrase, category)
    numeric = requested_value(fields)
    if not numeric or not any(p["name"].lower() == numeric[0] for p in facets):
        record["reason"] = "Category exposes no required nominal-value facet."
        return None
    selected = FilterPlan(filters=[], unknowns=[], reason="Only explicit BOM value and footprint")
    try:
        applied = resolve_filters(facets, selected, fields, mappings)
    except ValueError as error:
        record["reason"] = str(error)
        return None
    record["filters"] = applied
    return iter(
        source.candidate_groups(
            phrase, fields, category, applied, derived_footprint_options(fields, mappings)
        )
    )


def record_candidates(fields: dict, found: list, mappings: dict, record: dict) -> dict:
    """Record rejected conflicts for both deterministic and adaptive searches."""
    eligible, rejected = eligible_candidates(fields, found, mappings)
    record.setdefault("library_groups", []).append(
        {"candidates": len(found), "eligible": len(eligible), "rejected": rejected[:5]}
    )
    record.update(candidates=len(found), eligible=len(eligible), rejected=rejected[:5])
    if not eligible:
        record["reason"] = "No stocked/priced compatible results in this library group."
    else:
        record.pop("reason", None)
    return eligible
