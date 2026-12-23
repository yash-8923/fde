"""Database helpers. One short connection for each job, no pool."""
import base64, hashlib, os
from pathlib import Path

import psycopg
from cryptography.fernet import Fernet
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb


def connect():
    return psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, row_factory=dict_row)


def init_db():
    with connect() as c:
        c.execute((Path(__file__).parent / "schema.sql").read_text(encoding="utf-8"))


def _fernet():
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(os.environ["APP_SECRET"].encode()).digest()))


def tenant_id(api_key):
    return hashlib.sha256(api_key.encode()).hexdigest()[:16]


def ensure_tenant(c, api_key, poll=False):
    """Create the tenant if it is new. Returns its id. poll=True is never switched off again."""
    tid = tenant_id(api_key)
    c.execute(
        "INSERT INTO tenants (id, api_key_enc, poll) VALUES (%s, %s, %s) "
        "ON CONFLICT (id) DO UPDATE SET poll = tenants.poll OR EXCLUDED.poll",
        (tid, _fernet().encrypt(api_key.encode()).decode(), poll))
    return tid


def tenant_key(c, tid):
    row = c.execute("SELECT api_key_enc FROM tenants WHERE id = %s", (tid,)).fetchone()
    return _fernet().decrypt(row["api_key_enc"].encode()).decode()


def add_event(c, tid, ndr_id, kind, **detail):
    c.execute("INSERT INTO timeline_events (tenant_id, ndr_id, kind, detail) VALUES (%s, %s, %s, %s)",
              (tid, ndr_id, kind, Jsonb(detail)))
