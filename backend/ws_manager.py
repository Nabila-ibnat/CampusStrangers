"""WebSocket connection & ephemeral room manager for CampusStrangers."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from fastapi import WebSocket

from backend.config import (
    ALLOWED_REACTIONS,
    CAMPUS_BY_CODE,
    MSG_RATE_LIMIT_PER_5S,
    NEXT_COOLDOWN_SECONDS,
    RECONNECT_GRACE_SECONDS,
    REPORT_SNAPSHOT_LIMIT,
)
from backend.db import add_block, add_friendship, create_report, get_user_by_id
from backend.matcher import CampusMatcher, WaitingEntry
from backend.moderation import filter_message
from backend.security import SlidingWindowRateLimiter


@dataclass
class EphemeralMessage:
    id: str
    sender_id: str
    sender_label: str
    text: str
    ts: float
    reply_to_id: str | None = None
    reply_preview: str | None = None
    reactions: dict[str, str] = field(default_factory=dict)  # user_id -> emoji

    def to_transcript_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "sender_id": self.sender_id,
            "sender_label": self.sender_label,
            "text": self.text,
            "ts": self.ts,
        }


@dataclass
class ChatRoom:
    id: str
    user_a: str
    user_b: str
    campus_a: str
    campus_b: str
    hide_campus_a: bool
    hide_campus_b: bool
    shared_interests: list[str]
    created_at: float = field(default_factory=time.time)
    messages: deque[EphemeralMessage] = field(default_factory=lambda: deque(maxlen=REPORT_SNAPSHOT_LIMIT))
    friend_requests: set[str] = field(default_factory=set)
    friends_accepted: bool = False
    active: bool = True

    def partner_of(self, user_id: str) -> str | None:
        if user_id == self.user_a:
            return self.user_b
        if user_id == self.user_b:
            return self.user_a
        return None

    def public_label_for(self, user_id: str) -> str:
        """Anonymous stranger label—never leaks real name, email, or student ID."""
        if user_id == self.user_a:
            if self.hide_campus_a:
                return "Verified Student"
            c = CAMPUS_BY_CODE.get(self.campus_a)
            return f"Verified · {c['code']}" if c else "Verified Student"
        if self.hide_campus_b:
            return "Verified Student"
        c = CAMPUS_BY_CODE.get(self.campus_b)
        return f"Verified · {c['code']}" if c else "Verified Student"


class RoomManager:
    def __init__(self) -> None:
        self.matcher = CampusMatcher()
        self._lock = asyncio.Lock()
        self._sockets: dict[str, WebSocket] = {}
        self._user_room: dict[str, str] = {}
        self._rooms: dict[str, ChatRoom] = {}
        self._last_next_at: dict[str, float] = {}
        self._disconnect_tasks: dict[str, asyncio.Task[None]] = {}
        self._msg_limiter = SlidingWindowRateLimiter()
        self._sweep_task: asyncio.Task[None] | None = None

    def start_background_tasks(self) -> None:
        if self._sweep_task is None or self._sweep_task.done():
            self._sweep_task = asyncio.create_task(self._match_sweeper())

    async def stop_background_tasks(self) -> None:
        if self._sweep_task and not self._sweep_task.done():
            self._sweep_task.cancel()
            try:
                await self._sweep_task
            except asyncio.CancelledError:
                pass
        for t in list(self._disconnect_tasks.values()):
            t.cancel()
        self._disconnect_tasks.clear()

    async def _match_sweeper(self) -> None:
        """Periodically relax soft preferences for students waiting > 6s."""
        while True:
            await asyncio.sleep(1.5)
            to_notify: list[tuple[ChatRoom, WaitingEntry, WaitingEntry, list[str], bool]] = []
            async with self._lock:
                online_ids = set(self._sockets.keys())
                matches = self.matcher.sweep_relaxed_matches(online_ids)
                for a, b, shared, relaxed in matches:
                    room = self._create_room_locked(a, b, shared)
                    to_notify.append((room, a, b, shared, relaxed))
            for room, a, b, shared, relaxed in to_notify:
                await self._emit_matched(room, a.user_id, b.user_id, shared, relaxed)

    def _create_room_locked(self, a: WaitingEntry, b: WaitingEntry, shared: list[str]) -> ChatRoom:
        room_id = f"rm_{uuid.uuid4().hex[:14]}"
        room = ChatRoom(
            id=room_id,
            user_a=a.user_id,
            user_b=b.user_id,
            campus_a=a.campus_code,
            campus_b=b.campus_code,
            hide_campus_a=a.hide_campus,
            hide_campus_b=b.hide_campus,
            shared_interests=shared,
        )
        self._rooms[room_id] = room
        self._user_room[a.user_id] = room_id
        self._user_room[b.user_id] = room_id
        return room

    async def _send(self, user_id: str, payload: dict[str, Any]) -> bool:
        ws = self._sockets.get(user_id)
        if ws is None:
            return False
        try:
            await ws.send_json(payload)
            return True
        except Exception:
            return False

    async def _emit_matched(
        self,
        room: ChatRoom,
        user_a: str,
        user_b: str,
        shared: list[str],
        relaxed: bool,
    ) -> None:
        same_campus = room.campus_a == room.campus_b
        await asyncio.gather(
            self._send(
                user_a,
                {
                    "event": "matched",
                    "roomId": room.id,
                    "partner": {
                        "badge": room.public_label_for(user_b),
                        "sameCampus": same_campus,
                        "sharedInterests": shared,
                    },
                    "relaxedMatch": relaxed,
                },
            ),
            self._send(
                user_b,
                {
                    "event": "matched",
                    "roomId": room.id,
                    "partner": {
                        "badge": room.public_label_for(user_a),
                        "sameCampus": same_campus,
                        "sharedInterests": shared,
                    },
                    "relaxedMatch": relaxed,
                },
            ),
        )

    def live_stats(self) -> dict[str, Any]:
        return {
            "online_users": len(self._sockets),
            "waiting_users": self.matcher.waiting_count(),
            "active_rooms": len(self._rooms),
            "waiting_by_campus": self.matcher.waiting_by_campus(),
        }

    async def connect(self, user_id: str, ws: WebSocket) -> None:
        await ws.accept()
        old_ws: WebSocket | None = None
        rejoined_room: ChatRoom | None = None

        async with self._lock:
            # Cancel any pending disconnect grace timer if user reconnected quickly
            pending = self._disconnect_tasks.pop(user_id, None)
            if pending and not pending.done():
                pending.cancel()

            old_ws = self._sockets.get(user_id)
            self._sockets[user_id] = ws

            room_id = self._user_room.get(user_id)
            if room_id and room_id in self._rooms:
                rejoined_room = self._rooms[room_id]

        if old_ws and old_ws is not ws:
            try:
                await old_ws.close(code=4000, reason="Opened in another tab")
            except Exception:
                pass

        stats = self.live_stats()
        await self._send(user_id, {"event": "connected", "online": stats["online_users"]})

        if rejoined_room and rejoined_room.active:
            partner_id = rejoined_room.partner_of(user_id)
            if partner_id:
                await self._send(partner_id, {"event": "partner_reconnected"})

    async def disconnect(self, user_id: str, ws: WebSocket) -> None:
        async with self._lock:
            # Only act if this socket is still the active one for user_id
            if self._sockets.get(user_id) is not ws:
                return
            self._sockets.pop(user_id, None)
            self.matcher.remove(user_id)
            room_id = self._user_room.get(user_id)
            if not room_id or room_id not in self._rooms:
                return

            # Grace timer so brief mobile drops don't kill the conversation
            partner_id = self._rooms[room_id].partner_of(user_id)
            task = asyncio.create_task(self._graceful_disconnect_cleanup(user_id, room_id))
            self._disconnect_tasks[user_id] = task

        if partner_id:
            await self._send(partner_id, {"event": "partner_reconnecting", "graceSeconds": int(RECONNECT_GRACE_SECONDS)})

    async def _graceful_disconnect_cleanup(self, user_id: str, room_id: str) -> None:
        try:
            await asyncio.sleep(RECONNECT_GRACE_SECONDS)
        except asyncio.CancelledError:
            return

        partner_id: str | None = None
        async with self._lock:
            self._disconnect_tasks.pop(user_id, None)
            if user_id in self._sockets:
                return
            current_room_id = self._user_room.get(user_id)
            if current_room_id != room_id:
                return
            partner_id = self._destroy_room_locked(room_id, add_cooldown=False)

        if partner_id:
            await self._send(
                partner_id,
                {"event": "partner_left", "reason": "disconnect", "message": "Stranger disconnected. Chat cleared from server."},
            )

    def _destroy_room_locked(self, room_id: str, add_cooldown: bool = True) -> str | None:
        room = self._rooms.pop(room_id, None)
        if not room:
            return None
        room.active = False
        room.messages.clear()
        self._user_room.pop(room.user_a, None)
        self._user_room.pop(room.user_b, None)
        if add_cooldown:
            self.matcher.add_cooldown(room.user_a, room.user_b)
        return room.user_b

    async def _leave_current_room(self, user_id: str, reason: str, add_cooldown: bool = True) -> str | None:
        partner_id: str | None = None
        async with self._lock:
            room_id = self._user_room.get(user_id)
            if room_id:
                room = self._rooms.get(room_id)
                if room:
                    partner_id = room.partner_of(user_id)
                    room.active = False
                    room.messages.clear()
                    self._rooms.pop(room_id, None)
                    self._user_room.pop(room.user_a, None)
                    self._user_room.pop(room.user_b, None)
                    if add_cooldown:
                        self.matcher.add_cooldown(room.user_a, room.user_b)
                else:
                    self._user_room.pop(user_id, None)
        if partner_id:
            msg_map = {
                "next": "Stranger skipped to another chat.",
                "left": "Stranger left the chat.",
                "reported": "Chat ended by stranger.",
                "blocked": "Stranger ended the chat.",
            }
            await self._send(
                partner_id,
                {
                    "event": "partner_left",
                    "reason": reason,
                    "message": msg_map.get(reason, "Stranger left the chat."),
                },
            )
        return partner_id

    async def handle_event(self, user: dict[str, Any], payload: dict[str, Any]) -> None:
        action = str(payload.get("action", "")).strip().lower()
        user_id = user["id"]

        if action == "ping":
            await self._send(user_id, {"event": "pong", "online": len(self._sockets)})
            return

        if action == "join":
            await self._handle_join(user, payload.get("preferences") or {})
            return

        if action == "cancel_search":
            async with self._lock:
                self.matcher.remove(user_id)
            await self._send(user_id, {"event": "search_cancelled"})
            return

        if action == "next":
            now = time.monotonic()
            last = self._last_next_at.get(user_id, 0.0)
            if now - last < NEXT_COOLDOWN_SECONDS:
                await self._send(
                    user_id,
                    {"event": "error", "message": "Please wait a moment before skipping again."},
                )
                return
            self._last_next_at[user_id] = now
            await self._leave_current_room(user_id, reason="next", add_cooldown=True)
            await self._handle_join(user, payload.get("preferences") or {})
            return

        if action == "leave":
            async with self._lock:
                self.matcher.remove(user_id)
            await self._leave_current_room(user_id, reason="left", add_cooldown=True)
            await self._send(user_id, {"event": "left_room"})
            return

        if action == "message":
            await self._handle_message(user, payload)
            return

        if action == "typing":
            is_typing = bool(payload.get("isTyping"))
            async with self._lock:
                room_id = self._user_room.get(user_id)
                room = self._rooms.get(room_id) if room_id else None
                partner_id = room.partner_of(user_id) if room else None
            if partner_id:
                await self._send(partner_id, {"event": "typing", "isTyping": is_typing})
            return

        if action == "reaction":
            await self._handle_reaction(user_id, payload)
            return

        if action == "friend_request":
            await self._handle_friend_request(user_id)
            return

        if action == "block":
            partner_id: str | None = None
            async with self._lock:
                room_id = self._user_room.get(user_id)
                room = self._rooms.get(room_id) if room_id else None
                if room:
                    partner_id = room.partner_of(user_id)
            if partner_id:
                add_block(user_id, partner_id)
                await self._leave_current_room(user_id, reason="blocked", add_cooldown=True)
                await self._send(user_id, {"event": "blocked_ok", "message": "Stranger blocked. You won't be matched with them again."})
            return

        if action == "report":
            await self._handle_report(user, payload)
            return

    async def _handle_join(self, user: dict[str, Any], prefs: dict[str, Any]) -> None:
        user_id = user["id"]
        campus_code = user.get("campus_code") or "OTHER"
        department = user.get("department") or ""
        scope = prefs.get("scope", "any_campus")
        if scope not in ("my_campus", "any_campus", "cross_campus"):
            scope = "any_campus"
        prefer_same_dept = bool(prefs.get("preferSameDept", False))
        hide_campus = bool(prefs.get("hideCampus", False))
        raw_interests = prefs.get("interests") or []
        interests = {str(x).strip()[:32] for x in raw_interests if str(x).strip()}

        # Ensure not already inside a room
        await self._leave_current_room(user_id, reason="left", add_cooldown=True)

        entry = WaitingEntry(
            user_id=user_id,
            campus_code=campus_code,
            department=department,
            scope=scope,
            prefer_same_dept=prefer_same_dept,
            interests=interests,
            hide_campus=hide_campus,
        )

        match_result = None
        room: ChatRoom | None = None
        async with self._lock:
            online_ids = set(self._sockets.keys())
            match_result = self.matcher.enqueue_and_try_match(entry, online_ids)
            if match_result:
                a, b, shared, relaxed = match_result
                room = self._create_room_locked(a, b, shared)

        if match_result and room:
            a, b, shared, relaxed = match_result
            await self._emit_matched(room, a.user_id, b.user_id, shared, relaxed)
        else:
            await self._send(
                user_id,
                {
                    "event": "searching",
                    "scope": scope,
                    "waiting": self.matcher.waiting_count(),
                    "online": len(self._sockets),
                },
            )

    async def _handle_message(self, user: dict[str, Any], payload: dict[str, Any]) -> None:
        user_id = user["id"]
        if not self._msg_limiter.allow(f"msg:{user_id}", MSG_RATE_LIMIT_PER_5S, 5.0):
            await self._send(user_id, {"event": "error", "message": "You're sending messages too fast. Slow down a bit."})
            return

        raw_text = str(payload.get("text", ""))
        result = filter_message(raw_text, mask_contact_info=True)
        if not result.allowed:
            await self._send(
                user_id,
                {"event": "message_blocked", "message": result.block_reason or "Message blocked by safety filter."},
            )
            return

        reply_to_id = payload.get("replyToId")
        client_msg_id = str(payload.get("clientId") or "")

        async with self._lock:
            room_id = self._user_room.get(user_id)
            room = self._rooms.get(room_id) if room_id else None
            if not room or not room.active:
                await self._send(user_id, {"event": "error", "message": "Not currently in a chat room."})
                return
            partner_id = room.partner_of(user_id)
            if not partner_id:
                return

            reply_preview = None
            if reply_to_id:
                for m in reversed(room.messages):
                    if m.id == reply_to_id:
                        reply_preview = m.text[:80]
                        break

            msg = EphemeralMessage(
                id=f"m_{uuid.uuid4().hex[:10]}",
                sender_id=user_id,
                sender_label=room.public_label_for(user_id),
                text=result.text,
                ts=time.time(),
                reply_to_id=str(reply_to_id) if reply_preview else None,
                reply_preview=reply_preview,
            )
            room.messages.append(msg)

        await asyncio.gather(
            self._send(
                user_id,
                {
                    "event": "message_ack",
                    "clientId": client_msg_id,
                    "id": msg.id,
                    "text": msg.text,
                    "ts": msg.ts,
                    "masked": result.masked,
                    "warnings": result.warnings or [],
                    "replyToId": msg.reply_to_id,
                    "replyPreview": msg.reply_preview,
                },
            ),
            self._send(
                partner_id,
                {
                    "event": "message",
                    "id": msg.id,
                    "text": msg.text,
                    "ts": msg.ts,
                    "replyToId": msg.reply_to_id,
                    "replyPreview": msg.reply_preview,
                },
            ),
        )

    async def _handle_reaction(self, user_id: str, payload: dict[str, Any]) -> None:
        msg_id = str(payload.get("messageId") or "")
        emoji = str(payload.get("emoji") or "")
        if emoji not in ALLOWED_REACTIONS or not msg_id:
            return

        async with self._lock:
            room_id = self._user_room.get(user_id)
            room = self._rooms.get(room_id) if room_id else None
            if not room or not room.active:
                return
            target = next((m for m in room.messages if m.id == msg_id), None)
            if not target:
                return
            if target.reactions.get(user_id) == emoji:
                target.reactions.pop(user_id, None)
                active_emoji = ""
            else:
                target.reactions[user_id] = emoji
                active_emoji = emoji
            partner_id = room.partner_of(user_id)
            all_reactions = list(target.reactions.values())

        ev = {"event": "reaction", "messageId": msg_id, "emoji": active_emoji, "reactions": all_reactions}
        if partner_id:
            await asyncio.gather(self._send(user_id, ev), self._send(partner_id, ev))

    async def _handle_friend_request(self, user_id: str) -> None:
        both_accepted = False
        partner_id: str | None = None
        async with self._lock:
            room_id = self._user_room.get(user_id)
            room = self._rooms.get(room_id) if room_id else None
            if not room or not room.active or room.friends_accepted:
                return
            partner_id = room.partner_of(user_id)
            if not partner_id:
                return
            room.friend_requests.add(user_id)
            if partner_id in room.friend_requests:
                room.friends_accepted = True
                both_accepted = True

        if both_accepted and partner_id:
            add_friendship(user_id, partner_id)
            u1 = get_user_by_id(user_id) or {}
            u2 = get_user_by_id(partner_id) or {}
            await asyncio.gather(
                self._send(
                    user_id,
                    {
                        "event": "friend_accepted",
                        "friend": {
                            "id": u2.get("id"),
                            "display_alias": u2.get("display_alias", "Verified Student"),
                            "campus_code": u2.get("campus_code"),
                            "department": u2.get("department"),
                        },
                    },
                ),
                self._send(
                    partner_id,
                    {
                        "event": "friend_accepted",
                        "friend": {
                            "id": u1.get("id"),
                            "display_alias": u1.get("display_alias", "Verified Student"),
                            "campus_code": u1.get("campus_code"),
                            "department": u1.get("department"),
                        },
                    },
                ),
            )
        elif partner_id:
            await asyncio.gather(
                self._send(user_id, {"event": "friend_request_sent"}),
                self._send(partner_id, {"event": "friend_request_received"}),
            )

    async def _handle_report(self, user: dict[str, Any], payload: dict[str, Any]) -> None:
        user_id = user["id"]
        reason = str(payload.get("reason") or "Harassment / inappropriate behavior").strip()[:120]
        details = str(payload.get("details") or "").strip()[:500]

        snapshot: list[dict[str, Any]] = []
        room_id = ""
        partner_id = ""
        reported_campus = None
        async with self._lock:
            rid = self._user_room.get(user_id)
            room = self._rooms.get(rid) if rid else None
            if not room:
                await self._send(user_id, {"event": "error", "message": "No active chat to report."})
                return
            room_id = room.id
            partner_id = room.partner_of(user_id) or ""
            reported_campus = room.campus_b if user_id == room.user_a else room.campus_a
            snapshot = [m.to_transcript_dict() for m in room.messages]

        if partner_id:
            report_id = create_report(
                room_id=room_id,
                reporter_id=user_id,
                reported_id=partner_id,
                reporter_campus=user.get("campus_code"),
                reported_campus=reported_campus,
                reason=reason,
                details=details,
                transcript=snapshot,
            )
            add_block(user_id, partner_id)
            await self._leave_current_room(user_id, reason="reported", add_cooldown=True)
            await self._send(
                user_id,
                {
                    "event": "report_submitted",
                    "reportId": report_id,
                    "message": "Report submitted with the last messages for moderator review. Chat ended and user blocked.",
                },
            )

    async def force_disconnect_banned(self, user_id: str, reason: str) -> None:
        async with self._lock:
            self.matcher.remove(user_id)
            ws = self._sockets.get(user_id)
        await self._leave_current_room(user_id, reason="left", add_cooldown=True)
        if ws:
            try:
                await ws.send_json({"event": "banned", "message": reason})
                await ws.close(code=4003, reason="Banned")
            except Exception:
                pass
