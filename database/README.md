# PostgreSQL and Supabase

The Flask application uses the SQLAlchemy models in the project-root
`database.py`. Set `DATABASE_URL` to use PostgreSQL; without it, the app keeps
using `instance/recruitment.db` (SQLite). PostgreSQL tables are created from
those Flask models when the app starts.

## Connect a new Supabase database

1. Create a Supabase project and copy its PostgreSQL connection string from
   **Project Settings → Database → Connection string**. Use the direct
   connection or Session Pooler URL suitable for your hosting environment.
2. Open the project-root `.env` file and set `DATABASE_URL` to that connection
   string. Include `?sslmode=require` if it is not already included. The
   password must be URL-encoded if it contains reserved URL characters.
   `.env` is ignored by Git; never commit it or share the connection string.
3. Set a long, unique `SECRET_KEY` in `.env`.
4. Install dependencies with `pip install -r requirements.txt` and start the
   Flask app. It loads `.env` from the project directory and creates its
   SQLAlchemy tables on startup.

PowerShell local example:

```powershell
$env:DATABASE_URL = "postgresql://postgres.[PROJECT-REF]:[PASSWORD]@[HOST]:5432/postgres?sslmode=require"
python app.py
```

Alternatively, edit `.env` with the same value and run `python app.py`.
In Render or another host, add `DATABASE_URL` and `SECRET_KEY` as secret
environment variables; the host does not read your local `.env`.
When `DATABASE_URL` is set, the app does not use SQLite as a fallback if the
PostgreSQL connection fails; startup errors are reported.

## Copy existing SQLite records

Back up the SQLite database first and stop the app while copying. The migration
script copies the current Flask application's matching tables and IDs into
PostgreSQL. It creates the model tables, refuses to write into any non-empty
application table, stops if it finds populated SQLite fields with no matching
Flask model, and keeps the SQLite source unchanged.

```powershell
$env:DATABASE_URL = "postgresql://postgres.[PROJECT-REF]:[PASSWORD]@[HOST]:5432/postgres?sslmode=require"
$env:SQLITE_DATABASE_PATH = "C:\path\to\instance\recruitment.db"
python migrate_sqlite_to_postgres.py
```

`SQLITE_DATABASE_PATH` is optional and defaults to
`$DATA_DIR\instance\recruitment.db` (`DATA_DIR` defaults to this project's
folder). The destination must be PostgreSQL and its
application tables must be empty. Resolve any duplicate applications or other
constraint violations in the SQLite source before retrying. Keep the original
database as a backup and verify record counts and workflows after the copy.

The database migration does not copy CV files, generated reports, or other
files from `uploads` and `reports`. Copy those separately to persistent storage
and preserve their paths, or implement a storage integration before removing
the old disk.

## Important: do not run the alternate SQL scripts for this Flask app

`schema.sql`, `indexes.sql`, and `rls_policies.sql` describe a different,
Supabase-Auth-based data model. They are not the schema used by this Flask
application, and its custom HR/candidate login is not connected to Supabase
Auth. Do not run these scripts as part of this Flask migration. The app uses
its own authentication and route-level ownership checks; Supabase RLS policies
for the alternate schema do not secure these Flask tables.

The app's startup `create_all()` creates missing tables but does not alter
existing PostgreSQL tables when models change. Apply future schema changes with
explicit, reviewed database migrations before deploying the updated app.
