# Google Drive PostgreSQL backup

Settings has two explicit actions:

- **Upload backup to Drive** creates an encrypted snapshot and replaces the
  `deep-thought-latest.backup.enc` file in the connected Drive account.
- **Restore from Drive** downloads that snapshot and replaces the PostgreSQL
  databases configured by `POSTGRES_DB` and `VECTOR_POSTGRES_DB` on this
  computer.

Both databases are included: `ai_assistant_memory` and
`ai_assistant_vectors` by default. The WhatsApp session database and WhatsApp
message log remain local and are not included.

## Connect Drive

1. Enable Google Drive API in the Google Cloud project used by this app's
   Desktop OAuth client.
2. If the OAuth consent screen is in Testing mode, add the backup Google
   account as a test user.
3. In Deep Thought Settings, select **Connect Drive** and sign in to the
   account that should store the backup. Gmail and Calendar use a separate
   authorization and are not changed.

If the app has no Google OAuth configuration yet, select **Add OAuth JSON**
when prompted and upload the Desktop OAuth client JSON first.

## Upload and restore

Enter a backup password of at least 12 characters, then select one action. Use
the same password on every computer. The app does not save it; losing it makes
the encrypted backup unreadable.

Upload replaces the latest backup file in Drive. Restore asks for confirmation,
downloads and decrypts the file, checks the manifest and dump checksums, then
restores both databases into staging databases. After validation, it switches
the restored databases into place. The previous local databases are retained
with names beginning `dt_previous_` in case rollback is needed. Restart the app
after restore so its services reload the restored data.

The archive uses PostgreSQL custom-format dumps, AES-256-GCM encryption, and a
password-derived key. Temporary dump and archive files are removed when the
operation finishes.

The app locates `pg_dump` and `pg_restore` from `PATH`, then checks the
PostgreSQL 18 macOS install directory. Set `POSTGRES_BIN_DIR` if your binaries
are installed elsewhere.
