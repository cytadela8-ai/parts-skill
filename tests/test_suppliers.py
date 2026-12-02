"""Supplier isolation, CSV roundtrips, and stocked JLCPCB commercial policies."""

import csv
import io
from unittest.mock import patch

import pytest

from parts_app import jlcpcb
from parts_app.store import Store

BOM = b"Reference,Value,Footprint,Qty\nR1,10k,Resistor_SMD:R_0603_1608Metric,10\n"


def raw_part(**changes):
    return {
        "componentCode": "C25804",
        "componentModelEn": "0603WAF1002T5E",
        "componentBrandEn": "UNI-ROYAL",
        "componentSpecificationEn": "0603",
        "componentTypeEn": "Chip Resistor - Surface Mount",
        "componentLibraryType": "base",
        "preferredComponentFlag": False,
        "stockCount": 1000,
        "canPresaleNumber": 900,
        "isBuyComponent": "1",
        "minPurchaseNum": 1,
        "leastPatchNumber": 20,
        "lossNumber": 10,
        "componentPrices": [{"startNumber": 1, "endNumber": -1, "productPrice": 0.0022}],
        "attributes": [{"attribute_name_en": "Resistance", "attribute_value_name": "10kΩ"}],
        "urlSuffix": "26547-0603WAF1002T5E/C25804",
    } | changes


def test_supplier_selections_counts_statuses_and_csv_are_independent(tmp_path):
    store = Store(tmp_path / "parts.sqlite3")
    project = store.import_csv(BOM)
    tme = store.rows(project)[0]
    jlc = store.rows(project, supplier="jlcpcb")[0]
    store.edit(tme["id"], 0, {"selection": "TME-TEST", "review": "approved"})
    store.edit(jlc["id"], 0, {"selection": "C25804", "review": "manually_substituted"})
    store.edit(jlc["id"], 1, {"review": "not needed"})
    assert store.row(tme["id"])["review"] == "approved"
    assert store.row(tme["id"])["fields"]["Final Item Count"] == "12"
    content = store.export_csv(project)
    fields = next(iter(csv.DictReader(io.StringIO(content))))
    assert fields["TME Symbol"] == "TME-TEST"
    assert fields["JLCPCB Part Number"] == "C25804"
    assert fields["JLCPCB Match Status"] == "not needed"
    assert fields["JLCPCB Final Item Count"] == "0"
    assert fields["Final Item Count"] == "12"
    imported = store.import_csv(content.encode())
    assert store.rows(imported)[0]["review"] == "approved"
    assert store.rows(imported, supplier="jlcpcb")[0]["review"] == "not needed"


def test_shared_requirement_change_invalidates_both_suppliers(tmp_path):
    store = Store(tmp_path / "parts.sqlite3")
    project = store.import_csv(BOM)
    tme = store.rows(project)[0]
    jlc = store.rows(project, supplier="jlcpcb")[0]
    store.edit(jlc["id"], 0, {"selection": "C25804", "review": "approved"})
    store.edit(tme["id"], 0, {"fields": {"Value": "20k"}})
    changed = store.row(jlc["id"])
    assert changed["fields"]["Value"] == "20k"
    assert changed["review"] == ""
    assert changed["selection"] == "C25804"
    assert changed["revision"] == 2


@pytest.mark.parametrize(
    "changes",
    [
        {"stockCount": 0},
        {"canPresaleNumber": 0},
        {"canPresaleNumber": None},
        {"isBuyComponent": "0"},
        {"componentLibraryType": None},
        {"stockCount": 11},
        {"canPresaleNumber": 11},
    ],
)
def test_jlc_rejects_unavailable_and_unknown_stock(changes):
    with pytest.raises(jlcpcb.JlcError, match="available|stock|library"):
        jlcpcb.normalize(raw_part(**changes), 12)


def test_jlc_uses_assembly_prices_and_counts_extended_fee_once():
    basic = jlcpcb.normalize(raw_part(), 12)
    preferred = jlcpcb.normalize(
        raw_part(componentLibraryType="expand", preferredComponentFlag=True), 12
    )
    extended = jlcpcb.normalize(raw_part(componentLibraryType="expand"), 12)
    assert basic["setup_fee"] == preferred["setup_fee"] == 0
    assert extended["setup_fee"] == 3.07
    assert extended["line_total"] == pytest.approx(12 * 0.0022 + 3.07)
    assert basic["currency"] == "USD"
    assert "unit_price_pln" not in basic
    assert basic["order_quantity"] == 12
    assert basic["parameters"][0]["name"] == "Resistance"


