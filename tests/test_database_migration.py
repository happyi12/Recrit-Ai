import os
import tempfile
import unittest

from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.engine import URL

from database import db, get_database_uri
from migrate_sqlite_to_postgres import copy_sqlite_to_target


class DatabaseMigrationTests(unittest.TestCase):
    def test_database_url_uses_psycopg_and_supports_sqlite_fallback(self):
        postgres_url = (
            "postgresql+psycopg://user:password@db.example.com:5432/recruitment"
        )
        self.assertEqual(
            get_database_uri(
                ".", "postgresql://user:password@db.example.com:5432/recruitment"
            ),
            postgres_url,
        )
        self.assertEqual(
            get_database_uri(
                ".", "postgres://user:password@db.example.com:5432/recruitment"
            ),
            postgres_url,
        )
        self.assertEqual(
            get_database_uri("C:\\recruitment", ""),
            "sqlite:///C:\\recruitment\\instance\\recruitment.db",
        )

    def test_copy_preserves_ids_and_refuses_nonempty_targets(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = os.path.join(temp_dir, "source.db")
            source_engine = create_engine(URL.create("sqlite", database=source_path))
            target_engine = create_engine(
                URL.create("sqlite", database=os.path.join(temp_dir, "target.db"))
            )
            try:
                db.metadata.create_all(source_engine)
                hr_table = db.metadata.tables["hr_user"]
                with source_engine.begin() as connection:
                    connection.execute(
                        hr_table.insert().values(
                            id=41, username="reviewer", password="hashed",
                            company="Example",
                        )
                    )

                copied = copy_sqlite_to_target(
                    URL.create("sqlite", database=source_path), target_engine
                )
                self.assertEqual(copied["hr_user"], 1)
                with target_engine.connect() as connection:
                    migrated = connection.execute(
                        select(hr_table.c.id, hr_table.c.username)
                    ).one()
                self.assertEqual(tuple(migrated), (41, "reviewer"))

                with self.assertRaisesRegex(RuntimeError, "non-empty"):
                    copy_sqlite_to_target(
                        URL.create("sqlite", database=source_path), target_engine
                    )
            finally:
                source_engine.dispose()
                target_engine.dispose()

    def test_copy_refuses_unmapped_source_data_before_creating_target_tables(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = os.path.join(temp_dir, "source.db")
            source_engine = create_engine(URL.create("sqlite", database=source_path))
            target_engine = create_engine(
                URL.create("sqlite", database=os.path.join(temp_dir, "target.db"))
            )
            try:
                db.metadata.create_all(source_engine)
                with source_engine.begin() as connection:
                    connection.execute(text(
                        "CREATE TABLE legacy_data (value TEXT NOT NULL)"
                    ))
                    connection.execute(text(
                        "INSERT INTO legacy_data (value) VALUES ('keep me')"
                    ))

                with self.assertRaisesRegex(RuntimeError, "no matching Flask model"):
                    copy_sqlite_to_target(
                        URL.create("sqlite", database=source_path), target_engine
                    )
                self.assertEqual(inspect(target_engine).get_table_names(), [])
            finally:
                source_engine.dispose()
                target_engine.dispose()


if __name__ == "__main__":
    unittest.main()
