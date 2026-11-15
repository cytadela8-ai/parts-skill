"""Recover explicit, snapshot-verified citations without accepting invented supplier claims."""

from copy import deepcopy

import pytest

from parts_app.agents import Validation
from parts_app.validation import audit_checks

EVIDENCE = {
    "bom": {"Reference": "C1", "Value": "10uF", "Footprint": "Capacitor_SMD:C_0805_2012Metric"},
    "product": {
        "description": "25V 10uF X5R 0805 Multilayer Ceramic Capacitors MLCC - SMD/SMT ROHS",
        "parameters": {"Capacitance": "10uF", "Package": "0805", "Case - inch": "0805"},
        "order_quantity": 4,
        "unit_price": 0.0311,
        "line_total": 0.1244,
        "setup_fee": 0,
    },
}


def assessment(category, text, sources):
    return Validation(
        confidence=95,
        comment="Checked",
        likely_bad=False,
        uncertainties=[],
        checks=[
            {
                "category": category,
                "requirement": "BOM requirement",
                "outcome": "pass",
                "evidence": text,
                "sources": sources,
            }
        ],
    )


@pytest.mark.parametrize(
    ("category", "text", "sources", "expected"),
    [
        (
            "type",
            "product.description: Multilayer Ceramic Capacitors MLCC - SMD/SMT",
            ["bom.Value"],
            ["bom.Value", "product.description"],
        ),
        (
            "value",
            "product.parameters.Capacitance: 10uF",
            ["bom.Value"],
            ["bom.Value", "product.parameters.Capacitance"],
        ),
        (
            "footprint",
            "product.parameters.Package: 0805, product.parameters.Case - inch: 0805",
            ["bom.Footprint"],
            ["bom.Footprint", "product.parameters.Package", "product.parameters.Case - inch"],
        ),
        (
            "commercial",
            "product.order_quantity: 4, product.unit_price: 0.0311, product.line_total: 0.1244",
            [],
            ["product.order_quantity", "product.unit_price", "product.line_total"],
        ),
    ],
)
def test_explicit_supplier_quotes_restore_omitted_structured_citations(
    category, text, sources, expected
):
    result = assessment(category, text, sources)
    snapshot = deepcopy(EVIDENCE)
    audit_checks(result, snapshot)
    assert result.checks[0].outcome == "pass"
    assert result.checks[0].sources == expected
    assert snapshot == EVIDENCE


@pytest.mark.parametrize(
    "text",
    [
        "product.parameters.Capacitance: 100uF",
        "product.parameters.Capacitance: 110uF",
        "product.parameters.Missing: 10uF",
        "product.parameters.Capacitance:",
        "The capacitance matches.",
        "product.description: Tantalum Capacitors",
    ],
)
def test_missing_or_contradicted_quotes_never_supply_evidence(text):
    result = assessment("value", text, ["bom.Value"])
    audit_checks(result, EVIDENCE)
    assert result.checks[0].outcome == "unknown"
    assert result.checks[0].sources == ["bom.Value"]


def test_supplier_quote_does_not_invent_a_missing_bom_requirement():
    result = assessment("value", "product.parameters.Capacitance: 10uF", [])
    audit_checks(result, EVIDENCE)
    assert result.checks[0].outcome == "unknown"


def test_invalid_structured_source_is_recorded_after_valid_quote_recovery():
    result = assessment(
        "value",
        "product.parameters.Capacitance: 10uF",
        ["bom.Value", "product.parameters.Invented"],
    )
    notes = audit_checks(result, EVIDENCE)
    assert result.checks[0].outcome == "pass"
    assert result.checks[0].sources == ["bom.Value", "product.parameters.Capacitance"]
    assert any("product.parameters.Invented" in note for note in notes)


def test_zero_loading_fee_is_real_nonempty_evidence():
    result = assessment("commercial", "No loading fee", ["product.setup_fee"])
    audit_checks(result, EVIDENCE)
    assert result.checks[0].outcome == "pass"


def test_zero_quoted_loading_fee_can_be_recovered():
    result = assessment("commercial", "product.setup_fee: 0", [])
    audit_checks(result, EVIDENCE)
    assert result.checks[0].outcome == "pass"
    assert result.checks[0].sources == ["product.setup_fee"]


@pytest.mark.parametrize(
    ("capacitance", "verdict"), [("10uF", "validated_match"), ("100uF", "no_safe_match")]
)
def test_reaudit_corrects_citation_format_without_hiding_actual_value_conflicts(
    capacitance, verdict
):
    from parts_app.procedures import finalize_validation, validation_evidence

    product = EVIDENCE["product"] | {
        "symbol": "C15850",
        "needs_attention": False,
        "parameters": [
            {"name": name, "values": [{"value": value}]}
            for name, value in {
                "Capacitance": capacitance,
                "Package": "0805",
                "Case - inch": "0805",
                "Mounting": "SMD",
            }.items()
        ],
    }
    row = {
        "supplier": "jlcpcb",
        "fields": EVIDENCE["bom"] | {"Qty": "3", "Final Item Count": "4"},
        "selection": "C15850",
        "evidence": {"product": product},
    }
    checks = [
        {
            "category": "type",
            "requirement": "Capacitor",
            "sources": ["bom.Value"],
            "outcome": "pass",
            "evidence": "product.description: Multilayer Ceramic Capacitors MLCC - SMD/SMT",
        },
        {
            "category": "value",
            "requirement": "10uF",
            "sources": ["bom.Value"],
            "outcome": "pass",
            "evidence": "product.parameters.Capacitance: 10uF",
        },
        {
            "category": "footprint",
            "requirement": "0805",
            "sources": ["bom.Footprint"],
            "outcome": "pass",
            "evidence": "product.parameters.Package: 0805",
        },
        *[
            {
                "category": category,
                "requirement": "Not specified",
                "sources": [],
                "outcome": "not_applicable",
                "evidence": "Not specified in the BOM",
            }
            for category in ["polarity_pinout", "ratings", "mpn", "technology"]
        ],
        {
            "category": "commercial",
            "requirement": "Available",
            "sources": [],
            "outcome": "pass",
            "evidence": "product.order_quantity: 4, product.setup_fee: 0",
        },
    ]
    raw = Validation(
        confidence=95, comment="Checked", likely_bad=False, uncertainties=[], checks=checks
    )
    context = validation_evidence(row, product)
    result, _, status = finalize_validation(raw, context, product, context["application_checks"])
    assert status == verdict
    assert result["model_evaluation"]["checks"][0]["sources"] == ["bom.Value"]
    if capacitance == "10uF":
        assert all(c["outcome"] in ("pass", "not_applicable") for c in result["checks"])
    else:
        assert any(c["category"] == "value" and c["outcome"] == "fail" for c in result["checks"])
        assert result["confidence"] <= 20


@pytest.mark.parametrize(
    ("pinout", "outcome"), [("1=B, 2=E, 3=C", "pass"), ("1=C, 2=E, 3=B", "unknown")]
)
def test_verified_citation_recovery_precedes_required_pinout_audit(pinout, outcome):
    evidence = {
        "bom": {"Reference": "Q1", "Value": "2N3904", "Pinout": "1=B, 2=E, 3=C"},
        "product": {"parameters": {"Pinout": "1=B, 2=E, 3=C"}},
    }
    result = assessment("polarity_pinout", "product.parameters.Pinout: " + pinout, ["bom.Pinout"])
    audit_checks(result, evidence)
    assert result.checks[0].outcome == outcome
