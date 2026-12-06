import os
from pathlib import Path
import psycopg2
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
ENV_FILE = BASE_DIR / ".env"
# Untracked file for secrets such as COLLECTOR_ADMIN_KEY (see .gitignore).
LOCAL_ENV_FILE = BASE_DIR / ".env.local"

# Precedence: real environment variables > .env.local > .env
load_dotenv(dotenv_path=LOCAL_ENV_FILE)
load_dotenv(dotenv_path=ENV_FILE)

def get_db_connection():
    return psycopg2.connect(
        host = os.environ["DB_HOST"],
        user = os.environ["DB_USER"],
        dbname = os.environ["DB_NAME"],
        password = os.environ["DB_PASSWORD"],
        port = os.environ["DB_PORT"],
        connect_timeout=5
        )
