"""Encrypted, replace-in-place backups for both PostgreSQL databases."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from googleapiclient.http import MediaFileUpload, MediaIoBaseDownload
import psycopg
from psycopg import sql

from app.core.database import postgres_config, vector_postgres_config
from app.features.backup.google_drive import drive_service


FILE_NAME = "deep-thought-latest.backup.enc"
_MAGIC = b"DTBACKUP1"
_SALT_BYTES = 16
_NONCE_BYTES = 12
_TAG_BYTES = 16
_CHUNK_SIZE = 4 * 1024 * 1024


def _pg_bin(name: str) -> str:
    configured = os.getenv("POSTGRES_BIN_DIR", "").strip()
    candidates = [Path(configured) / name] if configured else []
    found = shutil.which(name)
    if found:
        return found
    candidates.extend((Path("/Library/PostgreSQL/18/bin") / name, Path("/usr/bin") / name))
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    raise RuntimeError(f"Could not find {name}. Set POSTGRES_BIN_DIR to your PostgreSQL bin directory.")


def _pg_environment(configs: list[dict], directory: Path) -> dict[str, str]:
    def escaped(value: str) -> str:
        return value.replace("\\", "\\\\").replace(":", "\\:").replace("\n", "\\n")

    path = directory / ".pgpass"
    entries = []
    for config in configs:
        entries.append(":".join((
            escaped(str(config["host"])), escaped(str(config["port"])), "*",
            escaped(str(config["user"])), escaped(str(config["password"])),
        )))
    path.write_text("\n".join(entries) + "\n", encoding="utf-8")
    path.chmod(0o600)
    environment = os.environ.copy()
    environment["PGPASSFILE"] = str(path)
    return environment


def _run_pg(command: list[str], environment: dict[str, str]) -> None:
    result = subprocess.run(command, env=environment, capture_output=True, text=True, timeout=3600)
    if result.returncode:
        detail = (result.stderr or result.stdout or "PostgreSQL command failed").strip()
        raise RuntimeError(detail[-1200:])


def _derive_key(password: str, salt: bytes) -> bytes:
    return Scrypt(salt=salt, length=32, n=2**15, r=8, p=1).derive(password.encode("utf-8"))


def _encrypt(source: Path, destination: Path, password: str) -> None:
    salt = os.urandom(_SALT_BYTES)
    nonce = os.urandom(_NONCE_BYTES)
    encryptor = Cipher(algorithms.AES(_derive_key(password, salt)), modes.GCM(nonce)).encryptor()
    with source.open("rb") as src, destination.open("wb") as dst:
        dst.write(_MAGIC + salt + nonce)
        while chunk := src.read(_CHUNK_SIZE):
            dst.write(encryptor.update(chunk))
        dst.write(encryptor.finalize())
        dst.write(encryptor.tag)
    destination.chmod(0o600)


def _decrypt(source: Path, destination: Path, password: str) -> None:
    header_size = len(_MAGIC) + _SALT_BYTES + _NONCE_BYTES
    total_size = source.stat().st_size
    if total_size < header_size + _TAG_BYTES:
        raise ValueError("The Drive backup is incomplete or not a Deep Thought backup.")
    with source.open("rb") as src:
        header = src.read(header_size)
        if not header.startswith(_MAGIC):
            raise ValueError("The Drive file is not a supported Deep Thought backup.")
        salt = header[len(_MAGIC):len(_MAGIC) + _SALT_BYTES]
        nonce = header[-_NONCE_BYTES:]
        src.seek(-_TAG_BYTES, os.SEEK_END)
        tag = src.read(_TAG_BYTES)
        src.seek(header_size)
        remaining = total_size - header_size - _TAG_BYTES
        decryptor = Cipher(algorithms.AES(_derive_key(password, salt)), modes.GCM(nonce, tag)).decryptor()
        try:
            with destination.open("wb") as dst:
                while remaining:
                    chunk = src.read(min(_CHUNK_SIZE, remaining))
                    if not chunk:
                        raise ValueError("The Drive backup is truncated.")
                    remaining -= len(chunk)
                    dst.write(decryptor.update(chunk))
                dst.write(decryptor.finalize())
        except Exception:
            destination.unlink(missing_ok=True)
            raise ValueError("Backup decryption failed. Check the backup password and file integrity.") from None


def _dump_databases(directory: Path) -> tuple[Path, dict]:
    configs = [postgres_config(), vector_postgres_config()]
    environment = _pg_environment(configs, directory)
    pg_dump = _pg_bin("pg_dump")
    dumps: dict[str, dict] = {}
    for label, config in zip(("memory", "vectors"), configs):
        target = directory / f"{label}.dump"
        _run_pg([
            pg_dump, "--format=custom", "--compress=6", "--no-owner", "--no-acl",
            "--host", str(config["host"]), "--port", str(config["port"]),
            "--username", str(config["user"]), "--file", str(target), str(config["dbname"]),
        ], environment)
        digest = hashlib.sha256()
        with target.open("rb") as stream:
            for chunk in iter(lambda: stream.read(_CHUNK_SIZE), b""):
                digest.update(chunk)
        dumps[label] = {"database": config["dbname"], "file": target.name,
                        "size_bytes": target.stat().st_size, "sha256": digest.hexdigest()}
    manifest = {
        "format": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "databases": dumps,
        "excluded": ["WhatsApp linked-device session", "WhatsApp message log"],
    }
    archive = directory / "backup.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=3) as package:
        package.writestr("manifest.json", json.dumps(manifest, indent=2))
        for item in dumps.values():
            package.write(directory / item["file"], item["file"])
    return archive, manifest


def _matching_file(drive):
    result = drive.files().list(
        q=(f"name = '{FILE_NAME}' and trashed = false "
           "and appProperties has { key='app' and value='deep-thought' } "
           "and appProperties has { key='kind' and value='database-backup' }"),
        spaces="drive",
        pageSize=20,
        orderBy="modifiedTime desc",
        fields="files(id,name,size,modifiedTime)",
    ).execute()
    files = result.get("files", [])
    return files[0] if files else None


def latest_backup(user_id: str) -> dict | None:
    remote = _matching_file(drive_service(user_id))
    if not remote:
        return None
    return {"file": remote.get("name", FILE_NAME), "size_bytes": int(remote.get("size", 0)),
            "modified_time": remote.get("modifiedTime")}


def upload_backup(*, user_id: str, password: str) -> dict:
    drive = drive_service(user_id)
    with tempfile.TemporaryDirectory(prefix="deep-thought-backup-") as temp:
        directory = Path(temp)
        directory.chmod(0o700)
        archive, manifest = _dump_databases(directory)
        encrypted = directory / FILE_NAME
        _encrypt(archive, encrypted, password)
        media = MediaFileUpload(str(encrypted), mimetype="application/octet-stream", resumable=True,
                                chunksize=8 * 1024 * 1024)
        existing = _matching_file(drive)
        if existing:
            saved = drive.files().update(
                fileId=existing["id"], media_body=media,
                body={"name": FILE_NAME}, fields="id,name,size,modifiedTime",
            ).execute()
        else:
            saved = drive.files().create(
                body={"name": FILE_NAME, "mimeType": "application/octet-stream",
                      "appProperties": {"app": "deep-thought", "kind": "database-backup"}},
                media_body=media, fields="id,name,size,modifiedTime",
            ).execute()
        return {"file": saved.get("name", FILE_NAME), "size_bytes": int(saved.get("size", 0)),
                "modified_time": saved.get("modifiedTime"),
                "database_count": len(manifest["databases"])}


def _validate_archive(archive: Path) -> dict:
    expected = {"manifest.json", "memory.dump", "vectors.dump"}
    with zipfile.ZipFile(archive, "r") as package:
        names = set(package.namelist())
        if names != expected:
            raise ValueError("The backup archive does not contain the expected database dumps.")
        manifest = json.loads(package.read("manifest.json"))
        if manifest.get("format") != 1:
            raise ValueError("This backup format is not supported by this app version.")
        for label in ("memory", "vectors"):
            record = manifest.get("databases", {}).get(label, {})
            filename = f"{label}.dump"
            if record.get("file") != filename:
                raise ValueError("The backup manifest is invalid.")
            digest = hashlib.sha256()
            with package.open(filename) as source:
                for chunk in iter(lambda: source.read(_CHUNK_SIZE), b""):
                    digest.update(chunk)
            if digest.hexdigest() != record.get("sha256"):
                raise ValueError(f"Integrity check failed for {label} database dump.")
        package.extractall(archive.parent)
    return manifest


def _create_database(name: str, maintenance: str) -> None:
    config = postgres_config()
    config["dbname"] = maintenance
    with psycopg.connect(**config, autocommit=True) as connection:
        connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))


def _database_exists(name: str, maintenance: str) -> bool:
    config = postgres_config()
    config["dbname"] = maintenance
    with psycopg.connect(**config) as connection:
        return bool(connection.execute("SELECT 1 FROM pg_database WHERE datname=%s", (name,)).fetchone())


def _restore_one(dump: Path, database: str, environment: dict[str, str]) -> None:
    _run_pg([
        _pg_bin("pg_restore"), "--no-owner", "--no-acl", "--exit-on-error",
        "--dbname", database, str(dump),
    ], environment)


def _validate_restored(database: str, *, vector: bool) -> None:
    config = vector_postgres_config() if vector else postgres_config()
    config["dbname"] = database
    with psycopg.connect(**config) as connection:
        rows = connection.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema='public'"
        ).fetchall()
        tables = {row[0] for row in rows}
        required = {"memory_embeddings"} if vector else {"memories", "expenses"}
        if not required.issubset(tables):
            raise ValueError(f"Restored database {database} is missing required application tables.")
        if vector and not connection.execute(
            "SELECT 1 FROM pg_extension WHERE extname='vector'"
        ).fetchone():
            raise ValueError("Restored vector database does not have pgvector enabled.")


def _switch_databases(stage_names: list[str], targets: list[str], maintenance: str) -> list[str]:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    old_names = [f"dt_previous_{stamp}_{index}" for index, _name in enumerate(targets)]
    admin = postgres_config()
    admin["dbname"] = maintenance
    renamed_old: list[tuple[str, str]] = []
    renamed_new: list[tuple[str, str]] = []
    try:
        with psycopg.connect(**admin, autocommit=True) as connection:
            for target, old in zip(targets, old_names):
                connection.execute(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=%s AND pid<>pg_backend_pid()",
                    (target,),
                )
                connection.execute(sql.SQL("ALTER DATABASE {} RENAME TO {}").format(
                    sql.Identifier(target), sql.Identifier(old)))
                renamed_old.append((old, target))
            for stage, target in zip(stage_names, targets):
                connection.execute(sql.SQL("ALTER DATABASE {} RENAME TO {}").format(
                    sql.Identifier(stage), sql.Identifier(target)))
                renamed_new.append((target, stage))
    except Exception:
        with psycopg.connect(**admin, autocommit=True) as connection:
            for target, stage in reversed(renamed_new):
                connection.execute(sql.SQL("ALTER DATABASE {} RENAME TO {}").format(
                    sql.Identifier(target), sql.Identifier(stage)))
            for old, target in reversed(renamed_old):
                connection.execute(sql.SQL("ALTER DATABASE {} RENAME TO {}").format(
                    sql.Identifier(old), sql.Identifier(target)))
        raise
    return old_names


def restore_backup(*, user_id: str, password: str) -> dict:
    drive = drive_service(user_id)
    remote = _matching_file(drive)
    if not remote:
        raise FileNotFoundError("No Deep Thought backup was found in the connected Drive account.")
    memory = postgres_config()
    vectors = vector_postgres_config()
    maintenance = os.getenv("POSTGRES_MAINTENANCE_DB", "postgres")
    targets = [str(memory["dbname"]), str(vectors["dbname"])]
    with tempfile.TemporaryDirectory(prefix="deep-thought-restore-") as temp:
        directory = Path(temp)
        directory.chmod(0o700)
        encrypted = directory / FILE_NAME
        request = drive.files().get_media(fileId=remote["id"])
        with encrypted.open("wb") as output:
            downloader = MediaIoBaseDownload(output, request, chunksize=8 * 1024 * 1024)
            done = False
            while not done:
                _status, done = downloader.next_chunk()
        archive = directory / "backup.zip"
        _decrypt(encrypted, archive, password)
        manifest = _validate_archive(archive)
        environment = _pg_environment([memory, vectors], directory)
        token = uuid.uuid4().hex[:10]
        stages = [f"dt_restore_{token}_memory", f"dt_restore_{token}_vectors"]
        created: list[str] = []
        try:
            for stage in stages:
                _create_database(stage, maintenance)
                created.append(stage)
            _restore_one(directory / "memory.dump", stages[0], environment)
            _restore_one(directory / "vectors.dump", stages[1], environment)
            _validate_restored(stages[0], vector=False)
            _validate_restored(stages[1], vector=True)
            old_names = _switch_databases(stages, targets, maintenance)
            created.clear()
        finally:
            if created:
                admin = postgres_config()
                admin["dbname"] = maintenance
                with psycopg.connect(**admin, autocommit=True) as connection:
                    for stage in created:
                        if _database_exists(stage, maintenance):
                            connection.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(stage)))
        return {"file": remote.get("name", FILE_NAME), "modified_time": remote.get("modifiedTime"),
                "restored_databases": targets, "local_rollback_databases": old_names,
                "created_at": manifest.get("created_at")}
