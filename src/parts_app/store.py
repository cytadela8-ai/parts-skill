"""Transactional project state; revisions prevent workers overwriting human changes."""

import csv
import io
import json
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path

from parts_app.csv_state import insert_row, jlc_export_fields, result_fields
from parts_app.suppliers import supplier_name


class Store:
    """Persist rows, run events, evidence, and cost reservations in one portable file."""

    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS rows (
                    id TEXT PRIMARY KEY, project TEXT, position INTEGER, revision INTEGER,
                    fields TEXT, selection TEXT, review TEXT, verdict TEXT, evidence TEXT,
                    confidence REAL, uncertainty TEXT
                );
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY, procedure TEXT, state TEXT, model TEXT,
                    allowance REAL, spent REAL DEFAULT 0, reserved REAL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS jobs (
                    id INTEGER PRIMARY KEY, run TEXT, row_id TEXT, revision INTEGER,
                    state TEXT, result TEXT DEFAULT '{}', error TEXT DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY, run TEXT, row_id TEXT, kind TEXT, payload TEXT,
                    created TEXT DEFAULT CURRENT_TIMESTAMP
                );
            """)
            db.execute("BEGIN IMMEDIATE")
            self.upgrade_suppliers(db)
            db.execute("UPDATE jobs SET state='interrupted' WHERE state='running'")
            db.execute("UPDATE runs SET state='interrupted' WHERE state='running'")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def import_csv(self, content: bytes) -> str:
        """Import original or enriched CSV without losing its selection provenance."""
        text = content.decode("utf-8-sig")
        try:
            dialect = csv.Sniffer().sniff(text[:8192], delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        reader = csv.DictReader(io.StringIO(text), dialect=dialect)
        headers = reader.fieldnames or []
        if len(headers) != len(set(headers)):
            raise ValueError("Duplicate CSV headers; rename them before import.")
        missing = {"Reference", "Value", "Footprint", "Qty"} - set(headers)
        if missing:
            raise ValueError("Missing CSV columns: " + ", ".join(sorted(missing)))
        rows = list(reader)
        if not rows:
            raise ValueError("CSV contains no component rows.")
        project = uuid.uuid4().hex
        with self.connect() as db:
            for position, fields in enumerate(rows):
                validate_import_row(position, fields)
                for supplier in ("tme", "jlcpcb"):
                    insert_row(db, project, position, fields, supplier)
        return project

    @staticmethod
    def upgrade_suppliers(db):
        """Extend existing databases atomically; original TME IDs and history stay intact."""
        if "supplier" not in {r[1] for r in db.execute("PRAGMA table_info(rows)")}:
            db.execute("ALTER TABLE rows ADD COLUMN supplier TEXT NOT NULL DEFAULT 'tme'")
        if "supplier" not in {r[1] for r in db.execute("PRAGMA table_info(runs)")}:
            db.execute("ALTER TABLE runs ADD COLUMN supplier TEXT NOT NULL DEFAULT 'tme'")
        db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS row_supplier ON rows(project,position,supplier)"
        )
        missing = db.execute(
            "SELECT * FROM rows AS original WHERE supplier='tme' AND NOT EXISTS "
            "(SELECT 1 FROM rows AS other WHERE other.project=original.project "
            "AND other.position=original.position AND other.supplier='jlcpcb')"
        ).fetchall()
        for record in missing:
            insert_row(
                db, record["project"], record["position"], json.loads(record["fields"]), "jlcpcb"
            )

    def rows(self, project: str | None = None, *, supplier: str = "tme") -> list[dict]:
        """Read one supplier's independent view of the shared BOM."""
        supplier_name(supplier)
        query = "SELECT * FROM rows WHERE supplier=?"
        params = [supplier]
        if project:
            query += " AND project=?"
            params.append(project)
        with self.connect() as db:
            return [
                self.decode(row) for row in db.execute(query + " ORDER BY project,position", params)
            ]

    @staticmethod
    def decode(record) -> dict:
        row = dict(record)
        for key in ("fields", "evidence"):
            row[key] = json.loads(row[key])
        return row

    def row(self, row_id: str) -> dict:
        with self.connect() as db:
            record = db.execute("SELECT * FROM rows WHERE id=?", (row_id,)).fetchone()
        if record is None:
            raise ValueError("Component row no longer exists.")
        return self.decode(record)

    def edit(self, row_id: str, revision: int, changes: dict) -> dict:
        """Apply an optimistic edit and invalidate old validation when inputs change."""
        row = self.row(row_id)
        fields = row["fields"] | changes.get("fields", {})
        selection = changes.get("selection", row["selection"])
        changed = (
            fields != row["fields"]
            or selection != row["selection"]
            or changes.get("evidence", row["evidence"]) != row["evidence"]
        )
        review = changes.get("review", "" if changed else row["review"])
        if review not in ("", "approved", "not needed", "manually_substituted"):
            raise ValueError("Unknown human review state.")
        count = int(fields["Final Item Count"])
        if count < 0:
            raise ValueError("Final Item Count cannot be negative.")
        if review == "not needed":
            fields["Final Item Count"] = "0"
        if review == "approved" and not selection:
            raise ValueError("Choose a supplier component before approving.")
        evidence = edit_evidence(row, changes, changed, review)
        with self.connect() as db:
            cursor = db.execute(
                """UPDATE rows SET revision=revision+1,fields=?,selection=?,
                review=?,verdict=?,confidence=?,uncertainty=?,evidence=?
                WHERE id=? AND revision=?""",
                (
                    json.dumps(fields),
                    selection,
                    review,
                    "candidate_unreviewed" if changed or changes.get("unlock") else row["verdict"],
                    None if changed else row["confidence"],
                    "Inputs changed; validate again." if changed else row["uncertainty"],
                    json.dumps(evidence),
                    row_id,
                    revision,
                ),
            )
            if cursor.rowcount != 1:
                raise ValueError("Row changed during this operation. Refresh and try again.")
            self.sync_requirements(db, row, changes.get("fields", {}))
            self.event(db, "", row_id, "human_edit", changes)
        return self.row(row_id)

    @staticmethod
    def sync_requirements(db, row: dict, changes: dict):
        """Shared BOM edits invalidate the peer's approval, evidence, and in-flight revision."""
        from parts_app.procedures import bom_fields

        shared = {
            k: v
            for k, v in bom_fields(changes).items()
            if k != "Final Item Count" and row["fields"].get(k) != v
        }
        if not shared:
            return
        peer = db.execute(
            "SELECT * FROM rows WHERE project=? AND position=? AND supplier!=?",
            (row["project"], row["position"], row["supplier"]),
        ).fetchone()
        if peer is None:
            return
        fields = json.loads(peer["fields"]) | shared
        evidence = {"manual_origin": json.loads(peer["evidence"]).get("manual_origin", False)}
        db.execute(
            "UPDATE rows SET fields=?,revision=revision+1,review='',verdict='needs_review',"
            "confidence=NULL,uncertainty='BOM requirements changed; validate again.',"
            "evidence=? WHERE id=?",
            (json.dumps(fields), json.dumps(evidence), peer["id"]),
        )

    @staticmethod
    def event(db, run: str, row_id: str, kind: str, payload: dict):
        db.execute(
            "INSERT INTO events(run,row_id,kind,payload) VALUES (?,?,?,?)",
            (run, row_id, kind, json.dumps(payload)),
        )

    def export_csv(self, project: str, basket: bool = False, *, supplier: str = "tme") -> str:
        """Export both result namespaces together, or one supplier's approved order list."""
        supplier_name(supplier)
        with self.connect() as db:
            records = [
                self.decode(r)
                for r in db.execute(
                    "SELECT * FROM rows WHERE project=? ORDER BY position", (project,)
                )
            ]
        target = supplier if basket else "tme"
        rows = [r for r in records if r["supplier"] == target]
        peers = {r["position"]: r for r in records if r["supplier"] == "jlcpcb"}
        exported = []
        charged = set()
        for row in rows:
            if basket:
                if row["review"] == "not needed":
                    continue
                if row["review"] != "approved" or not row["selection"]:
                    raise ValueError("Approve all needed rows before exporting the basket.")
                if supplier == "jlcpcb":
                    fields = {
                        "JLCPCB Part Number": row["selection"],
                        "Count": row["fields"].get(
                            "JLCPCB Order Qty", row["fields"]["Final Item Count"]
                        ),
                        "Reference": row["fields"]["Reference"],
                    }
                else:
                    fields = {
                        "TME Symbol": row["selection"],
                        "Count": row["fields"].get("Order Qty", row["fields"]["Final Item Count"]),
                    }
            else:
                fields = result_fields(row) | jlc_export_fields(peers[row["position"]], charged)
            exported.append(fields)
        headers = list(dict.fromkeys(key for row in exported for key in row))
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=headers)
        writer.writeheader()
        writer.writerows(exported)
        return output.getvalue()


def validate_import_row(position: int, fields: dict):
    """Reject misaligned records and invalid BOM counts before creating supplier states."""
    if None in fields or any(value is None for value in fields.values()):
        raise ValueError(f"CSV row {position + 2} does not match the header.")
    try:
        qty = int(fields["Qty"])
        if qty < 1:
            raise ValueError()
    except ValueError as exc:
        raise ValueError(f"CSV row {position + 2}: Qty must be a positive integer.") from exc


def edit_evidence(row: dict, changes: dict, changed: bool, review: str) -> dict:
    """Keep selection provenance while removing invalidated validation evidence."""
    evidence = changes.get("evidence", {} if changed else row["evidence"])
    if changed:
        evidence.pop("validation", None)
    evidence["manual_origin"] = bool(row["evidence"].get("manual_origin"))
    if review == "manually_substituted":
        evidence["manual_origin"] = True
    if changes.get("unlock"):
        evidence["manual_origin"] = False
    return evidence
