import os, sqlite3, json
from pathlib import Path

DB = os.getenv("APP_DB", "./teacher.db")

def init_db():
    # The configured path may point at a data/ dir that does not exist yet.
    parent = Path(DB).expanduser().resolve().parent
    parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB) as con:
        con.execute("""CREATE TABLE IF NOT EXISTS progress(
          user_id TEXT PRIMARY KEY,
          data TEXT NOT NULL
        )""")
        con.execute("""CREATE TABLE IF NOT EXISTS users(
          id TEXT PRIMARY KEY,
          email TEXT UNIQUE NOT NULL,
          password_hash TEXT NOT NULL,
          role TEXT NOT NULL CHECK(role IN ('student','teacher')),
          created_at INTEGER NOT NULL
        )""")
        # Boards registered in Firmware Studio. Kept here (not in memory) so they survive a restart.
        con.execute("""CREATE TABLE IF NOT EXISTS devices(
          device_id TEXT PRIMARY KEY,
          ip TEXT NOT NULL DEFAULT '',
          fqbn TEXT NOT NULL,
          token TEXT NOT NULL DEFAULT '',
          label TEXT NOT NULL DEFAULT '',
          registered REAL NOT NULL
        )""")

def get_progress(user_id: str):
    with sqlite3.connect(DB) as con:
        row = con.execute("SELECT data FROM progress WHERE user_id=?", (user_id,)).fetchone()
        return json.loads(row[0]) if row else {"user_id": user_id, "skills": {}, "history": []}

def save_progress(user_id: str, data: dict):
    with sqlite3.connect(DB) as con:
        con.execute(
            "INSERT INTO progress(user_id,data) VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET data=excluded.data",
            (user_id, json.dumps(data))
        )


def get_user_by_email(email: str):
    with sqlite3.connect(DB) as con:
        row = con.execute(
            "SELECT id, email, password_hash, role, created_at FROM users WHERE email=?",
            (email.lower().strip(),)
        ).fetchone()
        if not row:
            return None
        return {
            "id": row[0],
            "email": row[1],
            "password_hash": row[2],
            "role": row[3],
            "created_at": row[4],
        }


def get_user_by_id(user_id: str):
    with sqlite3.connect(DB) as con:
        row = con.execute(
            "SELECT id, email, password_hash, role, created_at FROM users WHERE id=?",
            (user_id,)
        ).fetchone()
        if not row:
            return None
        return {
            "id": row[0],
            "email": row[1],
            "password_hash": row[2],
            "role": row[3],
            "created_at": row[4],
        }


def create_user(user_id: str, email: str, password_hash: str, role: str, created_at: int):
    with sqlite3.connect(DB) as con:
        con.execute(
            "INSERT INTO users(id,email,password_hash,role,created_at) VALUES(?,?,?,?,?)",
            (user_id, email.lower().strip(), password_hash, role, created_at),
        )


# ── Devices (Firmware Studio) ────────────────────────────────────────────

_DEVICE_COLS = ("device_id", "ip", "fqbn", "token", "label", "registered")


def save_device(device: dict):
    """Insert a device, or update it if that device_id is already registered (a board re-registering
    after it got a new IP)."""
    with sqlite3.connect(DB) as con:
        con.execute(
            "INSERT INTO devices(device_id,ip,fqbn,token,label,registered) VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(device_id) DO UPDATE SET ip=excluded.ip, fqbn=excluded.fqbn, token=excluded.token, "
            "label=excluded.label, registered=excluded.registered",
            tuple(device[c] for c in _DEVICE_COLS),
        )


def get_device(device_id: str):
    with sqlite3.connect(DB) as con:
        row = con.execute(f"SELECT {','.join(_DEVICE_COLS)} FROM devices WHERE device_id=?", (device_id,)).fetchone()
        return dict(zip(_DEVICE_COLS, row)) if row else None


def list_devices():
    with sqlite3.connect(DB) as con:
        rows = con.execute(f"SELECT {','.join(_DEVICE_COLS)} FROM devices ORDER BY registered DESC").fetchall()
        return [dict(zip(_DEVICE_COLS, r)) for r in rows]
