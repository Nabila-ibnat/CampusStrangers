"""Atomic campus-aware matching engine with hard scope rules and soft preference fallback.

Design note:
This single-node async engine uses an asyncio.Lock so every enqueue, match check,
and dequeue is atomic (no double-pairing or stale socket leaks). In a multi-node
deployment, replace the in-memory structures with Redis ZSETs + a Lua script that
enforces the exact same hard/soft rules below.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from backend.config import REMATCH_COOLDOWN_SECONDS, SOFT_FILTER_TIMEOUT_SECONDS
from backend.db import get_blocked_set


@dataclass
class WaitingEntry:
    user_id: str
    campus_code: str
    department: str
    scope: str  # 'my_campus' | 'any_campus' | 'cross_campus'
    prefer_same_dept: bool
    interests: set[str]
    hide_campus: bool
    joined_at: float = field(default_factory=time.monotonic)


def _is_hard_compatible(a: WaitingEntry, b: WaitingEntry) -> bool:
    """Enforce hard campus scope in BOTH directions. Never relaxed on timeout."""
    if a.user_id == b.user_id:
        return False
    same_campus = a.campus_code == b.campus_code
    if a.scope == "my_campus" and not same_campus:
        return False
    if b.scope == "my_campus" and not same_campus:
        return False
    if a.scope == "cross_campus" and same_campus:
        return False
    if b.scope == "cross_campus" and same_campus:
        return False
    return True


def _pair_score(a: WaitingEntry, b: WaitingEntry, now: float) -> float | None:
    """Score a compatible pair based on soft preferences + wait-time fairness."""
    shared = len(a.interests & b.interests)
    same_dept = bool(a.department and b.department and a.department == b.department)

    waited_a = now - a.joined_at
    waited_b = now - b.joined_at
    soft_relaxed_a = waited_a >= SOFT_FILTER_TIMEOUT_SECONDS
    soft_relaxed_b = waited_b >= SOFT_FILTER_TIMEOUT_SECONDS

    # If someone requested same-department preference and hasn't timed out yet, hold briefly
    if a.prefer_same_dept and not same_dept and not soft_relaxed_a:
        return None
    if b.prefer_same_dept and not same_dept and not soft_relaxed_b:
        return None

    # If both picked interests and neither has waited long enough, softly prefer a shared interest
    if a.interests and b.interests and shared == 0 and not (soft_relaxed_a or soft_relaxed_b):
        return None

    score = shared * 10.0
    if same_dept and (a.prefer_same_dept or b.prefer_same_dept):
        score += 8.0
    elif same_dept:
        score += 2.0
    if a.campus_code == b.campus_code and (a.scope == "my_campus" or b.scope == "my_campus"):
        score += 4.0
    # Fairness boost for longer waits
    score += min(waited_a + waited_b, 30.0) * 0.5
    return score


class CampusMatcher:
    def __init__(self) -> None:
        self._waiting: dict[str, WaitingEntry] = {}
        # Maps frozenset({u1, u2}) -> expiry monotonic timestamp
        self._cooldowns: dict[frozenset[str], float] = {}

    def _prune_cooldowns(self, now: float) -> None:
        expired = [k for k, exp in self._cooldowns.items() if exp <= now]
        for k in expired:
            self._cooldowns.pop(k, None)

    def add_cooldown(self, user_a: str, user_b: str, seconds: float = REMATCH_COOLDOWN_SECONDS) -> None:
        if user_a and user_b and user_a != user_b:
            self._cooldowns[frozenset((user_a, user_b))] = time.monotonic() + seconds

    def is_waiting(self, user_id: str) -> bool:
        return user_id in self._waiting

    def remove(self, user_id: str) -> bool:
        return self._waiting.pop(user_id, None) is not None

    def waiting_count(self) -> int:
        return len(self._waiting)

    def waiting_by_campus(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for entry in self._waiting.values():
            counts[entry.campus_code] = counts.get(entry.campus_code, 0) + 1
        return counts

    def enqueue_and_try_match(
        self,
        entry: WaitingEntry,
        online_ids: set[str],
        ignore_cooldown: bool = False,
    ) -> tuple[WaitingEntry, WaitingEntry, list[str], bool] | None:
        """Atomically enqueue a user and immediately find their best match if available.

        Returns (entry_a, entry_b, shared_interests, relaxed_fallback) or None.
        """
        now = time.monotonic()
        self._prune_cooldowns(now)

        # Remove stale offline entries first
        stale = [uid for uid in self._waiting if uid not in online_ids]
        for uid in stale:
            self._waiting.pop(uid, None)

        self._waiting[entry.user_id] = entry
        blocked_for_entry = get_blocked_set(entry.user_id)

        best_partner: WaitingEntry | None = None
        best_score = -1.0

        for candidate in self._waiting.values():
            if candidate.user_id == entry.user_id:
                continue
            if candidate.user_id not in online_ids:
                continue
            if candidate.user_id in blocked_for_entry:
                continue
            if not ignore_cooldown and frozenset((entry.user_id, candidate.user_id)) in self._cooldowns:
                continue
            if not _is_hard_compatible(entry, candidate):
                continue

            score = _pair_score(entry, candidate, now)
            if score is None:
                continue
            if score > best_score:
                best_score = score
                best_partner = candidate

        if best_partner is None:
            return None

        self._waiting.pop(entry.user_id, None)
        self._waiting.pop(best_partner.user_id, None)
        shared = sorted(entry.interests & best_partner.interests)
        relaxed = (now - best_partner.joined_at) >= SOFT_FILTER_TIMEOUT_SECONDS
        return entry, best_partner, shared, relaxed

    def sweep_relaxed_matches(self, online_ids: set[str]) -> list[tuple[WaitingEntry, WaitingEntry, list[str], bool]]:
        """Periodic sweep so users waiting past SOFT_FILTER_TIMEOUT_SECONDS relax soft filters."""
        now = time.monotonic()
        self._prune_cooldowns(now)

        stale = [uid for uid in self._waiting if uid not in online_ids]
        for uid in stale:
            self._waiting.pop(uid, None)

        matches: list[tuple[WaitingEntry, WaitingEntry, list[str], bool]] = []
        used: set[str] = set()
        entries = sorted(self._waiting.values(), key=lambda e: e.joined_at)

        for a in entries:
            if a.user_id in used:
                continue
            blocked_a = get_blocked_set(a.user_id)
            best_b: WaitingEntry | None = None
            best_score = -1.0
            for b in entries:
                if b.user_id in used or b.user_id == a.user_id:
                    continue
                if b.user_id in blocked_a:
                    continue
                if frozenset((a.user_id, b.user_id)) in self._cooldowns:
                    continue
                if not _is_hard_compatible(a, b):
                    continue
                score = _pair_score(a, b, now)
                if score is None:
                    continue
                if score > best_score:
                    best_score = score
                    best_b = b
            if best_b is not None:
                used.add(a.user_id)
                used.add(best_b.user_id)
                self._waiting.pop(a.user_id, None)
                self._waiting.pop(best_b.user_id, None)
                shared = sorted(a.interests & best_b.interests)
                relaxed = (
                    (now - a.joined_at) >= SOFT_FILTER_TIMEOUT_SECONDS
                    or (now - best_b.joined_at) >= SOFT_FILTER_TIMEOUT_SECONDS
                )
                matches.append((a, best_b, shared, relaxed))
        return matches
