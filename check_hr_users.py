"""Look up HR accounts without importing app.py or loading the AI model."""
import os

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

from database import get_database_uri

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))
DATA_DIR = os.environ.get("DATA_DIR", BASE_DIR)
DB_PATH = os.path.join(DATA_DIR, "instance", "recruitment.db")

if not os.environ.get("DATABASE_URL") and not os.path.exists(DB_PATH):
    print(f"No database found at {DB_PATH}. Have you run the app at least once?")
    raise SystemExit(1)

engine = create_engine(get_database_uri(DATA_DIR), pool_pre_ping=True)
try:
    with engine.connect() as connection:
        rows = connection.execute(
            text("SELECT id, username, company FROM hr_user ORDER BY id")
        ).all()
finally:
    engine.dispose()

if not rows:
    print("No HR accounts found yet. Sign up at /hr/signup first.")
else:
    print(f"{'ID':<4} {'Username':<20} {'Company'}")
    print("-" * 48)
    for row in rows:
        print(f"{row[0]:<4} {row[1]:<20} {row[2]}")
