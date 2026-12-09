import os
from pathlib import Path
import psycopg2
from dotenv import dotenv_values, load_dotenv

BASE_DIR = Path(__file__).resolve().parent
ENV_FILE = BASE_DIR / ".env"
# Untracked file for secrets such as COLLECTOR_ADMIN_KEY (see .gitignore).
LOCAL_ENV_FILE = BASE_DIR / ".env.local"

# Precedence: real environment variables > .env.local > .env
#
# `flask run` loads .env into the environment by itself before this module is
# imported, so a plain load_dotenv(.env.local) would lose to .env. A value
# counts as coming from .env when it equals the .env value; .env.local
# replaces those. Variables exported in the shell with other values still win.
_base = dotenv_values(ENV_FILE) if ENV_FILE.is_file() else {}
for _key, _value in (dotenv_values(LOCAL_ENV_FILE) if LOCAL_ENV_FILE.is_file() else {}).items():
    if _value is not None and (_key not in os.environ or os.environ[_key] == _base.get(_key)):
        os.environ[_key] = _value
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
