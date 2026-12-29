import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import TypedDict
from agent.ogk_agent.policy.expiry import PolicyConfirmation, PolicyExpiry


class EmergencyState(TypedDict):
    emergency_locked: bool
    bonus_day: str | None
    bonus_seconds: float
    pending_os_lock: bool
# Lưu ngày theo dõi và tổng số giây đã dùng xuống SQLite để nó biết hôm nay đã dùng bao nhiêu sau khi
#tắt rồi mở lại
#connect() → mở kết nối tới file
#execute() → thực hiện câu SQL
#commit()  → xác nhận ghi thay đổi (trừ load )
#closing() → đóng kết nối khi dùng xong
SQLITE_TIMEOUT_SEC = 2.0


def ensure_emergency_schema(connection: sqlite3.Connection) -> None:
    """Create the emergency_state table if missing (safe for migrations)."""
    connection.execute("""
        CREATE TABLE IF NOT EXISTS emergency_state (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            emergency_locked INTEGER NOT NULL DEFAULT 0 CHECK (emergency_locked IN (0, 1)),
            bonus_day TEXT,
            bonus_seconds REAL NOT NULL DEFAULT 0 CHECK (bonus_seconds >= 0),
            pending_os_lock INTEGER NOT NULL DEFAULT 0 CHECK (pending_os_lock IN (0, 1))
        )
    """)