def test_jlc_search_requests_only_stock_and_checks_returned_stock():
    response = {"componentPageInfo": {"list": [raw_part(), raw_part(stockCount=0)]}}
    with patch("parts_app.jlcpcb.post", return_value=response) as post:
        parts = jlcpcb.search("10k", 12, category={}, filters=[], library="base")
    assert len(parts) == 1
    body = post.call_args.args[1]
    assert body["presaleType"] == "stock"
    assert body["stockFlag"] is True
    assert body["pcbAType"] == 1
    assert body["componentLibTypes"] == ["base"]


def test_jlc_empty_page_is_not_a_changed_contract():
    assert jlcpcb.page_parts({"componentPageInfo": {"total": 0, "list": None}}) == []
    with pytest.raises(jlcpcb.JlcError, match="contract changed"):
        jlcpcb.page_parts({"componentPageInfo": {"total": 5, "list": None}})


def test_supplier_cache_keeps_same_symbol_and_quantity_separate():
    from unittest.mock import Mock

    from parts_app.review import ProductCache

    loader = Mock(
        side_effect=[{"symbol": "C1", "supplier": "tme"}, {"symbol": "C1", "supplier": "jlcpcb"}]
    )
    cache = ProductCache(loader)
    row = {"selection": "C1", "fields": {"Final Item Count": "12"}, "supplier": "tme"}
    assert cache.get(row)["supplier"] == "tme"
    assert cache.get(row | {"supplier": "jlcpcb"})["supplier"] == "jlcpcb"
    assert cache.get(row)["supplier"] == "tme"
    assert loader.call_count == 2


def test_loading_fee_is_charged_once_for_repeated_jlc_part_in_csv(tmp_path):
    from parts_app.worker import product_fields

    store = Store(tmp_path / "parts.sqlite3")
    project = store.import_csv(BOM + b"R2,10k,Resistor_SMD:R_0603_1608Metric,10\n")
    product = jlcpcb.normalize(raw_part(componentLibraryType="expand"), 12)
    for row in store.rows(project, supplier="jlcpcb"):
        store.edit(
            row["id"], 0, {"selection": product["symbol"], "fields": product_fields(product)}
        )
    fields = list(csv.DictReader(io.StringIO(store.export_csv(project))))
    assert sum(float(r["JLCPCB Loading Fee USD"]) for r in fields) == 3.07
    assert sum(float(r["JLCPCB Line Total USD"]) for r in fields) == pytest.approx(
        3.07 + 24 * 0.0022
    )


def test_shared_search_stops_before_paid_extended_when_basic_is_eligible():
    from unittest.mock import Mock

    from parts_app.agents import CategoryChoice, FilterPlan, SearchPlan
    from parts_app.sourcing import find_candidates

    source = Mock(name="JLCPCB")
    source.name = "JLCPCB"
    source.categories.return_value = [{"id": 2980, "name": "Chip Resistor - Surface Mount"}]
    source.facets.return_value = jlcpcb.normalize(raw_part(), 12)["parameters"]
    seen = []

    def groups(*args):
        seen.append("basic/preferred")
        yield [jlcpcb.normalize(raw_part(), 12)]
        seen.append("extended")
        yield [jlcpcb.normalize(raw_part(componentLibraryType="expand"), 12)]

    source.candidate_groups.side_effect = groups
    plan = SearchPlan(phrases=["10k"], requirements=["10k"], unknowns=[], interpretation="resistor")
    fields = {
        "Reference": "R1",
        "Value": "10k",
        "Footprint": "Resistor_SMD:R_0603_1608Metric",
        "Final Item Count": "12",
    }
    replies = [
        CategoryChoice(category_id=2980, reason="resistor"),
        FilterPlan(filters=[], unknowns=[], reason="literal values"),
    ]
    with (
        patch("parts_app.sourcing.adapter", return_value=source),
        patch("parts_app.sourcing.ask", side_effect=replies),
    ):
        candidates, _ = find_candidates(fields, plan, {}, Mock(), supplier="jlcpcb")
    assert set(candidates) == {"C25804"}
    assert seen == ["basic/preferred"]


