"""CSV supplier namespaces; generic internal quantity maps to a distinct external column.

Existing TME column names are retained for existing BOMs. Every JLCPCB result is prefixed,
including quantity, provenance, validation, commercial data, and assembly loading fees.
"""

import csv
import io
import json
import math
import uuid
from decimal import Decimal, InvalidOperation


def basket_entries(rows: list[dict], supplier: str) -> tuple[list[tuple[str, int, str]], str]:
    """Return orderable lines and the review warning for one BOM and supplier."""
    entries = []
    unapproved = missing = 0
    order_column = "JLCPCB Order Qty" if supplier == "jlcpcb" else "Order Qty"
    for row in rows:
        fields = row["fields"]
        count = int(fields["Final Item Count"])
        if row["review"] == "not needed" or count == 0:
            continue
        if not row["selection"]:
            missing += 1
            continue
        if row["review"] not in ("approved", "manually_substituted"):
            unapproved += 1
        reference = fields["Reference"]
        try:
            quantity = int(fields.get(order_column) or count)
            if quantity <= 0:
                raise ValueError()
        except ValueError as exc:
            raise ValueError(
                f"{reference}: refresh the supplier part to get a valid quantity."
            ) from exc
        entries.append((row["selection"], quantity, reference))
    warning = ""
    if unapproved or missing:
        warning = (
            f"This basket includes {unapproved} unapproved selection(s) and skips "
            f"{missing} needed row(s) without a supplier part. Download anyway?"
        )
    return entries, warning


def basket_csv(entries: list[tuple[str, int, str]], supplier: str) -> str:
    """Write TME Quick Buy lines or the JLCPCB basket with BOM references."""
    output = io.StringIO()
    writer = csv.writer(output)
    if supplier == "jlcpcb":
        writer.writerow(("JLCPCB Part Number", "Count", "Reference"))
        writer.writerows(entries)
    else:
        writer.writerows((symbol, quantity) for symbol, quantity, _ in entries)
    return output.getvalue()


def insert_row(db, project: str, position: int, fields: dict, supplier: str):
    """Import one supplier state without borrowing the other supplier's review or counts."""
    fields = fields.copy()
    initial_count = str(max(int(fields["Qty"]) + 1, math.ceil(int(fields["Qty"]) * 1.15)))
    if supplier == "jlcpcb":
        fields["Final Item Count"] = fields.get("JLCPCB Final Item Count", initial_count)
        symbol = fields.get("JLCPCB Part Number", "").strip()
        status = fields.get("JLCPCB Match Status", "")
        origin = fields.get("JLCPCB Selection Origin")
    else:
        fields.setdefault("Final Item Count", initial_count)
        status = fields.get("TME Match Status", "")
        symbol = fields.get("TME_SYMBOL", "").strip() or fields.get("TME Symbol", "").strip()
        if status and status != "manually_provided":
            symbol = fields.get("TME Symbol", "").strip() or symbol
        origin = fields.get("Selection Origin")
    if not status and symbol:
        status = "manually_provided"
    review = status if status in ("approved", "not needed", "manually_substituted") else ""
    if status == "not needed":
        fields["Final Item Count"] = "0"
    try:
        if int(fields["Final Item Count"]) < 0:
            raise ValueError()
    except ValueError as exc:
        raise ValueError(f"{supplier} Final Item Count must be a nonnegative integer.") from exc
    evidence = {"manual_origin": status == "manually_provided" or origin == "manual"}
    db.execute(
        "INSERT INTO rows(id,project,position,revision,fields,selection,review,verdict,"
        "evidence,confidence,uncertainty,supplier) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            uuid.uuid4().hex,
            project,
            position,
            0,
            json.dumps(fields),
            symbol,
            review,
            status,
            json.dumps(evidence),
            None,
            "Imported CSV has no stored validation evidence.",
            supplier,
        ),
    )


def result_fields(row: dict) -> dict:
    """Serialize current supplier results using only that supplier's column namespace."""
    origin = "manual" if row["evidence"].get("manual_origin") else "agent"
    confidence = "" if row["confidence"] is None else row["confidence"]
    status = row["review"] or row["verdict"]
    if row["supplier"] == "jlcpcb":
        return {k: v for k, v in row["fields"].items() if k.startswith("JLCPCB ")} | {
            "JLCPCB Part Number": row["selection"],
            "JLCPCB Selection Origin": origin,
            "JLCPCB Match Status": status,
            "JLCPCB Validation Confidence": confidence,
            "JLCPCB Validation Uncertainty": row["uncertainty"],
            "JLCPCB Final Item Count": row["fields"]["Final Item Count"],
        }
    return {k: v for k, v in row["fields"].items() if not k.startswith("JLCPCB ")} | {
        "TME Symbol": row["selection"],
        "Selection Origin": origin,
        "TME Match Status": status,
        "Validation Confidence": confidence,
        "Validation Uncertainty": row["uncertainty"],
    }


def jlc_export_fields(row: dict, charged: set[str]) -> dict:
    """Allocate a loading fee to the first needed occurrence of each distinct C-number."""
    fields = result_fields(row)
    fee_column = "JLCPCB Loading Fee USD"
    parts_column = "JLCPCB Parts Total USD"
    if fee_column not in fields or parts_column not in fields:
        return fields
    try:
        parts = Decimal(fields[parts_column])
        fee = (
            Decimal("3.07")
            if fields.get("JLCPCB Library Type") == "extended"
            else Decimal(fields[fee_column])
        )
    except InvalidOperation as exc:
        raise ValueError("JLCPCB CSV prices must be numeric; refresh the selected part.") from exc
    if not parts.is_finite() or not fee.is_finite():
        raise ValueError("JLCPCB CSV prices must be finite; refresh the selected part.")
    if row["review"] == "not needed" or not row["selection"]:
        parts, fee = Decimal(0), Decimal(0)
    elif row["selection"] in charged:
        fee = Decimal(0)
    else:
        charged.add(row["selection"])
    return fields | {
        parts_column: str(parts),
        fee_column: str(fee),
        "JLCPCB Line Total USD": str(parts + fee),
    }
