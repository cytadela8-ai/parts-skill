"""Supplier boundary: catalogue/facets/products share a model; transport and money do not.

One adapter instance owns one search's category/facet context. TME tokens and verified footprint
mappings remain TME-specific. JLCPCB uses the public stocked Economic assembly catalogue.
"""

from collections.abc import Iterator
from pathlib import Path
from typing import Protocol

from parts_app import jlcpcb, tme
from parts_app.requirements import derived_footprint_options

NAMES = {"tme": "TME", "jlcpcb": "JLCPCB"}


def supplier_name(supplier: str) -> str:
    """Validate a supplier identifier before using it in requests or persistence."""
    if supplier not in NAMES:
        raise ValueError("Choose TME or JLCPCB.")
    return NAMES[supplier]


class Supplier(Protocol):
    """Boundary used by shared search, validation, and product review."""

    name: str

    def categories(self, phrase: str, fields: dict) -> list[dict]: ...
    def facets(self, phrase: str, category: dict) -> list[dict]: ...
    def candidate_groups(
        self, phrase: str, fields: dict, category: dict, filters: list, mappings: dict
    ) -> Iterator[list[dict]]: ...
    def fetch(self, symbol: str, quantity: int, *, allow_unpriced: bool = False) -> dict: ...


def adapter(supplier: str = "tme") -> Supplier:
    """Create a request-local adapter; no mutable supplier choice is global."""
    supplier_name(supplier)
    return TmeSupplier() if supplier == "tme" else JlcSupplier()


def mappings_for(supplier: str, footprint: str) -> dict:
    """Never apply supplier-specific parameter mappings to the other catalogue."""
    supplier_name(supplier)
    if supplier == "jlcpcb":
        return {}
    return tme.load_footprint_options(
        Path(__file__).with_name("footprint-translations.csv"), footprint
    )


class TmeSupplier:
    """Adapt the existing authenticated TME implementation without changing its policy."""

    name = "TME"

    def __init__(self):
        self.token = ""
        self.parameters = []
        self.catalogue = None

    def categories(self, phrase: str, fields: dict) -> list:
        from parts_app.procedures import TME_LOCK, access
        from parts_app.sourcing import category_options

        with TME_LOCK:
            self.token = access()
            if self.catalogue is None:
                self.catalogue = tme.nested(
                    tme.get("/products/categories/list", self.token, [("country", "PL")]),
                    "data",
                    "elements",
                )
            discovery = tme.search_catalogue(phrase, self.token)
        return category_options(discovery, self.catalogue)

    def facets(self, phrase: str, category: dict) -> list:
        from parts_app.procedures import TME_LOCK

        with TME_LOCK:
            scoped = tme.search_catalogue(phrase, self.token, category_id=category["id"])
        self.parameters = tme.nested(scoped, "parameters", "elements")
        return self.parameters

    def candidate_groups(
        self, phrase: str, fields: dict, category: dict, filters: list, mappings: dict
    ) -> Iterator[list[dict]]:
        from parts_app.procedures import TME_LOCK

        with TME_LOCK:
            found = tme.search(
                phrase,
                fields["Footprint"],
                int(fields["Final Item Count"]),
                self.token,
                options=mappings,
                category_id=category["id"],
                filters=self.encode_filters(filters),
            )

        yield found

    def encode_filters(self, filters: list) -> list[tuple[str, str]]:
        """Encode already-validated literal facet values using TME's actual remote IDs."""
        pairs = []
        for index, item in enumerate(filters):
            facet = next(
                p for p in self.parameters if tme.norm(p["name"]) == tme.norm(item["parameter"])
            )
            pairs.append((f"parameters[{index}][id]", str(facet["id"])))
            pairs.extend(
                (f"parameters[{index}][values][]", str(value["id"]))
                for value in facet["values"]
                if any(tme.norm(str(value["value"])) == tme.norm(v) for v in item["values"])
            )
        return pairs

    def fetch(self, symbol: str, quantity: int, *, allow_unpriced: bool = False) -> dict:
        from parts_app.procedures import TME_LOCK, access

        with TME_LOCK:
            return tme.load_selected_candidate(
                symbol, quantity, access(), None, allow_unpriced=allow_unpriced
            )


