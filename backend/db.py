"""SQLite persistence layer for users, OTPs, ID verifications, reports, bans, blocks, and friends."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from typing import Any, Iterator

from backend.config import DB_PATH

_local_lock = threading.Lock()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


@contextmanager
def get_db() -> Iterator[sqlite3.Connection]:
    with _local_lock:
        conn = _connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def init_db() -> None:
    with get_db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                session_token_hash TEXT UNIQUE NOT NULL,
                display_alias TEXT NOT NULL,
                campus_code TEXT,
                department TEXT,
                verified INTEGER NOT NULL DEFAULT 0,
                verification_method TEXT,         -- 'email_otp' | 'id_card' | NULL
                verification_status TEXT NOT NULL DEFAULT 'unverified', -- 'unverified'|'pending'|'verified'|'rejected'
                rejection_reason TEXT,
                email_hash TEXT,
                email_masked TEXT,
                student_id_hash TEXT,
                student_id_masked TEXT,
                rules_accepted_at REAL,
                is_banned INTEGER NOT NULL DEFAULT 0,
                ban_reason TEXT,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS email_otps (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                campus_code TEXT NOT NULL,
                email_hash TEXT NOT NULL,
                email_masked TEXT NOT NULL,
                otp_hash TEXT NOT NULL,
                salt TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                expires_at REAL NOT NULL,
                consumed INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS id_verifications (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                campus_code TEXT NOT NULL,
                department TEXT NOT NULL,
                student_id_hash TEXT NOT NULL,
                student_id_masked TEXT NOT NULL,
                full_name_hint TEXT,
                image_filename TEXT,
                image_sha256 TEXT,
                status TEXT NOT NULL DEFAULT 'pending', -- 'pending' | 'approved' | 'rejected'
                admin_note TEXT,
                image_purged_at REAL,
                created_at REAL NOT NULL,
                reviewed_at REAL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS reports (
                id TEXT PRIMARY KEY,
                room_id TEXT NOT NULL,
                reporter_id TEXT NOT NULL,
                reported_id TEXT NOT NULL,
                reporter_campus TEXT,
                reported_campus TEXT,
                reason TEXT NOT NULL,
                details TEXT,
                transcript_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open', -- 'open' | 'dismissed' | 'actioned'
                admin_note TEXT,
                created_at REAL NOT NULL,
                reviewed_at REAL
            );

            CREATE TABLE IF NOT EXISTS bans (
                id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,        -- 'email_hash' | 'student_id_hash' | 'user_id'
                value_hash TEXT NOT NULL,
                reason TEXT NOT NULL,
                created_at REAL NOT NULL,
                UNIQUE(kind, value_hash)
            );

            CREATE TABLE IF NOT EXISTS blocks (
                blocker_id TEXT NOT NULL,
                blocked_id TEXT NOT NULL,
                created_at REAL NOT NULL,
                PRIMARY KEY (blocker_id, blocked_id)
            );

            CREATE TABLE IF NOT EXISTS friends (
                user_a TEXT NOT NULL,
                user_b TEXT NOT NULL,
                created_at REAL NOT NULL,
                PRIMARY KEY (user_a, user_b)
            );
            """
        )


def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def is_value_banned(kind: str, value_hash: str) -> str | None:
    if not value_hash:
        return None
    with get_db() as conn:
        row = conn.execute(
            "SELECT reason FROM bans WHERE kind = ? AND value_hash = ?",
            (kind, value_hash),
        ).fetchone()
        return row["reason"] if row else None


def create_user(token_hash: str, display_alias: str) -> dict[str, Any]:
    now = time.time()
    user_id = f"u_{uuid.uuid4().hex[:16]}"
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO users (id, session_token_hash, display_alias, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (user_id, token_hash, display_alias, now, now),
        )
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return dict(row)


def get_user_by_token_hash(token_hash: str) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE session_token_hash = ?",
            (token_hash,),
        ).fetchone()
        return _row_to_dict(row)


