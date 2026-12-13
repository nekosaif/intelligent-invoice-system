# infra: the database image and secrets

## PostgreSQL image (`infra/postgres/`)

One Postgres holds everything the system stores apart from files: the application tables, the full-text index, the vectors, the trigram indexes, the job queue and the workflow state. That replaces a separate queue broker and a separate vector database.

`Dockerfile` builds on `postgres:18.7-trixie`, pinned by digest (it removes the unused `gosu`; see `docs/security.md`), and compiles two extensions from their release tarballs:

| Extension | Version | Used for |
|---|---|---|
| `vector` (pgvector) | 1.0.0 | The 1024-dimension `halfvec` invoice embeddings and their HNSW index |
| `pg_textsearch` | 1.6.1 | BM25 ranking for keyword search (`USING bm25`). Loaded through `shared_preload_libraries` |
| `pg_trgm` | ships with Postgres | Trigram indexes on normalized supplier names and invoice numbers |

Each tarball is checked against a pinned SHA-256 before it is unpacked, so a changed release fails the build. pgvector is built with `OPTFLAGS=""`, which produces portable code instead of code tuned to the build machine's CPU, so the image runs on any x86-64 host. The final image contains the installed files only, not the compiler.

The workflow engine (DBOS) keeps its state in a second database, `docintel_dbos`, on the same server. Its queues are ordinary tables.

## `init.sql`

Postgres runs this once, the first time the container starts with an empty data volume. It reads the role passwords from the Docker secrets at that moment.

It creates two roles besides the `postgres` superuser:

| Role | Purpose |
|---|---|
| `docintel_owner` | Owns both databases and their schemas. Runs migrations (`make migrate`) and creates the DBOS system tables |
| `docintel_app` | The runtime role of the api and the worker. Can read and write tables but not change the schema |

What else it sets up:

- the three extensions in the `docintel` database;
- `CONNECT` revoked from `PUBLIC` on every database, then granted to `docintel_app` on the two it needs;
- default privileges, so every table the owner creates later is readable and writable by the app role, and functions the owner creates are not executable by everyone (migrations grant `EXECUTE` function by function);
- the `docintel_dbos` database with a `dbos` schema owned by the owner, with the app role allowed to use its tables, sequences and functions.

Migration `0001_initial` (in `services/core/alembic/`) then takes away more. The app role cannot update or delete rows in `audit_log` and `corrections`, and cannot write to `alembic_version`.

Because the passwords are read only at first start, changing a password file later does nothing until the volume is recreated (`docker compose down -v`, which deletes all data) or the password is changed in the database with `ALTER ROLE`.

The compose service runs the image as the `postgres` user with a read-only root filesystem, data in the `dbdata` volume, on the internal `data` network only, with a 2 GB memory limit. It publishes no port in the dev stack. The test stack (`compose.test.yaml`) publishes it on `127.0.0.1:55432` for the integration tests.

### Existing volumes and the Debian 13 collation change

`trixie` is Debian 13, whose glibc is newer than the one in Debian 12 images. A `dbdata` volume created by an older image keeps indexes sorted by the old glibc's collation rules, so the new image can return wrong results or miss rows on text indexes, and Postgres warns about a collation version mismatch. A fresh volume is not affected. For an existing one, after the first start on the new image, connect as the superuser and run, for each database (`docintel` and `docintel_dbos`):

```sql
REINDEX DATABASE docintel;
ALTER DATABASE docintel REFRESH COLLATION VERSION;
```

Do the `REINDEX` first: the refresh only records the new version, it does not rebuild anything. Take a backup before you start. This procedure has not been run against an older volume here.

## Secrets

```bash
make secrets
```

This creates `secrets/` (mode 0700) and fills in any file that is missing. It never overwrites an existing secret, with one exception: `session_secret` is regenerated if it is shorter than 48 bytes. `make up` and `make up-test` run it first. `secrets/` is git-ignored and must never be committed.

| File | Content | Used by |
|---|---|---|
| `db_password` | 24 random bytes, base64 | The `postgres` superuser |
| `db_owner_password`, `db_app_password` | 24 random bytes each | The two roles above |
| `database_url` | `postgresql+psycopg://docintel_app:...@db:5432/docintel` | api and worker, as `DATABASE_URL` |
| `master_key` | 32 random bytes, base64 | Wraps the per-file encryption key of every stored file |
| `session_secret` | 48 random bytes, base64 | HMAC key for rate-limit keys and failed-login audit rows |
| `s3_access_key`, `s3_secret_key` | 24 random bytes each | The app's identity on the SeaweedFS S3 gateway |
| `s3_config.json` | That identity with Read, Write, List and Tagging rights, no Admin | SeaweedFS S3 gateway |
| `jwt_volume_write`, `jwt_volume_read`, `jwt_filer_write`, `jwt_filer_read` | 24 random bytes each | Combined into `seaweedfs_security.toml` |
| `seaweedfs_security.toml` | JWT signing keys for SeaweedFS volume and filer reads and writes | SeaweedFS |

The files are mode 0644 inside the 0700 directory, because compose bind-mounts them unchanged into containers that each run as their own user. Containers see them under `/run/secrets/`. The parser and OCR containers get none.

Because the app's S3 identity has no Admin right, the bucket is created by `make bucket` (run by `make up`) from inside the blob container.

Losing `master_key` makes every stored file unreadable. Back it up together with the volumes.

`anthropic_api_key` is created empty by `make secrets` and mounted on the worker only; paste the key there to use the cloud provider. An empty file counts as no key. The migration job reads `db_owner_password` inside its own process, so the password never appears in a process list.
