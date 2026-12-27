# Documentation

## Setup and integrations

- [Google OAuth](google-oauth.md) — bring-your-own Desktop OAuth configuration
- [Gmail](gmail.md) — Gmail MCP behavior and scheduled delivery
- [Google Calendar](calendar.md) — event and Google Meet integration
- [WhatsApp pairing](whatsapp-pairing.md) — QR linking and local session storage
- [Gmail expense imports](gmail-expense-imports.md) — bank-email detection and review
- [Expense PostgreSQL storage](expense-postgres.md) — shared expense schema and SQLite migration
- [Semantic memory in PostgreSQL](vector-postgres.md) — pgvector database setup and Chroma migration
- [Drive backup and restore](drive-backup.md) — encrypted PostgreSQL snapshots across computers
- [PostgreSQL schema](postgres-schema.sql) — fresh-install database bootstrap

The recommended initializer is `python scripts/setup.py`; the SQL file is also
available for manual or restricted-role setup.

## Assistant behavior

- [Daily briefing](daily-briefing.md)
- [Working context](working-context.md)
- [Debug logging](debug-logging.md)

The root [README](../README.md) contains the complete installation and usage
guide.
