"""Anonymous JLCPCB website adapter for stocked Economic PCBA components.

The website endpoints are undocumented. Fail closed on unknown inventory/library data;
componentPrices are assembly prices, buyComponentPrices are private-library purchase prices.
The caller's final quantity already includes BOM spares; raw attrition hints are evidence only.
"""

import json
import math
import re
import threading
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from parts_app import progress
from parts_app.requirements import derived_footprint_options, requested_value, scalar

API = "https://jlcpcb.com/api/overseas-pcb-order/v1"
SEARCH = "/shoppingCart/smtGood/selectSmtComponentList/v2"
FACETS = "/componentSearch/filterComponentAttribute"
LOCK = threading.Lock()
ALIASES = {"Power(Watts)": "Power", "Mounting Type": "Mounting"}


class JlcError(ValueError):
    """Describe a supplier failure without hiding it as an empty search."""


class UnavailablePart(JlcError):
    """Exclude parts whose current stock, price, or assembly library is unsuitable."""


def post(path: str, body: dict) -> dict:
    """Read the public JSON endpoints, with bounded time and no authentication."""
    request = Request(
        API + path,
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    try:
        with LOCK, urlopen(request, timeout=30) as response:
            result = json.load(response)
    except (HTTPError, URLError, TimeoutError) as exc:
        raise JlcError(f"JLCPCB request failed ({path}): {exc}. Retry later.") from exc
    except (ValueError, UnicodeError) as exc:
        raise JlcError(
            "JLCPCB returned invalid JSON; its website interface may have changed."
        ) from exc
    if not isinstance(result, dict) or result.get("code") != 200:
        raise JlcError(f"JLCPCB rejected {path}: {str(result)[:300]}")
    if not isinstance(result.get("data"), dict):
        raise JlcError(f"JLCPCB returned no data for {path}; inspect the website interface.")
    return result["data"]


def library_type(part: dict) -> str:
    """Classify Basic and preferred/promotional Extended separately from paid Extended."""
    if part.get("componentLibraryType") == "base":
        return "basic"
    if part.get("componentLibraryType") == "expand":
        if part.get("preferredComponentFlag") is True:
            return "preferred_extended"
        if part.get("preferredComponentFlag") is False:
            return "extended"
    raise UnavailablePart("JLCPCB library type is unknown; availability cannot be established.")


def category_mounting(category: str) -> str | None:
    """Use mounting only when the supplier category states it explicitly."""
    if "Surface Mount" in category or "SMD/SMT" in category:
        return "SMD"
    if "Through Hole" in category:
        return "THT"
    return None


def parameters(part: dict) -> list[dict]:
    """Preserve original attributes and add explicit aliases consumed by shared checks."""
    result = []
    for item in part.get("attributes") or []:
        name, value = item.get("attribute_name_en"), item.get("attribute_value_name")
        if name and value:
            result.append({"name": name, "values": [{"value": value}]})
            if name in ALIASES:
                result.append({"name": ALIASES[name], "values": [{"value": value}]})
    package = part.get("componentSpecificationEn", "")
    if package:
        result.append({"name": "Package", "values": [{"value": package}]})
    if re.fullmatch(r"\d{4}", package):
        result.append({"name": "Case - inch", "values": [{"value": package}]})
    # This category explicitly identifies surface mounting; arbitrary package names do not.
    mounting = category_mounting(part.get("componentTypeEn", ""))
    if mounting and not any(p["name"] == "Mounting" for p in result):
        result.append({"name": "Mounting", "values": [{"value": mounting}]})
    return result


def order_quantities(part: dict, quantity: int) -> tuple[int, int, int, int]:
    """Require enough stock and orderable inventory for the documented minimum."""
    if quantity < 1:
        raise JlcError("JLCPCB quantity must be positive.")
    stock, available = part.get("stockCount"), part.get("canPresaleNumber")
    if not isinstance(stock, int) or not isinstance(available, int):
        raise UnavailablePart("JLCPCB stock/orderable quantity is unknown.")
    if stock < quantity or available < quantity:
        raise UnavailablePart(f"JLCPCB stock/orderable quantity does not cover {quantity}.")
    if str(part.get("isBuyComponent")) != "1" or part.get("noBuyReason"):
        raise UnavailablePart("JLCPCB part is not currently available for ordering.")
    minimum = part.get("minPurchaseNum")
    if not isinstance(minimum, int) or minimum < 1:
        raise UnavailablePart(
            "JLCPCB minimum order is unknown; availability cannot be established."
        )
    order = max(quantity, minimum)
    if min(stock, available) < order:
        raise UnavailablePart(f"JLCPCB stock does not cover minimum order {order}.")
    return order, stock, available, minimum


def assembly_price(part: dict, order: int) -> Decimal:
    """Use the applicable assembly price tier, rejecting missing or malformed prices."""
    tiers = [
        p
        for p in part.get("componentPrices") or []
        if p.get("startNumber", math.inf) <= order
        and (p.get("endNumber") == -1 or p.get("endNumber", -1) >= order)
    ]
    if not tiers:
        raise UnavailablePart("JLCPCB has no current assembly price at the required quantity.")
    try:
        price = Decimal(str(max(tiers, key=lambda p: p["startNumber"])["productPrice"]))
    except (InvalidOperation, KeyError) as exc:
        raise JlcError("JLCPCB returned an invalid assembly price.") from exc
    if not price.is_finite() or price < 0:
        raise JlcError("JLCPCB returned an invalid assembly price.")
    return price


def normalize(part: dict, quantity: int) -> dict:
    """Require actual stocked/orderable quantity; include one loading fee per part line."""
    kind = library_type(part)
    order, stock, available, minimum = order_quantities(part, quantity)
    price = assembly_price(part, order)
    code = part.get("componentCode", "")
    if not re.fullmatch(r"C\d+", code):
        raise JlcError("JLCPCB returned an invalid C-number.")
    fee = Decimal("3.07") if kind == "extended" else Decimal(0)
    suffix = quote(part.get("urlSuffix") or code, safe="/-")
    return {
        "supplier": "jlcpcb",
        "symbol": code,
        "library_type": kind,
        "preference_rank": int(kind == "extended"),
        "currency": "USD",
        "manufacturer": part.get("componentBrandEn", ""),
        "manufacturer_part_numbers": [part["componentModelEn"]],
        "description": part.get("describe", ""),
        "parameters": parameters(part),
        "product_url": f"https://jlcpcb.com/partdetail/{suffix}",
        "photo_url": "",
        "datasheet_url": part.get("dataManualUrl", ""),
        "requested_quantity": quantity,
        "order_quantity": order,
        "minimum_order_quantity": minimum,
        "order_multiple": 1,
        "stock_quantity": stock,
        "available_quantity": available,
        "unit_price": float(price),
        "parts_total": float(price * order),
        "setup_fee": float(fee),
        "line_total": float(price * order + fee),
        "excess_quantity": order - quantity,
        "footprint_match": False,
        "stock_type": "in_stock",
        "pcba_type": "Economic",
        "attrition_hint": {
            "leastPatchNumber": part.get("leastPatchNumber"),
            "lossNumber": part.get("lossNumber"),
        },
        "needs_attention": order >= 1000,
        "attention_note": "Confirm surplus quantity." if order >= 1000 else "",
    }


def bom_search_phrase(phrase: str, fields: dict) -> str:
    """Ground simple R/C/L searches in the BOM rather than model-invented ratings.

    Compound values and MPNs retain planned phrases. Separate explicit BOM properties
    are still enforced by the shared facet and candidate checks.
    """
    value = fields.get("Value", "").strip()
    if requested_value(fields) is None or scalar(value) is None:
        return phrase
    options = derived_footprint_options(fields, {})
    packages = {
        expected
        for constraints in options.values()
        for kind, name, expected in constraints
        if kind == "exact" and name == "Case - inch"
    }
    value = re.sub(r"\s+", "", value).replace(",", ".").replace("µ", "u").replace("μ", "u")
    return " ".join([value, *sorted(packages)])


def catalogue_phrase(phrase: str, category: dict) -> str:
    """Remove redundant category words which JLCPCB otherwise treats as mandatory keywords.

    Exact contiguous MPN tokens are retained. The selected category and literal parameter
    filters still enforce type, value, and mounting; this never relaxes a BOM requirement.
    """
    words = re.findall(r"[A-Za-z]+", category.get("name", "") + " " + category.get("parent", ""))
    redundant = {w.lower().removesuffix("s") for w in words}
    if "resistor" in redundant:
        redundant.add("ohm")
    return " ".join(
        word for word in phrase.split() if word.lower().removesuffix("s") not in redundant
    )


def query_body(phrase: str, quantity: int, category: dict) -> dict:
    """Constrain every query, including exact lookup, to stocked Economic PCBA parts."""
    return {
        "keyword": phrase,
        "currentPage": 1,
        "pageSize": 100,
        "presaleType": "stock",
        "stockFlag": True,
        "startStockNumber": quantity,
        "searchType": 2,
        "pcbAType": 1,
        "sortMode": "PRICE_SORT",
        "sortASC": "ASC",
        "firstSortName": category.get("parent"),
        "secondSortName": category.get("name"),
        "componentBrandList": [],
        "componentSpecificationList": [],
        "componentAttributeList": [],
        "paramList": [],
    }


def page_parts(data: dict) -> list[dict]:
    """Reject a changed response contract instead of reporting no matches."""
    page = data.get("componentPageInfo")
    if isinstance(page, dict) and page.get("total") == 0 and page.get("list") is None:
        return []
    if not isinstance(page, dict) or not isinstance(page.get("list"), list):
        raise JlcError("JLCPCB search response has no component list; website contract changed.")
    return page["list"]


def filtered_query(phrase: str, quantity: int, category: dict, filters: list, library: str) -> dict:
    """Encode literal filters and library choice using the website's request fields."""
    body = query_body(phrase, quantity, category)
    if library == "preferred":
        body["preferredComponentFlag"] = True
    else:
        body["componentLibTypes"] = [library]
        if library == "expand":
            body["preferredComponentFlag"] = False
    for item in filters:
        if item["parameter"] in {"Case - inch", "Package"}:
            previous = body["componentSpecificationList"]
            values = [v for v in item["values"] if not previous or v in previous]
            if not values:
                raise JlcError("Conflicting JLCPCB package filters; retain the required footprint.")
            body["componentSpecificationList"] = values
        else:
            body["componentAttributeList"].append({item["source_name"]: item["values"]})
    return body


def stocked_parts(parts: list, quantity: int, library: str) -> list:
    """Exclude commercially unavailable records; transport and contract errors propagate."""
    expected = {"base": "basic", "preferred": "preferred_extended", "expand": "extended"}
    found = []
    for part in parts:
        try:
            product = normalize(part, quantity)
        except UnavailablePart:
            continue
        if product["library_type"] == expected[library]:
            found.append(product)
    return found


def search(phrase: str, quantity: int, *, category: dict, filters: list, library: str) -> list:
    """Fetch at most three pages per library class, checking stock again locally."""
    body = filtered_query(phrase, quantity, category, filters, library)
    found = []
    for page in (1, 2, 3):
        progress.step(f"Searching JLCPCB {library}, page {page}: {phrase}")
        parts = page_parts(post(SEARCH, body | {"currentPage": page}))
        found.extend(stocked_parts(parts, quantity, library))
        if len(parts) < body["pageSize"]:
            break
    return found


def fetch(symbol: str, quantity: int, *, allow_unpriced: bool = False) -> dict:
    """Refresh an exact C-number and fail closed if it is no longer readily available."""
    symbol = symbol.strip().upper()
    if quantity < 1 or not re.fullmatch(r"C\d+", symbol):
        raise JlcError("Choose a JLCPCB C-number and a positive quantity.")
    parts = page_parts(post(SEARCH, query_body(symbol, quantity, {})))
    match = next((p for p in parts if p.get("componentCode") == symbol), None)
    if match is None:
        raise UnavailablePart(f"JLCPCB {symbol} is not available in stock for Economic PCBA.")
    return normalize(match, quantity)