def test_jlc_falls_back_after_incompatible_basic_part():
    from unittest.mock import Mock

    from parts_app.agents import CategoryChoice, FilterPlan, SearchPlan
    from parts_app.sourcing import find_candidates

    source = Mock()
    source.name = "JLCPCB"
    source.categories.return_value = [{"id": 2980, "name": "Chip Resistor - Surface Mount"}]
    source.facets.return_value = jlcpcb.normalize(raw_part(), 12)["parameters"]
    wrong = jlcpcb.normalize(raw_part(componentSpecificationEn="0805"), 12)
    good = jlcpcb.normalize(raw_part(componentLibraryType="expand"), 12)
    source.candidate_groups.return_value = iter([[wrong], [good]])
    plan = SearchPlan(phrases=["10k"], requirements=["10k"], unknowns=[], interpretation="resistor")
    fields = {
        "Reference": "R1",
        "Value": "10k",
        "Footprint": "Resistor_SMD:R_0603_1608Metric",
        "Final Item Count": "12",
    }
    replies = [
        CategoryChoice(category_id=2980, reason="resistor"),
        FilterPlan(filters=[], unknowns=[], reason="literal values"),
    ]
    with (
        patch("parts_app.sourcing.adapter", return_value=source),
        patch("parts_app.sourcing.ask", side_effect=replies),
    ):
        candidates, _ = find_candidates(fields, plan, {}, Mock(), supplier="jlcpcb")
    assert candidates["C25804"]["setup_fee"] == 3.07


def test_existing_database_upgrade_keeps_tme_state_and_is_idempotent(tmp_path):
    import json
    import sqlite3

    path = tmp_path / "old.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE rows(id TEXT PRIMARY KEY, project TEXT, position INTEGER, "
            "revision INTEGER, fields TEXT, selection TEXT, review TEXT, verdict TEXT, "
            "evidence TEXT, confidence REAL, uncertainty TEXT)"
        )
        fields = {
            "Reference": "R1",
            "Value": "10k",
            "Footprint": "0603",
            "Qty": "10",
            "Final Item Count": "0",
        }
        db.execute(
            "INSERT INTO rows VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                "original",
                "project",
                0,
                3,
                json.dumps(fields),
                "TME-TEST",
                "not needed",
                "validated_match",
                '{"manual_origin":true}',
                99,
                "checked",
            ),
        )
    store = Store(path)
    assert store.row("original")["revision"] == 3
    assert store.row("original")["review"] == "not needed"
    jlc = store.rows("project", supplier="jlcpcb")[0]
    assert jlc["selection"] == ""
    assert jlc["review"] == ""
    assert jlc["fields"]["Final Item Count"] == "12"
    assert len(Store(path).rows("project", supplier="jlcpcb")) == 1


def test_web_states_and_runs_follow_their_supplier(tmp_path):
    from parts_app.web import create_app

    app = create_app(tmp_path / "web.sqlite3")
    store = app.extensions["parts_store"]
    worker = app.extensions["parts_worker"]
    project = store.import_csv(BOM)
    tme = store.rows(project)[0]
    jlc = store.rows(project, supplier="jlcpcb")[0]
    with patch.object(worker.pool, "submit"):
        run = worker.start([jlc["id"]], "search", 0.008)
    client = app.test_client()
    assert client.get("/api/state").json["runs"] == []
    state = client.get("/api/state?supplier=jlcpcb").json
    assert state["rows"][0]["id"] == jlc["id"]
    assert state["runs"][0]["id"] == run
    with pytest.raises(ValueError, match="one supplier"):
        worker.start([tme["id"], jlc["id"]], "search", 0.016)
    assert client.get("/api/state?supplier=unknown").status_code == 422
    worker.pool.shutdown(wait=True)


