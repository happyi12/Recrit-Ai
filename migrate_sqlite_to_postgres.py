"""Copy the Flask application's SQLite data into an empty PostgreSQL database."""
import os
from pathlib import Path

from sqlalchemy import MetaData, create_engine, func, inspect, select, text
from sqlalchemy.engine import URL
from sqlalchemy.sql.sqltypes import Integer
from dotenv import load_dotenv

from database import db, get_database_uri

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))


def copy_sqlite_to_target(source_url, target_engine):
    """Copy matching application tables into an empty target, preserving IDs."""
    source_engine = create_engine(source_url)
    target_tables = list(db.metadata.sorted_tables)
    copied_counts = {table.name: 0 for table in target_tables}

    try:
        with source_engine.connect() as source_connection:
            source_metadata = MetaData()
            source_metadata.reflect(bind=source_connection)

            target_table_names = {table.name for table in target_tables}
            unmapped_data = []
            for source_table in source_metadata.tables.values():
                if source_table.name not in target_table_names:
                    if source_connection.execute(
                        select(source_table).limit(1)
                    ).first():
                        unmapped_data.append(f"table {source_table.name}")
                    continue
                target_column_names = set(
                    db.metadata.tables[source_table.name].columns.keys()
                )
                for column_name in set(source_table.columns.keys()) - target_column_names:
                    if source_connection.execute(
                        select(source_table.c[column_name])
                        .where(source_table.c[column_name].is_not(None))
                        .limit(1)
                    ).first():
                        unmapped_data.append(
                            f"column {source_table.name}.{column_name}"
                        )
            if unmapped_data:
                raise RuntimeError(
                    "Migration stopped because SQLite contains data with no "
                    "matching Flask model: " + ", ".join(sorted(unmapped_data))
                )

            target_inspector = inspect(target_engine)
            existing_tables = set(target_inspector.get_table_names())
            with target_engine.connect() as target_connection:
                occupied_tables = [
                    table.name for table in target_tables
                    if table.name in existing_tables
                    and target_connection.execute(
                        select(1).select_from(table).limit(1)
                    ).first()
                ]
            if occupied_tables:
                raise RuntimeError(
                    "Refusing to copy into non-empty application tables: "
                    + ", ".join(sorted(occupied_tables))
                )

            db.metadata.create_all(target_engine)
            target_inspector = inspect(target_engine)
            outdated_tables = []
            for table in target_tables:
                actual_columns = {
                    column["name"] for column in target_inspector.get_columns(table.name)
                }
                missing_columns = set(table.columns.keys()) - actual_columns
                if missing_columns:
                    outdated_tables.append(
                        f"{table.name} ({', '.join(sorted(missing_columns))})"
                    )
            if outdated_tables:
                raise RuntimeError(
                    "PostgreSQL application tables have an outdated schema: "
                    + "; ".join(outdated_tables)
                )

            with target_engine.begin() as target_connection:
                for target_table in target_tables:
                    source_table = source_metadata.tables.get(target_table.name)
                    if source_table is None:
                        continue

                    source_columns = set(source_table.columns.keys())
                    target_column_names = set(target_table.columns.keys())
                    shared_columns = source_columns & target_column_names
                    result = source_connection.execution_options(
                        stream_results=True
                    ).execute(select(source_table))
                    while True:
                        rows = result.fetchmany(500)
                        if not rows:
                            break
                        values = [
                            {name: row._mapping[name] for name in shared_columns}
                            for row in rows
                        ]
                        if target_table.name == "application" \
                                and "scoring_version" not in source_columns:
                            for value in values:
                                value["scoring_version"] = "legacy"
                        target_connection.execute(target_table.insert(), values)
                        copied_counts[target_table.name] += len(values)

                if target_engine.dialect.name == "postgresql":
                    for target_table in target_tables:
                        primary_key = list(target_table.primary_key.columns)
                        if len(primary_key) != 1 \
                                or not isinstance(primary_key[0].type, Integer):
                            continue
                        column = primary_key[0]
                        sequence_name = target_connection.execute(
                            text("SELECT pg_get_serial_sequence(:table_name, :column_name)"),
                            {"table_name": target_table.name, "column_name": column.name},
                        ).scalar_one_or_none()
                        if not sequence_name:
                            continue
                        max_id = target_connection.execute(
                            select(func.max(column))
                        ).scalar_one()
                        target_connection.execute(
                            text(
                                "SELECT setval(CAST(:sequence_name AS regclass), "
                                ":last_value, :is_called)"
                            ),
                            {
                                "sequence_name": sequence_name,
                                "last_value": max_id if max_id is not None else 1,
                                "is_called": max_id is not None,
                            },
                        )

            return copied_counts
    finally:
        source_engine.dispose()


def main():
    if not os.environ.get("DATABASE_URL", "").strip():
        raise SystemExit("Set DATABASE_URL to the Supabase PostgreSQL connection string.")

    database_uri = get_database_uri(BASE_DIR)
    target_engine = create_engine(database_uri, pool_pre_ping=True)
    if target_engine.dialect.name != "postgresql":
        target_engine.dispose()
        raise SystemExit("DATABASE_URL must point to a PostgreSQL database.")

    data_dir = os.environ.get("DATA_DIR", BASE_DIR)
    source_path = Path(os.environ.get(
        "SQLITE_DATABASE_PATH",
        os.path.join(data_dir, "instance", "recruitment.db"),
    )).expanduser().resolve()
    if not source_path.is_file():
        target_engine.dispose()
        raise SystemExit(f"SQLite database not found: {source_path}")

    source_url = URL.create("sqlite", database=str(source_path))
    try:
        counts = copy_sqlite_to_target(source_url, target_engine)
    finally:
        target_engine.dispose()

    print("SQLite data copied. Rows by application table:")
    for table_name, count in counts.items():
        print(f"  {table_name}: {count}")
    print("Copy complete. Keep the SQLite database as a backup until verified.")


if __name__ == "__main__":
    main()
