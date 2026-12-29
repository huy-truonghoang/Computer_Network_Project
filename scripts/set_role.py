"""Local operator only. Grant aggregate statistics access to an existing account."""
import argparse
from pathlib import Path
import sqlite3
from datetime import datetime, timezone

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("database", type=Path)
parser.add_argument("username")
parser.add_argument("role", choices=["admin", "parent"])
args = parser.parse_args()
with sqlite3.connect(args.database.resolve(strict=True).as_uri() + "?mode=rw", uri=True) as db:
    db.execute("BEGIN IMMEDIATE")
    owner = db.execute("SELECT id FROM parents WHERE username=?", (args.username,)).fetchone()
    if not owner:
        parser.error("Unknown account")
    pid = owner[0]
    current = db.execute("SELECT role FROM account_security WHERE parent_id=?", (pid,)).fetchone()
    db.execute("INSERT INTO account_security(parent_id,role,last_step) VALUES(?,?,-1) "
               "ON CONFLICT(parent_id) DO UPDATE SET role=excluded.role", (pid,args.role))
    db.execute("UPDATE auth_sessions SET revoked_at=? WHERE parent_id=? AND revoked_at IS NULL",
               (datetime.now(timezone.utc).isoformat(),pid))
    import getpass
    db.execute("CREATE TABLE IF NOT EXISTS role_changes (operator TEXT NOT NULL, parent_id INTEGER NOT NULL, "
               "old_role TEXT NOT NULL, new_role TEXT NOT NULL, changed_at TEXT NOT NULL)")
    db.execute("INSERT INTO role_changes VALUES(?,?,?,?,?)",
               (getpass.getuser(), pid, current[0] if current else "parent", args.role, datetime.now(timezone.utc).isoformat()))
print("Role updated. Sign in again.")