def test_jlc_order_export_rechecks_combined_stock_and_cannot_change_tme(tmp_path):
    from parts_app.web import create_app

    app = create_app(tmp_path / "order.sqlite3")
    store = app.extensions["parts_store"]
    project = store.import_csv(BOM + BOM.splitlines(keepends=True)[1].replace(b"R1,", b"R2,", 1))
    jlc, unapproved = store.rows(project, supplier="jlcpcb")
    tme = store.rows(project)[0]
    store.edit(jlc["id"], 0, {"selection": "C25804", "review": "approved"})
    store.edit(unapproved["id"], 0, {"selection": "C25804"})
    client = app.test_client()
    url = f"/api/export/{project}.csv?basket=1&supplier=jlcpcb"
    with patch("parts_app.web.fetch", side_effect=jlcpcb.UnavailablePart("Stock unavailable")):
        assert client.get(url).status_code == 409
        response = client.get(url + "&allow_unreviewed=1")
    assert response.status_code == 422
    assert "Stock unavailable" in response.json["error"]
    assert store.row(tme["id"]) == tme
    with patch("parts_app.web.fetch", return_value=jlcpcb.normalize(raw_part(), 12)) as fetch:
        response = client.get(url + "&allow_unreviewed=1")
    assert response.status_code == 200
    assert response.text.splitlines() == [
        "JLCPCB Part Number,Count,Reference",
        "C25804,12,R1",
        "C25804,12,R2",
    ]
    fetch.assert_called_once_with("C25804", 24, supplier="jlcpcb")
    app.extensions["parts_worker"].pool.shutdown(wait=True)


def test_reimported_shared_fee_moves_when_first_occurrence_is_not_needed(tmp_path):
    from parts_app.worker import product_fields

    store = Store(tmp_path / "parts.sqlite3")
    project = store.import_csv(BOM + b"R2,10k,0603,10\n")
    product = jlcpcb.normalize(raw_part(componentLibraryType="expand"), 12)
    for row in store.rows(project, supplier="jlcpcb"):
        store.edit(row["id"], 0, {"selection": "C25804", "fields": product_fields(product)})
    restored = store.import_csv(store.export_csv(project).encode())
    first = store.rows(restored, supplier="jlcpcb")[0]
    store.edit(first["id"], 0, {"review": "not needed"})
    fields = list(csv.DictReader(io.StringIO(store.export_csv(restored))))
    assert fields[0]["JLCPCB Loading Fee USD"] == "0"
    assert float(fields[1]["JLCPCB Loading Fee USD"]) == 3.07


@pytest.mark.parametrize(
    "result", [None, [], {"code": 500, "message": "bad request"}, {"code": 200, "data": None}]
)
def test_jlc_invalid_response_envelopes_are_actionable(result):
    from unittest.mock import MagicMock

    response = MagicMock()
    response.__enter__.return_value = response
    with (
        patch("parts_app.jlcpcb.urlopen", return_value=response),
        patch("parts_app.jlcpcb.json.load", return_value=result),
        pytest.raises(jlcpcb.JlcError, match="JLCPCB"),
    ):
        jlcpcb.post(jlcpcb.SEARCH, {})


def test_jlc_network_failures_are_not_empty_searches():
    from urllib.error import URLError

    with (
        patch("parts_app.jlcpcb.urlopen", side_effect=URLError("offline")),
        pytest.raises(jlcpcb.JlcError, match="Retry later"),
    ):
        jlcpcb.post(jlcpcb.SEARCH, {})


def test_agent_bom_never_contains_either_suppliers_previous_answers():
    from parts_app.procedures import bom_fields

    fields = {
        "Reference": "R1",
        "Value": "10k",
        "TME Symbol": "TME",
        "JLCPCB Part Number": "C25804",
        "JLCPCB Match Status": "approved",
        "JLCPCB Loading Fee USD": "3.07",
        "Validation Confidence": "100",
    }
    assert bom_fields(fields) == {"Reference": "R1", "Value": "10k"}


def test_jlc_redundant_category_words_do_not_hide_basic_parts():
    from parts_app.suppliers import JlcSupplier

    source = JlcSupplier()
    category = {"name": "Chip Resistor - Surface Mount", "parent": "Resistors"}
    with patch("parts_app.jlcpcb.search", return_value=[]) as search:
        next(
            source.candidate_groups(
                "10k ohm 0603 resistor", {"Final Item Count": "12"}, category, [], {}
            )
        )
    assert search.call_args.args[0] == "10k 0603"
    with patch("parts_app.jlcpcb.search", return_value=[]) as search:
        next(
            source.candidate_groups("RC0603FR-0710KL", {"Final Item Count": "12"}, category, [], {})
        )
    assert search.call_args.args[0] == "RC0603FR-0710KL"


