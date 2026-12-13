"""Admin commands, run inside the api container:

python -m docintel.cli create-user --email a@b.c --role admin   (prompts for the password)
python -m docintel.cli create-api-key --email a@b.c --name eval  (prints the key once)
python -m docintel.cli retention                                (daily, from cron; idempotent)
python -m docintel.cli migrate-dbos   (DBOS system tables as docintel_owner; `make migrate` runs it)
python -m docintel.cli reindex        (embeds invoices left without one; exit 1 on misses)
"""

import argparse
import asyncio
import logging
import os
import sys
from collections.abc import Awaitable
from datetime import timedelta
from getpass import getpass
from pathlib import Path
from urllib.parse import quote

from sqlalchemy import delete, func, insert, make_url, select
from sqlalchemy.exc import IntegrityError

from docintel import blob
from docintel.api.erasure import Busy, erase_file
from docintel.auth import ratelimit
from docintel.auth.audit import audit
from docintel.auth.passwords import hash_password
from docintel.auth.sessions import new_api_key, sha256
from docintel.config import get_settings
from docintel.db.models import ApiKey, File, SearchRequest, User
from docintel.db.session import get_sessionmaker, session_scope

log = logging.getLogger(__name__)
MIN_PASSWORD = 12


def read_password() -> str:
    password = getpass("Password: ")
    if len(password) < MIN_PASSWORD:
        sys.exit(f"refused: the password needs at least {MIN_PASSWORD} characters")
    if getpass("Repeat: ") != password:
        sys.exit("refused: the passwords differ")
    return password


async def create_user(email: str, role: str, password: str) -> None:
    try:
        async with session_scope() as s:
            uid = (
                await s.execute(
                    insert(User)
                    .values(email=email, role=role, password_hash=hash_password(password))
                    .returning(User.id)
                )
            ).scalar_one()
    except IntegrityError:
        sys.exit("refused: user exists")  # never echo the statement: it holds the hash
    await audit(None, "user_created", "user", uid, None)
    print(f"created {role} {uid}")


async def create_api_key(email: str, name: str) -> None:
    key = new_api_key()
    async with session_scope() as s:
        uid = (
            await s.execute(
                select(User.id).where(func.lower(User.email) == email, User.disabled_at.is_(None))
            )
        ).scalar_one_or_none()
        if uid is None:
            sys.exit("no such active user")
        kid = (
            await s.execute(
                insert(ApiKey)
                .values(key_sha256=sha256(key), user_id=uid, name=name)
                .returning(ApiKey.id)
            )
        ).scalar_one()
    await audit(None, "api_key_created", "api_key", kid, None)
    print(key)


async def retention() -> None:
    """Spec §14 retention, idempotent. (1) With RETENTION_DAYS set, erase live files uploaded
    longer ago (as DELETE /files/{id} does; a file being processed waits for the next run).
    (2) Delete the blobs of every erased file: retries erasures whose blob delete failed.
    (3) Purge search_requests older than an hour and stale rate-limit windows.
    A failed erase or blob delete is logged with IDs and the run goes on; it exits 1 at the end."""
    days = get_settings().RETENTION_DAYS
    erased = busy = failed = 0
    if days:
        async with session_scope() as s:
            old = await s.scalars(
                select(File.id).where(
                    File.deleted_at.is_(None),
                    File.created_at < func.now() - timedelta(days=days),
                )
            )
            ids = list(old)
        for fid in ids:
            try:
                erased += await erase_file(fid, None, None)
            except Busy:
                busy += 1
            except Exception as e:  # one bad file must not stop the sweep
                failed += 1
                log.warning(
                    "retention erase failed", extra={"file_id": str(fid), "error": type(e).__name__}
                )
    # ponytail: one LIST per erased file per run (delete_prefix is idempotent); add a
    # "blobs gone" column if erased files reach the hundreds of thousands.
    async with session_scope() as s:
        gone = list(
            await s.execute(select(File.id, File.blob_prefix).where(File.deleted_at.is_not(None)))
        )
    objects = 0
    for fid, prefix in gone:
        try:
            objects += await blob.delete_prefix(prefix + "/")
        except Exception as e:
            failed += 1
            log.warning(
                "retention blob delete failed",
                extra={"file_id": str(fid), "error": type(e).__name__},
            )
    async with session_scope() as s:
        purged = (
            await s.execute(
                delete(SearchRequest).where(
                    SearchRequest.created_at < func.now() - timedelta(hours=1)
                )
            )
        ).rowcount  # type: ignore[attr-defined]
    await ratelimit.purge(force=True)
    print(
        f"retention: erased {erased} files ({busy} busy), deleted {objects} blob objects, "
        f"{failed} failures, purged {purged} search requests"
    )
    if failed:
        sys.exit(1)


async def reindex() -> None:
    """I12: embed every invoice without a current embedding (the embedder was down past the index
    stage's retries, or the model changed). Prints counts only; exits 1 if any still failed."""
    from docintel.search.embed import index_invoice, unindexed

    ids = await unindexed()
    missed = 0
    for invoice_id in ids:
        if not await index_invoice(invoice_id):
            missed += 1
    print(f"reindex: {len(ids) - missed} of {len(ids)} invoices embedded")
    if missed:
        sys.exit(1)


def dbos_owner_url() -> str:
    """Like alembic/env.py: DATABASE_OWNER_URL (host-side `make migrate`), else the owner password
    secret. Read here, never passed as an argument, so no process list shows the password."""
    url = os.environ.get("DATABASE_OWNER_URL")
    if not url:
        password = Path("/run/secrets/db_owner_password").read_text().strip()
        url = f"postgresql://docintel_owner:{quote(password, safe='')}@db:5432/docintel"
    dbos_url = make_url(url).set(drivername="postgresql", database="docintel_dbos")
    return dbos_url.render_as_string(hide_password=False)


def migrate_dbos() -> None:
    from dbos import DBOS

    DBOS.migrate(dbos_owner_url())
    print("dbos: system tables up to date")


async def _run(command: Awaitable[None]) -> None:
    try:
        await command
    finally:
        await get_sessionmaker().kw["bind"].dispose()


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="docintel.cli")
    sub = p.add_subparsers(dest="cmd", required=True)
    u = sub.add_parser("create-user")
    u.add_argument("--email", required=True, type=lambda e: e.strip().lower())
    u.add_argument("--role", required=True, choices=("viewer", "reviewer", "admin"))
    k = sub.add_parser("create-api-key")
    k.add_argument("--email", required=True, type=lambda e: e.strip().lower())
    k.add_argument("--name", required=True)
    sub.add_parser("retention")
    sub.add_parser("migrate-dbos")
    sub.add_parser("reindex")
    args = p.parse_args(argv)
    if args.cmd == "migrate-dbos":
        migrate_dbos()
        return
    if args.cmd == "create-user":
        command = create_user(args.email, args.role, read_password())
    elif args.cmd == "retention":
        command = retention()
    elif args.cmd == "reindex":
        command = reindex()
    else:
        command = create_api_key(args.email, args.name)
    asyncio.run(_run(command))


if __name__ == "__main__":
    main()
