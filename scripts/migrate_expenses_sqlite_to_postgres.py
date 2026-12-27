#!/usr/bin/env python3
"""Copy the legacy expense SQLite database into PostgreSQL without deleting it."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from psycopg.types.json import Jsonb

from app.features.expenses.store import get_expense_connection, init_expense_schema, reset_expense_sequences


LEGACY_SOURCE = ROOT / "mcp_servers" / "expense" / "server" / "expenses.db"
ARCHIVED_SOURCE = ROOT / "Databases" / "backups" / "expenses-pre-postgres.sqlite"
DEFAULT_SOURCE = ARCHIVED_SOURCE if ARCHIVED_SOURCE.is_file() else LEGACY_SOURCE
TABLE_COLUMNS: dict[str, tuple[str, ...]] = {
    "expenses": ("id", "date", "amount", "category", "subcategory", "note"),
    "credits": ("id", "date", "amount", "category", "note"),
    "salary_summaries": (
        "id", "credit_id", "start_date", "end_date", "original_salary",
        "total_expenses", "updated_salary", "summary_note", "timestamp",
    ),
    "custom_salary_summaries": ("id", "summary_text", "timestamp"),
    "expense_action_history": ("id", "action_type", "entity_id", "before_json", "after_json", "timestamp"),
    "expense_budgets": ("id", "start_date", "end_date", "amount", "category", "timestamp"),
    "expense_email_imports": (
        "id", "gmail_message_id", "expense_id", "bank_name", "merchant", "amount",
        "transaction_date", "category", "suggested_category", "status", "subject", "sender",
        "created_at", "resolved_at",
    ),
    "expense_email_scans": ("gmail_message_id", "scanned_at"),
}
JSON_COLUMNS = {"before_json", "after_json"}


def source_connection(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def tables_in(source: sqlite3.Connection) -> set[str]:
    return {
        row[0]
        for row in source.execute("SELECT name FROM sqlite_master WHERE type='table'")
        if not row[0].startswith("sqlite_")
    }


def rows_for(source: sqlite3.Connection, table: str) -> list[dict[str, Any]]:
    existing_columns = {row[1] for row in source.execute(f"PRAGMA table_info({table})")}
    columns = [column for column in TABLE_COLUMNS[table] if column in existing_columns]
    if not columns:
        return []
    source.row_factory = sqlite3.Row
    return [dict(row) for row in source.execute(f"SELECT {', '.join(columns)} FROM {table}")]


def prepare_value(column: str, value: Any) -> Any:
    if column in JSON_COLUMNS and value is not None:
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except json.JSONDecodeError:
                return Jsonb({"legacy_value": value})
        return Jsonb(value)
    return value


def count_rows(source: sqlite3.Connection, present: set[str]) -> dict[str, int]:
    return {
        table: source.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in TABLE_COLUMNS
        if table in present
    }


def migrate(source_path: Path, apply: bool) -> int:
    if not source_path.is_file():
        print(f"No SQLite expense database found at {source_path}")
        return 1

    with source_connection(source_path) as source:
        present = tables_in(source)
        counts = count_rows(source, present)
        print(f"Source: {source_path}")
        print("SQLite source row counts:")
        for table, count in counts.items():
            print(f"  {table}: {count}")
        missing = sorted(set(TABLE_COLUMNS) - present)
        if missing:
            print("Tables absent from this older SQLite database (treated as empty): " + ", ".join(missing))

        if not apply:
            print("Dry run only. Pass --apply to create PostgreSQL tables and copy these rows.")
            return 0

        init_expense_schema()
        with get_expense_connection() as destination:
            for table, expected_count in counts.items():
                for record in rows_for(source, table):
                    columns = list(record)
                    values = [prepare_value(column, record[column]) for column in columns]
                    placeholders = ", ".join("%s" for _ in columns)
                    conflict_key = "gmail_message_id" if table == "expense_email_scans" else "id"
                    conflict_clause = "DO NOTHING"
                    destination.execute(
                        f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders}) "
                        f"ON CONFLICT ({conflict_key}) {conflict_clause}",
                        values,
                    )
                actual_count = destination.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                if actual_count < expected_count:
                    raise RuntimeError(
                        f"Migration incomplete for {table}: source={expected_count}, destination={actual_count}"
                    )
                print(f"  migrated/verified {table}: source={expected_count}, destination={actual_count}")
            destination.commit()

        reset_expense_sequences()
        print("Migration finished. The SQLite source was left untouched.")
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source",
        type=Path,
        default=Path(os.getenv("EXPENSE_DB_PATH", str(DEFAULT_SOURCE))).expanduser(),
        help="legacy SQLite file (default: project expense database or EXPENSE_DB_PATH)",
    )
    parser.add_argument("--apply", action="store_true", help="copy data; otherwise show counts only")
    args = parser.parse_args()
    return migrate(args.source.resolve(), args.apply)


if __name__ == "__main__":
    raise SystemExit(main())