@pytest.mark.parametrize(
    "changes",
    [
        {"minPurchaseNum": None},
        {"minPurchaseNum": 1000, "canPresaleNumber": 900},
        {"componentPrices": []},
        {"preferredComponentFlag": None, "componentLibraryType": "expand"},
    ],
)
def test_jlc_unknown_commercial_data_is_excluded(changes):
    with pytest.raises(jlcpcb.UnavailablePart):
        jlcpcb.normalize(raw_part(**changes), 12)


@pytest.mark.parametrize("price", ["not-a-number", "NaN", "-1"])
def test_jlc_malformed_prices_are_actionable(price):
    part = raw_part(componentPrices=[{"startNumber": 1, "endNumber": -1, "productPrice": price}])
    with pytest.raises(jlcpcb.JlcError, match="assembly price"):
        jlcpcb.normalize(part, 12)


def test_jlc_package_filters_intersect_instead_of_relaxing_required_chip_size():
    filters = [
        {"parameter": "Case - inch", "values": ["0603"]},
        {"parameter": "Package", "values": ["0805", "0603"]},
    ]
    body = jlcpcb.filtered_query("10k", 12, {}, filters, "base")
    assert body["componentSpecificationList"] == ["0603"]
    filters[1]["values"] = ["0805"]
    with pytest.raises(jlcpcb.JlcError, match="Conflicting"):
        jlcpcb.filtered_query("10k", 12, {}, filters, "base")


def test_jlc_explicit_mounting_is_not_overruled_by_category_inference():
    part = raw_part(
        attributes=[{"attribute_name_en": "Mounting Type", "attribute_value_name": "THT"}]
    )
    product = jlcpcb.normalize(part, 12)
    from parts_app.requirements import footprint_conflicts

    assert footprint_conflicts({"Footprint": "Resistor_SMD:R_0603_1608Metric"}, product)


def test_jlc_category_mounting_is_enforced_without_sparse_attribute_filter():
    from parts_app.agents import FilterPlan
    from parts_app.sourcing import resolve_filters
    from parts_app.suppliers import JlcSupplier

    source = JlcSupplier()
    category = {
        "id": 2980,
        "parent_id": 1,
        "name": "Chip Resistor - Surface Mount",
        "parent": "Resistors",
    }
    response = {
        "paramList": [{"name": "Mounting Type", "subAggs": [{"name": "SMD"}]}],
        "componentSpecificationList": [{"name": "0603"}],
    }
    with patch("parts_app.jlcpcb.post", return_value=response):
        facets = source.facets("10k", category)
    fields = {"Final Item Count": "12", "Footprint": "Resistor_SMD:R_0603_1608Metric"}
    filters = resolve_filters(
        facets, FilterPlan(filters=[], unknowns=[], reason="category"), fields, {}
    )
    assert {"parameter": "Mounting", "values": ["SMD"]} in filters
    with patch("parts_app.jlcpcb.search", return_value=[]) as search:
        next(source.candidate_groups("10k", fields, category, filters, {}))
    assert all(item["parameter"] != "Mounting" for item in search.call_args.kwargs["filters"])


def test_empty_jlc_category_results_are_not_a_contract_failure():
    from parts_app.suppliers import JlcSupplier

    response = {"componentPageInfo": {"total": 0, "list": None}, "sortAndCountVoList": None}
    with patch("parts_app.jlcpcb.post", return_value=response):
        assert JlcSupplier().categories("50UF capacitor 0805", {}) == []


@pytest.mark.parametrize(
    "response",
    [
        {"componentPageInfo": {"total": 2}, "sortAndCountVoList": None},
        {"componentPageInfo": {}, "sortAndCountVoList": None},
        {"sortAndCountVoList": None},
        {"componentPageInfo": {"total": 0}, "sortAndCountVoList": "bad"},
    ],
)
def test_unexpected_jlc_category_response_still_reports_query_context(response):
    from parts_app.suppliers import JlcSupplier

    with (
        patch("parts_app.jlcpcb.post", return_value=response),
        pytest.raises(jlcpcb.JlcError, match="category discovery.*50UF"),
    ):
        JlcSupplier().categories("50UF capacitor 0805", {})