class JlcSupplier:
    """Translate JLCPCB's categories and literal attribute facets into the shared planner."""

    name = "JLCPCB"

    def __init__(self):
        self.sources: dict[str, str | None] = {}

    def categories(self, phrase: str, fields: dict) -> list:
        body = jlcpcb.query_body(phrase, int(fields.get("Final Item Count", 1)), {})
        body["componentSpecificationList"] = [
            value
            for name, value in tme.common_exact_constraints(derived_footprint_options(fields, {}))
            if name == "Case - inch"
        ]
        data = jlcpcb.post(jlcpcb.SEARCH, body | {"pageSize": 0, "searchType": 1})
        groups = data.get("sortAndCountVoList")
        page = data.get("componentPageInfo")
        if groups is None and isinstance(page, dict) and page.get("total") == 0:
            return []
        if not isinstance(groups, list):
            raise jlcpcb.JlcError(
                f"JLCPCB category discovery returned an unexpected response for {phrase!r}. "
                "Retry later; if it persists, the website interface may have changed."
            )
        return [
            {
                "id": child["componentSortKeyId"],
                "name": child["sortName"],
                "parent": group["sortName"],
                "parent_id": group["componentSortKeyId"],
                "count": child["componentCount"],
            }
            for group in groups
            for child in group.get("childSortList") or []
        ]

    def facets(self, phrase: str, category: dict) -> list:
        data = jlcpcb.post(
            jlcpcb.FACETS,
            {
                "baseQueryDto": {
                    "componentBrandList": [],
                    "componentSpecificationList": [],
                    "componentTypeIdList": [category["id"]],
                    "productTypeIdList": [category["parent_id"]],
                    "orderLibraryTypeList": [],
                    "packageTypeList": [],
                    "filterType": None,
                    "keyword": phrase,
                },
                "catalogLevel": 2,
                "nowCondition": "",
                "paramList": [],
                "queryString": phrase,
            },
        )
        if not isinstance(data.get("paramList"), list):
            raise jlcpcb.JlcError("JLCPCB returned no attribute facets; website contract changed.")
        groups = [(p["name"], p.get("subAggs") or []) for p in data["paramList"]]
        packages = data.get("componentSpecificationList") or []
        groups.append(("Package", packages))
        groups.append(
            ("Case - inch", [p for p in packages if p["name"].isdigit() and len(p["name"]) == 4])
        )
        result = []
        self.sources = {}
        for source, values in groups:
            if source == "Mounting Type" and jlcpcb.category_mounting(category["name"]):
                continue
            name = jlcpcb.ALIASES.get(source, source)
            self.sources[name] = source
            result.append(
                {
                    "name": name,
                    "values": [{"value": item["name"]} for item in values if item["name"] != "-"],
                }
            )
        mounting = jlcpcb.category_mounting(category["name"])
        if mounting:
            self.sources["Mounting"] = None
            result.append(
                {
                    "name": "Mounting",
                    "values": [{"value": mounting}],
                    "source": "Category: " + category["name"],
                }
            )
        return result

    def candidate_groups(
        self, phrase: str, fields: dict, category: dict, filters: list, mappings: dict
    ) -> Iterator[list[dict]]:
        phrase = jlcpcb.catalogue_phrase(phrase, category)
        applied = [
            item | {"source_name": self.sources[item["parameter"]]}
            for item in filters
            if self.sources[item["parameter"]] is not None
        ]
        quantity = int(fields["Final Item Count"])
        preferred = []
        for library in ("base", "preferred"):
            preferred.extend(
                jlcpcb.search(phrase, quantity, category=category, filters=applied, library=library)
            )
        yield preferred
        yield jlcpcb.search(phrase, quantity, category=category, filters=applied, library="expand")

    def fetch(self, symbol: str, quantity: int, *, allow_unpriced: bool = False) -> dict:
        return jlcpcb.fetch(symbol, quantity, allow_unpriced=allow_unpriced)
