"""Root test configuration.

Unit tests need no database. Integration tests (tests/integration) run against
a *disposable* Postgres database named by TEST_POSTGRES_DB - it is dropped and
recreated on every run, so it must end in "_test". The override has to happen
here, before any test module imports `app.core.config` (settings are built once
at import time).
"""

import os

# .env may point at a shared Redis. Tests must not read or write its cache: rows from
# the disposable database would show up on whatever else uses it.
os.environ["REDIS_URL"] = "redis://127.0.0.1:1/0"

TEST_DB = os.environ.get("TEST_POSTGRES_DB")
if TEST_DB:
    if not TEST_DB.endswith("_test"):
        raise RuntimeError("TEST_POSTGRES_DB must end with '_test' - it is dropped and recreated on every run")
    os.environ["POSTGRES_DB"] = TEST_DB
    # An empty DATABASE_URL disables the URL path so the POSTGRES_* parts (and the
    # disposable DB above) are used - never drop a database a DATABASE_URL points at.
    os.environ["DATABASE_URL"] = ""