class CounterStore:
    #nhớ vị trí file, tạo thư mục và bảng nếu chưa có
    def __init__(self, db_path:Path):
        self.db_path=db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.db_path, timeout=SQLITE_TIMEOUT_SEC)) as connection:
            try:
                connection.execute("PRAGMA journal_mode=WAL")
                connection.execute("PRAGMA synchronous=NORMAL")
                connection.execute("PRAGMA busy_timeout=3000")
            except sqlite3.Error:
                pass
            connection.execute("""
                CREATE TABLE IF NOT EXISTS counter_state (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    quota_day TEXT NOT NULL,
                    used_seconds REAL NOT NULL CHECK (used_seconds >= 0)
                )
            """)
            # Đọc tên các cột đang có trong bảng.
            columns = {
                row[1]
                for row in connection.execute("PRAGMA table_info(counter_state)")
            }

            # Thêm cột nếu database cũ chưa có thông tin ân hạn.
            if "grace_deadline_unix" not in columns:
                connection.execute(
                    "ALTER TABLE counter_state ADD COLUMN grace_deadline_unix REAL"
                )

            if "grace_remaining_seconds" not in columns:
                connection.execute("""
                    ALTER TABLE counter_state
                    ADD COLUMN grace_remaining_seconds REAL NOT NULL DEFAULT 0
                """)
            if "base_quota_seconds" not in columns:
                connection.execute(
                    "ALTER TABLE counter_state ADD COLUMN base_quota_seconds REAL"
                )
            # Bảng riêng: nâng cấp DB cũ mà không xóa thời gian đã dùng.
            connection.execute("""
                CREATE TABLE IF NOT EXISTS policy_state (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    policy_json TEXT NOT NULL
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS app_budget_state (
                    group_id TEXT PRIMARY KEY, quota_day TEXT NOT NULL,
                    used_seconds REAL NOT NULL CHECK(used_seconds >= 0)
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS applied_rewards (
                    reward_id TEXT PRIMARY KEY, minutes INTEGER NOT NULL, granted_day TEXT NOT NULL
                )
            """)
            ensure_emergency_schema(connection)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS policy_confirmation (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    confirmed_at REAL NOT NULL,
                    observed_until REAL NOT NULL,
                    clock_rollback INTEGER NOT NULL
                )
            """)
            connection.commit()

    def save_policy(
        self,
        policy: dict,
        *,
        confirmation: PolicyConfirmation | None = None,
        reset_bonus_day: date | None = None,
    ) -> None:
        # Chỉ lưu Policy đã được Agent kiểm tra; không chứa token API.
        payload = json.dumps(policy, ensure_ascii=False, allow_nan=False)
        with closing(sqlite3.connect(self.db_path, timeout=SQLITE_TIMEOUT_SEC)) as connection:
            connection.execute("""
                INSERT INTO policy_state (id, policy_json) VALUES (1, ?)
                ON CONFLICT(id) DO UPDATE SET policy_json = excluded.policy_json
            """, (payload,))
            if confirmation is None:
                connection.execute("DELETE FROM policy_confirmation WHERE id = 1")
            else:
                connection.execute("""
                    INSERT INTO policy_confirmation VALUES (1, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET confirmed_at = excluded.confirmed_at,
                        observed_until = excluded.observed_until, clock_rollback = excluded.clock_rollback
                """, (confirmation.confirmed_at, confirmation.observed_until, confirmation.clock_rollback))
            if reset_bonus_day is not None:
                # FR-01: reset today's daily bonus atomically when today's applicable quota changes.
                connection.execute("""
                    UPDATE emergency_state
                    SET bonus_seconds = 0.0
                    WHERE id = 1 AND bonus_day = ?
                """, (reset_bonus_day.isoformat(),))
            connection.commit()

    def load_policy_confirmation(self) -> PolicyConfirmation | None:
        with closing(sqlite3.connect(self.db_path, timeout=SQLITE_TIMEOUT_SEC)) as connection:
            row = connection.execute("SELECT confirmed_at, observed_until, clock_rollback FROM policy_confirmation WHERE id = 1").fetchone()
        return PolicyExpiry.restore(row[0], row[1], bool(row[2])) if row is not None else None

    def checkpoint_policy_confirmation(self, confirmation: PolicyConfirmation) -> None:
        with closing(sqlite3.connect(self.db_path, timeout=SQLITE_TIMEOUT_SEC)) as connection, connection:
            connection.execute("""
                UPDATE policy_confirmation
                SET observed_until = MAX(observed_until, ?), clock_rollback = MAX(clock_rollback, ?)
                WHERE id = 1 AND confirmed_at = ?
            """, (confirmation.observed_until, confirmation.clock_rollback, confirmation.confirmed_at))

    def load_policy(self) -> dict | None:
        with closing(sqlite3.connect(self.db_path, timeout=SQLITE_TIMEOUT_SEC)) as connection:
            row = connection.execute(
                "SELECT policy_json FROM policy_state WHERE id = 1"
            ).fetchone()
        if row is None:
            return None
        policy = json.loads(row[0])
        if not isinstance(policy, dict):
            raise ValueError("Cached Policy must be an object")
        return policy
    # Ghi ngày và số giây đã dùng xuống db sau mỗi counter cập nhật
    def load_budgets(self, day: date) -> dict[str, float]:
        with closing(sqlite3.connect(self.db_path, timeout=SQLITE_TIMEOUT_SEC)) as db:
            return dict(db.execute("SELECT group_id, used_seconds FROM app_budget_state WHERE quota_day=?",
                                   (day.isoformat(),)))

    def save(self, day: date, used_seconds: float,grace_state: dict[str, float | None] | None = None,
             base_quota_seconds: float | None = None,
             *, budgets: dict[str, float] | None = None, write_events: Callable[[sqlite3.Connection], None] | None = None,
             policy_confirmation: PolicyConfirmation | None = None,
    ) -> None:
        # Nhận dictionary ân hạn; lời gọi cũ chưa truyền thì dùng dữ liệu rỗng.
        grace_data = grace_state or {}

        with closing(sqlite3.connect(self.db_path, timeout=SQLITE_TIMEOUT_SEC)) as connection:
            connection.execute("""
                INSERT INTO counter_state (
                    id, quota_day, used_seconds,
                    grace_deadline_unix, grace_remaining_seconds, base_quota_seconds
                )
                VALUES (1, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    quota_day = excluded.quota_day,
                    used_seconds = CASE WHEN counter_state.quota_day = excluded.quota_day
                        THEN MAX(counter_state.used_seconds, excluded.used_seconds)
                        ELSE excluded.used_seconds END,
                    grace_deadline_unix = excluded.grace_deadline_unix,
                    grace_remaining_seconds = excluded.grace_remaining_seconds,
                    base_quota_seconds = COALESCE(excluded.base_quota_seconds, counter_state.base_quota_seconds)
            """, (
                day.isoformat(), used_seconds,
                grace_data.get("deadline_unix"), grace_data.get("remaining_seconds", 0.0),
                base_quota_seconds,
            ))


            # Counter state and its warning/lock observations commit or roll back together.
            if budgets:
                connection.executemany("""
                    INSERT INTO app_budget_state(group_id, quota_day, used_seconds) VALUES (?, ?, ?)
                    ON CONFLICT(group_id) DO UPDATE SET quota_day=excluded.quota_day,
                        used_seconds=CASE WHEN app_budget_state.quota_day=excluded.quota_day
                        THEN MAX(app_budget_state.used_seconds, excluded.used_seconds)
                        ELSE excluded.used_seconds END
                    WHERE app_budget_state.quota_day <= excluded.quota_day
                """, [(group, day.isoformat(), value) for group, value in budgets.items()])
            if write_events is not None:
                write_events(connection)
            if policy_confirmation is not None:
                connection.execute("""
                    UPDATE policy_confirmation
                    SET observed_until = MAX(observed_until, ?), clock_rollback = MAX(clock_rollback, ?)
                    WHERE id = 1 AND confirmed_at = ?
                """, (policy_confirmation.observed_until, policy_confirmation.clock_rollback,
                      policy_confirmation.confirmed_at))
            # Xác nhận ghi thay đổi xuống database.
            connection.commit()
    #tải dữ liệu vào counter mới
    def load(self) -> tuple[date, float, dict[str, float|None]] | None:
        with closing(sqlite3.connect(self.db_path, timeout=SQLITE_TIMEOUT_SEC)) as connection:
            row = connection.execute("""
                SELECT quota_day, used_seconds, grace_deadline_unix, grace_remaining_seconds
                FROM counter_state
                WHERE id = 1
            """).fetchone()

        # Lần chạy đầu tiên chưa có trạng thái đã lưu.
        if row is None:
            return None

        day_text, used_seconds, grace_deadline, grace_remaining = row
        #GOm 2 giá trị ân hành thành 1 dict
        saved_grace={
            "deadline_unix":(float(grace_deadline) if grace_deadline is not None else None),
            "remaining_seconds":float(grace_remaining)
        }

        # Chuyển dữ liệu lưu trữ về kiểu Counter đang sử dụng.
        return date.fromisoformat(day_text), float(used_seconds), saved_grace

    def load_emergency_state(self, day: date | None = None) -> EmergencyState:
        """Load persisted emergency lock and daily bonus seconds from SQLite."""
        with closing(sqlite3.connect(self.db_path, timeout=SQLITE_TIMEOUT_SEC)) as connection:
            row = connection.execute("""
                SELECT emergency_locked, bonus_day, bonus_seconds, pending_os_lock
                FROM emergency_state
                WHERE id = 1
            """).fetchone()
        if row is None:
            return {
                "emergency_locked": False,
                "bonus_day": None,
                "bonus_seconds": 0.0,
                "pending_os_lock": False,
            }
        locked, bonus_day, bonus_seconds, pending_os_lock = row
        effective_bonus = float(bonus_seconds or 0.0)
        if day is not None and bonus_day != day.isoformat():
            effective_bonus = 0.0
        return {
            "emergency_locked": bool(locked),
            "bonus_day": bonus_day,
            "bonus_seconds": effective_bonus,
            "pending_os_lock": bool(pending_os_lock),
        }

    def clear_pending_os_lock(self) -> None:
        """Mark the external OS lock enforcement as completed."""
        with closing(sqlite3.connect(self.db_path, timeout=SQLITE_TIMEOUT_SEC)) as connection:
            connection.execute("""
                UPDATE emergency_state
                SET pending_os_lock = 0
                WHERE id = 1
            """)
            connection.commit()
