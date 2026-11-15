"""Simple chip searches use real value/package facets across compatible categories."""

from unittest.mock import Mock, patch

import pytest

from parts_app.agents import SearchPlan
from parts_app.sourcing import find_candidates
from parts_app.suppliers import JlcSupplier

FIELDS = {
    "Reference": "C1,C6,C7",
    "Value": "10uF",
    "Footprint": "Capacitor_SMD:C_0805_2012Metric",
    "Final Item Count": "4",
}
CATEGORIES = [
    {"id": 2929, "name": "MLCC - SMD/SMT", "count": 100, "parent_id": 2, "parent": "Capacitors"},
    {"id": 2930, "name": "Tantalum Capacitors", "count": 2, "parent_id": 2, "parent": "Capacitors"},
]


def facets(value="10uF", package="0805"):
    return [
        {"name": name, "values": [{"value": value}]}
        for name, value in [
            ("Capacitance", value),
            ("Case - inch", package),
            ("Mounting", "SMD"),
        ]
    ]


def product(symbol, value="10uF", package="0805", library="basic"):
    return {
        "symbol": symbol,
        "library_type": library,
        "setup_fee": 3.07 if library == "extended" else 0,
        "parameters": facets(value, package),
    }


def plan():
    return SearchPlan(
        phrases=["10uF capacitor"], requirements=["10uF"], unknowns=[], interpretation="capacitor"
    )


def run(source, fields=None):
    with (
        patch("parts_app.sourcing.adapter", return_value=source),
        patch("parts_app.sourcing.ask", side_effect=AssertionError("No category/filter guessing")),
    ):
        return find_candidates(fields or FIELDS, plan(), {}, Mock(), supplier="jlcpcb")


def test_category_discovery_filters_real_package_and_required_stock():
    source = JlcSupplier()
    response = {"componentPageInfo": {"total": 0}, "sortAndCountVoList": None}
    with patch("parts_app.jlcpcb.post", return_value=response) as post:
        assert source.categories("10uF 0805", FIELDS) == []
    body = post.call_args.args[1]
    assert body["componentSpecificationList"] == ["0805"]
    assert body["startStockNumber"] == 4
    assert body["stockFlag"] is True
    assert body["presaleType"] == "stock"


@pytest.mark.parametrize(
    ("value", "package"),
    [("10uF", "0805"), ("47uF", "0805"), ("100 uF", "1206"), ("4,7uF", "0805")],
)
def test_numeric_chip_search_uses_supplier_facets_without_model_guesses(value, package):
    source = Mock()
    source.name = "JLCPCB"
    source.categories.return_value = CATEGORIES[:1]
    source.facets.return_value = facets(value.replace(" ", "").replace(",", "."), package)
    source.candidate_groups.return_value = iter([[product("FOUND", value, package)]])
    fields = FIELDS | {"Value": value, "Footprint": f"Capacitor_SMD:C_{package}_2012Metric"}
    found, history = run(source, fields)
    assert set(found) == {"FOUND"}
    assert history[0]["filters"]
    assert history[0]["strategy"] == "BOM value and chip package"


def test_all_compatible_categories_checked_before_extended_fallback():
    source = Mock()
    source.name = "JLCPCB"
    source.categories.return_value = CATEGORIES
    source.facets.return_value = facets()
    seen = []

    def groups(phrase, fields, category, *args):
        seen.append((category["id"], "basic/preferred"))
        yield [] if category["id"] == 2929 else [product("FREE")]
        seen.append((category["id"], "extended"))
        yield [product("PAID", library="extended")]

    source.candidate_groups.side_effect = groups
    found, history = run(source)
    assert set(found) == {"FREE"}
    assert seen == [(2929, "basic/preferred"), (2930, "basic/preferred")]
    assert len(history) == 2


def test_extended_fallback_runs_after_all_fee_free_groups_are_empty():
    source = Mock()
    source.name = "JLCPCB"
    source.categories.return_value = CATEGORIES
    source.facets.return_value = facets()
    source.candidate_groups.side_effect = lambda *args: iter(
        [[], [product("PAID", library="extended")]]
    )
    found, history = run(source)
    assert set(found) == {"PAID"}
    assert all(len(record["library_groups"]) == 2 for record in history)


def test_unavailable_exact_value_does_not_turn_into_approximate_capacitance():
    source = Mock()
    source.name = "JLCPCB"
    source.categories.return_value = CATEGORIES[:1]
    source.facets.return_value = facets("47uF")
    found, history = run(source, FIELDS | {"Value": "50uF"})
    assert found == {}
    assert "no exact value" in history[0]["reason"]
    source.candidate_groups.assert_not_called()


def test_empty_package_scoped_categories_stop_without_repeating_same_query():
    source = Mock()
    source.name = "JLCPCB"
    source.categories.return_value = []
    found, history = run(source, FIELDS | {"Value": "50uF"})
    assert found == {}
    assert "No stocked categories" in history[0]["reason"]
    source.categories.assert_called_once()


def test_incompatible_package_is_rejected_even_if_supplier_returns_it():
    source = Mock()
    source.name = "JLCPCB"
    source.categories.return_value = CATEGORIES[:1]
    source.facets.return_value = facets()
    source.candidate_groups.return_value = iter([[product("WRONG", package="0603")], []])
    found, history = run(source)
    assert found == {}
    assert history[0]["library_groups"][0]["rejected"][0]["symbol"] == "WRONG"


@pytest.mark.parametrize(
    "extra",
    [
        {"Voltage": "25V"},
        {"Dielectric": "X7R"},
        {"Description": "tantalum"},
        {"Pinout": "1=positive, 2=negative"},
        {"Value": "10uF 50V X7R"},
    ],
)
def test_additional_technical_requirements_keep_adaptive_planning(extra):
    from parts_app.sourcing import simple_chip_requirements

    assert not simple_chip_requirements(FIELDS | extra, {})


def test_deferred_extended_search_keeps_each_categorys_attribute_sources():
    source = JlcSupplier()
    response = {
        "paramList": [
            {"name": "Capacitance", "subAggs": [{"name": "10uF"}]},
            {"name": "Mounting Type", "subAggs": [{"name": "SMD"}]},
        ],
        "componentSpecificationList": [{"name": "0805"}],
    }
    with (
        patch.object(source, "categories", return_value=CATEGORIES),
        patch("parts_app.jlcpcb.post", return_value=response),
        patch("parts_app.jlcpcb.search", return_value=[]) as search,
    ):
        found, _ = run(source)
    assert found == {}
    calls = [call for call in search.call_args_list if call.kwargs["library"] == "expand"]
    assert len(calls) == 2
    assert all(f["parameter"] != "Mounting" for f in calls[0].kwargs["filters"])
    assert (
        next(f for f in calls[1].kwargs["filters"] if f["parameter"] == "Mounting")["source_name"]
        == "Mounting Type"
    )


def test_missing_nominal_value_facet_is_recorded_without_silent_approval():
    source = Mock()
    source.name = "JLCPCB"
    source.categories.return_value = CATEGORIES[:1]
    source.facets.return_value = facets()[1:]
    found, history = run(source)
    assert found == {}
    assert "no required nominal-value facet" in history[0]["reason"]
    source.candidate_groups.assert_not_called()


def test_network_error_is_not_reported_as_no_stock():
    from parts_app.jlcpcb import JlcError

    source = Mock()
    source.name = "JLCPCB"
    source.categories.side_effect = JlcError("JLCPCB offline; retry later")
    with pytest.raises(JlcError, match="offline"):
        run(source)
