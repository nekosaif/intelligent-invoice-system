"""Print a Mermaid erDiagram of the database, read from the ORM metadata (services/core/src/docintel/db/models.py).

    cd services/core && env -u PYTHONPATH uv run python ../../scripts/erd.py

docs/schema.md embeds the output. Relations come from real foreign keys only: `corrections` and `audit_log` hold bare
IDs on purpose (see the models' docstring), so they appear without lines.
"""

import re

from docintel.db.models import Base


def mermaid_type(col) -> str:
    # Mermaid attribute types allow no spaces, commas or parentheses: NUMERIC(18, 4) -> NUMERIC_18_4.
    t = col.type.compile(dialect=_dialect()) if not hasattr(col.type, "dim") else f"HALFVEC({col.type.dim})"
    return re.sub(r"\W+", "_", t).strip("_")


def _dialect():
    from sqlalchemy.dialects import postgresql

    return postgresql.dialect()


def main() -> None:
    print("erDiagram")
    for table in Base.metadata.sorted_tables:
        for fk in sorted(table.foreign_keys, key=lambda f: f.parent.name):
            parent = fk.column.table.name
            many = "o|" if fk.parent.nullable else "||"  # nullable FK: the child may have no parent
            one_to_one = fk.parent.unique
            print(f'    {parent} {many}--{"o|" if one_to_one else "o{"} {table.name} : "{fk.parent.name}"')
    for table in Base.metadata.sorted_tables:
        print(f"    {table.name} {{")
        for col in table.columns:
            keys = ",".join(k for k, on in (("PK", col.primary_key), ("FK", bool(col.foreign_keys))) if on)
            print(f"        {mermaid_type(col)} {col.name}{' ' + keys if keys else ''}")
        print("    }")


if __name__ == "__main__":
    main()