def test_empty_jlc_category_search_recovers_with_next_phrase():
    from unittest.mock import Mock

    from parts_app.agents import CategoryChoice, FilterPlan, SearchPlan
    from parts_app.sourcing import find_candidates

    source = Mock()
    source.name = "JLCPCB"
    source.categories.side_effect = [[], [{"id": 2980, "name": "Chip Resistor - Surface Mount"}]]
    source.facets.return_value = []
    source.candidate_groups.return_value = iter([[jlcpcb.normalize(raw_part(), 12)]])
    fields = {
        "Reference": "R1",
        "Value": "10k resistor",
        "Footprint": "Resistor_SMD:R_0603_1608Metric",
        "Final Item Count": "12",
    }
    plan = SearchPlan(
        phrases=["overly restrictive phrase", "10k 0603"],
        requirements=["10k"],
        unknowns=[],
        interpretation="resistor",
    )
    replies = [
        CategoryChoice(category_id=2980, reason="resistor"),
        FilterPlan(filters=[], unknowns=[], reason="actual values"),
    ]
    with (
        patch("parts_app.sourcing.adapter", return_value=source),
        patch("parts_app.sourcing.ask", side_effect=replies),
    ):
        found, history = find_candidates(fields, plan, {}, Mock(), supplier="jlcpcb")
    assert set(found) == {"C25804"}
    assert len(history) == 2
    assert history[0]["reason"] == "No matching categories; retrying corrected phrase."


@pytest.mark.parametrize(
    ("value", "reference", "footprint", "expected"),
    [
        ("4.7uF", "C2", "Capacitor_SMD:C_0805_2012Metric", "4.7uF 0805"),
        ("4,7uF", "C2", "Capacitor_SMD:C_0805_2012Metric", "4.7uF 0805"),
        ("10k", "R1", "Resistor_SMD:R_0603_1608Metric", "10k 0603"),
        ("10uH", "L1", "", "10uH"),
        ("4.7uF 50V X7R", "C2", "", "original phrase"),
        ("CL21A475KAQNNNE", "C2", "", "original phrase"),
        ("WS2812B", "D3", "", "original phrase"),
        ("", "C2", "", "original phrase"),
    ],
)
def test_jlc_numeric_phrases_use_only_bom_value_and_package(value, reference, footprint, expected):
    fields = {"Value": value, "Reference": reference, "Footprint": footprint}
    assert jlcpcb.bom_search_phrase("original phrase", fields) == expected


def test_jlc_search_does_not_use_invented_voltage_or_dielectric():
    from unittest.mock import Mock

    from parts_app.agents import CategoryChoice, FilterPlan, SearchPlan
    from parts_app.sourcing import find_candidates

    source = Mock()
    source.name = "JLCPCB"
    source.categories.return_value = [{"id": 2929, "name": "MLCC - SMD/SMT"}]
    good = jlcpcb.normalize(
        raw_part(
            componentCode="C1779",
            componentModelEn="CL21A475KAQNNNE",
            componentSpecificationEn="0805",
            componentTypeEn="MLCC - SMD/SMT",
            attributes=[{"attribute_name_en": "Capacitance", "attribute_value_name": "4.7uF"}],
        ),
        2,
    )
    source.facets.return_value = good["parameters"]
    seen = []

    def groups(phrase, *args):
        seen.append(phrase)
        yield [good] if phrase == "4.7uF 0805" else []
        seen.append("paid extended")
        yield [good | {"library_type": "extended", "setup_fee": 3.07}]

    source.candidate_groups.side_effect = groups
    plan = SearchPlan(
        phrases=["4.7uF 10V X7R 0805 capacitor"],
        requirements=["4.7uF"],
        unknowns=["voltage", "dielectric"],
        interpretation="capacitor",
    )
    fields = {
        "Reference": "C2",
        "Value": "4.7uF",
        "Footprint": "Capacitor_SMD:C_0805_2012Metric",
        "Final Item Count": "2",
    }
    replies = [
        CategoryChoice(category_id=2929, reason="MLCC"),
        FilterPlan(filters=[], unknowns=[], reason="actual requirements"),
    ]
    with (
        patch("parts_app.sourcing.adapter", return_value=source),
        patch("parts_app.sourcing.ask", side_effect=replies),
    ):
        found, history = find_candidates(fields, plan, {}, Mock(), supplier="jlcpcb")
    assert found["C1779"]["setup_fee"] == 0
    assert seen == ["4.7uF 0805"]
    assert source.categories.call_args.args[0] == "4.7uF 0805"
    assert source.facets.call_args.args[0] == "4.7uF 0805"
    assert history[0]["query"] == "4.7uF 0805"