def get_user_by_id(user_id: str) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return _row_to_dict(row)


def accept_rules(user_id: str) -> dict[str, Any]:
    now = time.time()
    with get_db() as conn:
        conn.execute(
            "UPDATE users SET rules_accepted_at = ?, updated_at = ? WHERE id = ?",
            (now, now, user_id),
        )
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return dict(row)


def update_user_profile(user_id: str, display_alias: str, department: str | None = None) -> dict[str, Any]:
    now = time.time()
    with get_db() as conn:
        if department is not None:
            conn.execute(
                "UPDATE users SET display_alias = ?, department = ?, updated_at = ? WHERE id = ?",
                (display_alias, department, now, user_id),
            )
        else:
            conn.execute(
                "UPDATE users SET display_alias = ?, updated_at = ? WHERE id = ?",
                (display_alias, now, user_id),
            )
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return dict(row)


def create_email_otp(
    user_id: str,
    campus_code: str,
    email_hash: str,
    email_masked: str,
    otp_hash: str,
    salt: str,
    expires_at: float,
) -> str:
    otp_id = f"otp_{uuid.uuid4().hex[:12]}"
    now = time.time()
    with get_db() as conn:
        # Invalidate previous active OTPs for this user
        conn.execute("UPDATE email_otps SET consumed = 1 WHERE user_id = ? AND consumed = 0", (user_id,))
        conn.execute(
            """
            INSERT INTO email_otps
            (id, user_id, campus_code, email_hash, email_masked, otp_hash, salt, expires_at, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (otp_id, user_id, campus_code, email_hash, email_masked, otp_hash, salt, expires_at, now),
        )
    return otp_id


def get_latest_active_otp(user_id: str) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT * FROM email_otps
            WHERE user_id = ? AND consumed = 0
            ORDER BY created_at DESC LIMIT 1
            """,
            (user_id,),
        ).fetchone()
        return _row_to_dict(row)


def increment_otp_attempt(otp_id: str) -> int:
    with get_db() as conn:
        conn.execute("UPDATE email_otps SET attempts = attempts + 1 WHERE id = ?", (otp_id,))
        row = conn.execute("SELECT attempts FROM email_otps WHERE id = ?", (otp_id,)).fetchone()
        return int(row["attempts"]) if row else 0


def consume_otp_and_verify_user(
    otp_id: str,
    user_id: str,
    campus_code: str,
    email_hash: str,
    email_masked: str,
    department: str | None = None,
) -> dict[str, Any]:
    now = time.time()
    with get_db() as conn:
        conn.execute("UPDATE email_otps SET consumed = 1 WHERE id = ?", (otp_id,))
        conn.execute(
            """
            UPDATE users
            SET verified = 1,
                verification_method = 'email_otp',
                verification_status = 'verified',
                rejection_reason = NULL,
                campus_code = ?,
                department = COALESCE(?, department),
                email_hash = ?,
                email_masked = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (campus_code, department, email_hash, email_masked, now, user_id),
        )
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return dict(row)


def create_id_verification(
    user_id: str,
    campus_code: str,
    department: str,
    student_id_hash: str,
    student_id_masked: str,
    full_name_hint: str,
    image_filename: str,
    image_sha256: str,
) -> dict[str, Any]:
    vid = f"idv_{uuid.uuid4().hex[:12]}"
    now = time.time()
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO id_verifications
            (id, user_id, campus_code, department, student_id_hash, student_id_masked,
             full_name_hint, image_filename, image_sha256, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
            """,
            (vid, user_id, campus_code, department, student_id_hash, student_id_masked,
             full_name_hint, image_filename, image_sha256, now),
        )
        conn.execute(
            """
            UPDATE users
            SET verification_status = 'pending',
                verification_method = 'id_card',
                campus_code = ?,
                department = ?,
                student_id_hash = ?,
                student_id_masked = ?,
                rejection_reason = NULL,
                updated_at = ?
            WHERE id = ?
            """,
            (campus_code, department, student_id_hash, student_id_masked, now, user_id),
        )
        row = conn.execute("SELECT * FROM id_verifications WHERE id = ?", (vid,)).fetchone()
        return dict(row)


