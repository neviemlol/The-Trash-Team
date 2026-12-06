"""Apply pending SQL migrations from ./migrations to the database in .env.

Usage:  python migrate.py            apply pending migrations
        python migrate.py --status   list applied / pending migrations

Each migration file runs in its own transaction and is recorded in
public.schema_migrations, so running this again is safe.
"""
import sys
from pathlib import Path

from db import get_db_connection

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def main():
    files = sorted(MIGRATIONS_DIR.glob("*.sql"))
    connection = get_db_connection()
    try:
        with connection:
            with connection.cursor() as cursor:
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS public.schema_migrations (
                        filename   text PRIMARY KEY,
                        applied_at timestamptz NOT NULL DEFAULT now()
                    )
                """)
                cursor.execute("SELECT filename FROM public.schema_migrations")
                applied = {row[0] for row in cursor.fetchall()}

        pending = [f for f in files if f.name not in applied]
        if "--status" in sys.argv:
            for f in files:
                print(("applied  " if f.name in applied else "pending  ") + f.name)
            return

        if not pending:
            print("Database is up to date.")
            return

        for f in pending:
            print("Applying " + f.name + " ...")
            with connection:  # commits on success, rolls back on error
                with connection.cursor() as cursor:
                    # Serialize concurrent runs of this script.
                    cursor.execute("SELECT pg_advisory_xact_lock(724001)")
                    cursor.execute(
                        "SELECT 1 FROM public.schema_migrations WHERE filename = %s",
                        (f.name,),
                    )
                    if cursor.fetchone():
                        continue
                    cursor.execute(f.read_text(encoding="utf-8"))
                    cursor.execute(
                        "INSERT INTO public.schema_migrations (filename) VALUES (%s)",
                        (f.name,),
                    )
            print("Applied  " + f.name)
    finally:
        connection.close()


if __name__ == "__main__":
    main()
