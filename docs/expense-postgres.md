# Expense PostgreSQL storage

Expense records, income, budgets, undo history, Gmail import reviews, and Gmail
scan markers are stored in the configured application PostgreSQL database. The
Expense MCP server and Gmail expense-import feature both use this shared store,
so new expenses are written to PostgreSQL.

## One-time migration from SQLite

The migration tool reads the legacy SQLite file without modifying it. First
preview its row counts:

```bash
python scripts/migrate_expenses_sqlite_to_postgres.py
```

After PostgreSQL is configured in `.env` and the preview looks right, copy the
records:

```bash
python scripts/migrate_expenses_sqlite_to_postgres.py --apply
```

The tool preserves legacy IDs and Gmail-message deduplication records. Some
historic import rows may refer to an expense that was later deleted; those IDs
are preserved as historical references. After migration, the old file is moved
to the ignored local path `Databases/backups/expenses-pre-postgres.sqlite` as a
rollback copy. It is no longer used by the running application.

The expense schema is initialized by `python scripts/setup.py` and contains:

- `expenses`, `credits`, and `expense_budgets`
- `salary_summaries` and `custom_salary_summaries`
- `expense_action_history`
- `expense_email_imports` and `expense_email_scans`

The expense server is `mcp_servers/expense/postgres_server.py`.