def get_pending_verifications() -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT v.*,
                   (SELECT COUNT(*) FROM id_verifications v2
                    WHERE v2.student_id_hash = v.student_id_hash AND v2.id != v.id) AS duplicate_id_count,
                   (SELECT COUNT(*) FROM id_verifications v3
                    WHERE v3.image_sha256 = v.image_sha256 AND v3.id != v.id) AS duplicate_image_count
            FROM id_verifications v
            WHERE v.status = 'pending'
            ORDER BY v.created_at ASC
            """
        ).fetchall()
        return [dict(r) for r in rows]


def get_verification_by_id(vid: str) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM id_verifications WHERE id = ?", (vid,)).fetchone()
        return _row_to_dict(row)


def get_user_latest_verification(user_id: str) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT id, campus_code, department, student_id_masked, status, admin_note,
                   image_purged_at, created_at, reviewed_at
            FROM id_verifications
            WHERE user_id = ?
            ORDER BY created_at DESC LIMIT 1
            """,
            (user_id,),
        ).fetchone()
        return _row_to_dict(row)


def review_id_verification(
    vid: str,
    decision: str,  # 'approved' | 'rejected'
    admin_note: str,
    image_purged: bool,
) -> dict[str, Any] | None:
    now = time.time()
    purged_at = now if image_purged else None
    with get_db() as conn:
        row = conn.execute("SELECT * FROM id_verifications WHERE id = ?", (vid,)).fetchone()
        if not row:
            return None
        user_id = row["user_id"]
        conn.execute(
            """
            UPDATE id_verifications
            SET status = ?, admin_note = ?, image_filename = NULL,
                image_purged_at = COALESCE(?, image_purged_at), reviewed_at = ?
            WHERE id = ?
            """,
            (decision, admin_note, purged_at, now, vid),
        )
        if decision == "approved":
            conn.execute(
                """
                UPDATE users
                SET verified = 1,
                    verification_status = 'verified',
                    verification_method = 'id_card',
                    campus_code = ?,
                    department = ?,
                    student_id_hash = ?,
                    student_id_masked = ?,
                    rejection_reason = NULL,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    row["campus_code"],
                    row["department"],
                    row["student_id_hash"],
                    row["student_id_masked"],
                    now,
                    user_id,
                ),
            )
        else:
            conn.execute(
                """
                UPDATE users
                SET verified = 0,
                    verification_status = 'rejected',
                    rejection_reason = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (admin_note or "ID card could not be verified. Please upload a clearer photo.", now, user_id),
            )
        updated = conn.execute("SELECT * FROM id_verifications WHERE id = ?", (vid,)).fetchone()
        return _row_to_dict(updated)


def create_report(
    room_id: str,
    reporter_id: str,
    reported_id: str,
    reporter_campus: str | None,
    reported_campus: str | None,
    reason: str,
    details: str,
    transcript: list[dict[str, Any]],
) -> str:
    rid = f"rpt_{uuid.uuid4().hex[:12]}"
    now = time.time()
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO reports
            (id, room_id, reporter_id, reported_id, reporter_campus, reported_campus,
             reason, details, transcript_json, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?)
            """,
            (
                rid,
                room_id,
                reporter_id,
                reported_id,
                reporter_campus,
                reported_campus,
                reason,
                details[:500],
                json.dumps(transcript, ensure_ascii=False),
                now,
            ),
        )
    return rid


def get_reports(status: str = "open") -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM reports WHERE status = ? ORDER BY created_at DESC LIMIT 100",
            (status,),
        ).fetchall()
        results = []
        for r in rows:
            item = dict(r)
            item["transcript"] = json.loads(item.pop("transcript_json") or "[]")
            results.append(item)
        return results


def resolve_report(rid: str, status: str, admin_note: str, ban_reported: bool = False) -> dict[str, Any] | None:
    now = time.time()
    with get_db() as conn:
        row = conn.execute("SELECT * FROM reports WHERE id = ?", (rid,)).fetchone()
        if not row:
            return None
        conn.execute(
            "UPDATE reports SET status = ?, admin_note = ?, reviewed_at = ? WHERE id = ?",
            (status, admin_note, now, rid),
        )
        if ban_reported:
            reported_user = conn.execute(
                "SELECT * FROM users WHERE id = ?",
                (row["reported_id"],),
            ).fetchone()
            ban_reason = admin_note or f"Banned following report ({row['reason']})."
            if reported_user:
                conn.execute(
                    "UPDATE users SET is_banned = 1, ban_reason = ?, updated_at = ? WHERE id = ?",
                    (ban_reason, now, reported_user["id"]),
                )
                for kind, val in (
                    ("user_id", reported_user["id"]),
                    ("email_hash", reported_user["email_hash"]),
                    ("student_id_hash", reported_user["student_id_hash"]),
                ):
                    if val:
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO bans (id, kind, value_hash, reason, created_at)
                            VALUES (?, ?, ?, ?, ?)
                            """,
                            (f"ban_{uuid.uuid4().hex[:10]}", kind, val, ban_reason, now),
                        )
        updated = conn.execute("SELECT * FROM reports WHERE id = ?", (rid,)).fetchone()
        return _row_to_dict(updated)


def add_block(blocker_id: str, blocked_id: str) -> None:
    with get_db() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO blocks (blocker_id, blocked_id, created_at) VALUES (?, ?, ?)",
            (blocker_id, blocked_id, time.time()),
        )


def get_blocked_set(user_id: str) -> set[str]:
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT blocked_id AS other FROM blocks WHERE blocker_id = ?
            UNION
            SELECT blocker_id AS other FROM blocks WHERE blocked_id = ?
            """,
            (user_id, user_id),
        ).fetchall()
        return {r["other"] for r in rows}


def add_friendship(user_id_1: str, user_id_2: str) -> None:
    a, b = sorted([user_id_1, user_id_2])
    with get_db() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO friends (user_a, user_b, created_at) VALUES (?, ?, ?)",
            (a, b, time.time()),
        )


def get_friends(user_id: str) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT u.id, u.display_alias, u.campus_code, u.department, f.created_at
            FROM friends f
            JOIN users u ON u.id = CASE WHEN f.user_a = ? THEN f.user_b ELSE f.user_a END
            WHERE f.user_a = ? OR f.user_b = ?
            ORDER BY f.created_at DESC
            """,
            (user_id, user_id, user_id),
        ).fetchall()
        return [dict(r) for r in rows]


def get_admin_stats() -> dict[str, Any]:
    with get_db() as conn:
        total_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        verified_users = conn.execute("SELECT COUNT(*) FROM users WHERE verified = 1").fetchone()[0]
        pending_ids = conn.execute("SELECT COUNT(*) FROM id_verifications WHERE status = 'pending'").fetchone()[0]
        open_reports = conn.execute("SELECT COUNT(*) FROM reports WHERE status = 'open'").fetchone()[0]
        banned_users = conn.execute("SELECT COUNT(*) FROM users WHERE is_banned = 1").fetchone()[0]
        campuses = conn.execute(
            """
            SELECT campus_code, COUNT(*) AS count
            FROM users WHERE verified = 1 AND campus_code IS NOT NULL
            GROUP BY campus_code ORDER BY count DESC
            """
        ).fetchall()
        return {
            "total_users": total_users,
            "verified_users": verified_users,
            "pending_ids": pending_ids,
            "open_reports": open_reports,
            "banned_users": banned_users,
            "by_campus": [dict(r) for r in campuses],
        }
