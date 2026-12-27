"""FastAPI entrypoint for CampusStrangers."""

from __future__ import annotations

import smtplib
import time
from contextlib import asynccontextmanager
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend.config import (
    ADMIN_PASSPHRASE,
    CAMPUSES,
    CAMPUS_BY_CODE,
    DEPARTMENTS,
    DEV_MODE,
    FRONTEND_DIR,
    INTEREST_OPTIONS,
    OTP_MAX_ATTEMPTS,
    OTP_RESEND_COOLDOWN_SECONDS,
    OTP_TTL_SECONDS,
    SMTP_FROM,
    SMTP_HOST,
    SMTP_PASS,
    SMTP_PORT,
    SMTP_USER,
    UPLOAD_DIR,
)
from backend.db import (
    accept_rules,
    consume_otp_and_verify_user,
    create_email_otp,
    create_id_verification,
    create_user,
    get_admin_stats,
    get_friends,
    get_latest_active_otp,
    get_pending_verifications,
    get_reports,
    get_user_by_id,
    get_user_by_token_hash,
    get_user_latest_verification,
    get_verification_by_id,
    increment_otp_attempt,
    init_db,
    is_value_banned,
    resolve_report,
    review_id_verification,
    update_user_profile,
)
from backend.security import (
    STUDENT_ID_RE,
    SlidingWindowRateLimiter,
    delete_id_image,
    generate_otp,
    generate_token,
    hash_otp,
    hash_value,
    mask_email,
    mask_student_id,
    validate_and_save_id_image,
    validate_campus_email,
    verify_admin_passphrase,
)
from backend.ws_manager import RoomManager

room_manager = RoomManager()
api_limiter = SlidingWindowRateLimiter()


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    room_manager.start_background_tasks()
    try:
        yield
    finally:
        await room_manager.stop_background_tasks()


app = FastAPI(title="CampusStrangers", version="1.0.0", lifespan=lifespan)

# Mount frontend static assets
app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


def _public_user(user: dict[str, Any]) -> dict[str, Any]:
    latest_idv = get_user_latest_verification(user["id"]) if user.get("verification_method") == "id_card" else None
    campus = CAMPUS_BY_CODE.get(user.get("campus_code") or "")
    return {
        "id": user["id"],
        "displayAlias": user["display_alias"],
        "campusCode": user.get("campus_code"),
        "campusName": campus["name"] if campus else None,
        "department": user.get("department"),
        "verified": bool(user.get("verified")),
        "verificationMethod": user.get("verification_method"),
        "verificationStatus": user.get("verification_status"),
        "rejectionReason": user.get("rejection_reason"),
        "emailMasked": user.get("email_masked"),
        "studentIdMasked": user.get("student_id_masked"),
        "rulesAccepted": bool(user.get("rules_accepted_at")),
        "isBanned": bool(user.get("is_banned")),
        "banReason": user.get("ban_reason"),
        "latestIdVerification": latest_idv,
    }


def _send_otp_email(to_email: str, code: str, campus_name: str) -> bool:
    """Send OTP over SMTP if configured; returns True if actually emailed."""
    if not SMTP_HOST:
        return False
    msg = EmailMessage()
    msg["Subject"] = f"CampusStrangers verification code: {code}"
    msg["From"] = SMTP_FROM
    msg["To"] = to_email
    msg.set_content(
        f"Your CampusStrangers verification code for {campus_name} is: {code}\n\n"
        f"This code expires in {OTP_TTL_SECONDS // 60} minutes.\n"
        "If you did not request this code, ignore this email."
    )
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=10) as server:
        server.starttls()
        if SMTP_USER:
            server.login(SMTP_USER, SMTP_PASS)
        server.send_message(msg)
    return True


def require_user(x_session_token: str | None = Header(default=None, alias="X-Session-Token")) -> dict[str, Any]:
    if not x_session_token:
        raise HTTPException(status_code=401, detail="Missing session token.")
    user = get_user_by_token_hash(hash_value(x_session_token, "session"))
    if not user:
        raise HTTPException(status_code=401, detail="Invalid session token.")
    return user


def require_admin(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> None:
    if not verify_admin_passphrase(x_admin_token, ADMIN_PASSPHRASE):
        raise HTTPException(status_code=403, detail="Invalid admin passphrase.")


class ProfileUpdate(BaseModel):
    displayAlias: str = Field(min_length=2, max_length=28)
    department: str | None = Field(default=None, max_length=60)


class OtpRequestPayload(BaseModel):
    email: str = Field(min_length=5, max_length=120)
    campusCode: str = Field(default="", max_length=20)
    department: str = Field(default="Other", max_length=60)


class OtpVerifyPayload(BaseModel):
    code: str = Field(min_length=6, max_length=6)
    department: str | None = Field(default=None, max_length=60)


class AdminReviewPayload(BaseModel):
    decision: str = Field(pattern="^(approved|rejected)$")
    adminNote: str = Field(default="", max_length=300)


class AdminReportResolvePayload(BaseModel):
    status: str = Field(pattern="^(dismissed|actioned)$")
    adminNote: str = Field(default="", max_length=300)
    banReported: bool = False


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(str(FRONTEND_DIR / "index.html"))


@app.get("/api/meta")
async def get_meta() -> dict[str, Any]:
    return {
        "campuses": CAMPUSES,
        "departments": DEPARTMENTS,
        "interests": INTEREST_OPTIONS,
        "live": room_manager.live_stats(),
        "devMode": DEV_MODE and not bool(SMTP_HOST),
    }


@app.post("/api/session")
async def create_session() -> dict[str, Any]:
    raw_token = generate_token(32)
    token_hash = hash_value(raw_token, "session")
    alias = f"Student#{generate_otp()[:4]}"
    user = create_user(token_hash=token_hash, display_alias=alias)
    return {"token": raw_token, "user": _public_user(user)}


@app.get("/api/me")
async def get_me(user: dict[str, Any] = Depends(require_user)) -> dict[str, Any]:
    return {"user": _public_user(user), "live": room_manager.live_stats()}


@app.post("/api/me/accept-rules")
async def post_accept_rules(user: dict[str, Any] = Depends(require_user)) -> dict[str, Any]:
    updated = accept_rules(user["id"])
    return {"user": _public_user(updated)}


@app.post("/api/me/profile")
async def post_profile(payload: ProfileUpdate, user: dict[str, Any] = Depends(require_user)) -> dict[str, Any]:
    alias = payload.displayAlias.strip()
    if len(alias) < 2:
        raise HTTPException(status_code=400, detail="Display alias must be at least 2 characters.")
    updated = update_user_profile(user["id"], display_alias=alias, department=payload.department)
    return {"user": _public_user(updated)}


@app.get("/api/friends")
async def list_friends(user: dict[str, Any] = Depends(require_user)) -> dict[str, Any]:
    if not user.get("verified"):
        return {"friends": []}
    return {"friends": get_friends(user["id"])}


@app.post("/api/verify/email/request")
async def request_email_otp(payload: OtpRequestPayload, user: dict[str, Any] = Depends(require_user)) -> dict[str, Any]:
    if user.get("is_banned"):
        raise HTTPException(status_code=403, detail=user.get("ban_reason") or "Account is banned.")
    if not api_limiter.allow(f"otp_req:{user['id']}", 5, 300):
        raise HTTPException(status_code=429, detail="Too many OTP requests. Please wait a few minutes.")

    ok, err, resolved_campus = validate_campus_email(payload.email, payload.campusCode)
    if not ok:
        raise HTTPException(status_code=400, detail=err)

    normalized_email = payload.email.strip().lower()
    email_hash = hash_value(normalized_email, "email")
    ban_reason = is_value_banned("email_hash", email_hash)
    if ban_reason:
        raise HTTPException(status_code=403, detail=f"This campus email is banned: {ban_reason}")

    latest = get_latest_active_otp(user["id"])
    if latest and (time.time() - latest["created_at"]) < OTP_RESEND_COOLDOWN_SECONDS:
        wait = int(OTP_RESEND_COOLDOWN_SECONDS - (time.time() - latest["created_at"])) + 1
        raise HTTPException(status_code=429, detail=f"Please wait {wait}s before requesting another code.")

    code = generate_otp()
    salt = generate_token(12)
    otp_hash = hash_otp(code, salt)
    email_masked = mask_email(normalized_email)
    expires_at = time.time() + OTP_TTL_SECONDS

    create_email_otp(
        user_id=user["id"],
        campus_code=resolved_campus,
        email_hash=email_hash,
        email_masked=email_masked,
        otp_hash=otp_hash,
        salt=salt,
        expires_at=expires_at,
    )
    if payload.department:
        update_user_profile(user["id"], user["display_alias"], department=payload.department)

    campus_name = (CAMPUS_BY_CODE.get(resolved_campus) or {}).get("name", resolved_campus)
    emailed = False
    try:
        emailed = _send_otp_email(normalized_email, code, campus_name)
    except Exception as exc:
        if not DEV_MODE:
            raise HTTPException(status_code=500, detail="Could not send verification email.") from exc

    if not emailed and not DEV_MODE:
        raise HTTPException(status_code=503, detail="Email verification is temporarily unavailable (SMTP is not configured).")

    resp: dict[str, Any] = {
        "ok": True,
        "campusCode": resolved_campus,
        "campusName": campus_name,
        "emailMasked": email_masked,
        "expiresInSeconds": OTP_TTL_SECONDS,
        "deliveredVia": "email" if emailed else "dev_preview",
    }
    if not emailed and DEV_MODE:
        # Local dev fallback when SMTP is not configured
        resp["devOtpPreview"] = code
    return resp


@app.post("/api/verify/email/confirm")
async def confirm_email_otp(payload: OtpVerifyPayload, user: dict[str, Any] = Depends(require_user)) -> dict[str, Any]:
    if user.get("is_banned"):
        raise HTTPException(status_code=403, detail=user.get("ban_reason") or "Account is banned.")

    otp_row = get_latest_active_otp(user["id"])
    if not otp_row:
        raise HTTPException(status_code=400, detail="No active OTP code found. Please request a new one.")
    if time.time() > otp_row["expires_at"]:
        raise HTTPException(status_code=400, detail="OTP code expired. Please request a new one.")
    if otp_row["attempts"] >= OTP_MAX_ATTEMPTS:
        raise HTTPException(status_code=400, detail="Too many wrong attempts. Please request a new OTP.")

    submitted = payload.code.strip()
    if hash_otp(submitted, otp_row["salt"]) != otp_row["otp_hash"]:
        attempts = increment_otp_attempt(otp_row["id"])
        remaining = max(0, OTP_MAX_ATTEMPTS - attempts)
        raise HTTPException(status_code=400, detail=f"Incorrect code. {remaining} attempt(s) left.")

    updated = consume_otp_and_verify_user(
        otp_id=otp_row["id"],
        user_id=user["id"],
        campus_code=otp_row["campus_code"],
        email_hash=otp_row["email_hash"],
        email_masked=otp_row["email_masked"],
        department=payload.department,
    )
    return {"ok": True, "user": _public_user(updated)}


@app.post("/api/verify/id-card")
async def upload_id_card(
    campusCode: str = Form(...),
    department: str = Form(...),
    studentId: str = Form(...),
    fullNameHint: str = Form(""),
    idPhoto: UploadFile = File(...),
    user: dict[str, Any] = Depends(require_user),
) -> dict[str, Any]:
    if user.get("is_banned"):
        raise HTTPException(status_code=403, detail=user.get("ban_reason") or "Account is banned.")
    if not api_limiter.allow(f"id_upload:{user['id']}", 5, 600):
        raise HTTPException(status_code=429, detail="Too many uploads. Please wait before submitting again.")

    if campusCode not in CAMPUS_BY_CODE:
        raise HTTPException(status_code=400, detail="Please select a valid university / campus.")

    cleaned_id = studentId.strip()
    if not STUDENT_ID_RE.match(cleaned_id):
        raise HTTPException(status_code=400, detail="Student ID should be 4–24 characters (letters, digits, hyphens, or slashes).")

    student_id_hash = hash_value(f"{campusCode}:{cleaned_id}", "student_id")
    ban_reason = is_value_banned("student_id_hash", student_id_hash)
    if ban_reason:
        raise HTTPException(status_code=403, detail=f"This student ID is banned: {ban_reason}")

    raw_bytes = await idPhoto.read()
    try:
        stored_filename, img_sha256 = validate_and_save_id_image(raw_bytes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    record = create_id_verification(
        user_id=user["id"],
        campus_code=campusCode,
        department=department.strip()[:60] or "Other",
        student_id_hash=student_id_hash,
        student_id_masked=mask_student_id(cleaned_id),
        full_name_hint=fullNameHint.strip()[:60],
        image_filename=stored_filename,
        image_sha256=img_sha256,
    )
    refreshed = get_user_by_id(user["id"])
    return {
        "ok": True,
        "verificationId": record["id"],
        "privacyNotice": "EXIF metadata stripped. Your ID photo is permanently deleted as soon as an admin reviews it.",
        "user": _public_user(refreshed),
    }


# ---------------------------------------------------------------------------
# Admin Verification & Moderation API
# ---------------------------------------------------------------------------

@app.get("/api/admin/overview")
async def admin_overview(_: None = Depends(require_admin)) -> dict[str, Any]:
    return {
        "stats": get_admin_stats(),
        "live": room_manager.live_stats(),
        "pendingVerifications": get_pending_verifications(),
        "openReports": get_reports("open"),
        "actionedReports": get_reports("actioned"),
    }


@app.get("/api/admin/verifications/{vid}/image")
async def admin_verification_image(
    vid: str,
    admin_token: str | None = Query(default=None, alias="token"),
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> FileResponse:
    if not verify_admin_passphrase(x_admin_token or admin_token, ADMIN_PASSPHRASE):
        raise HTTPException(status_code=403, detail="Invalid admin passphrase.")
    rec = get_verification_by_id(vid)
    if not rec or not rec.get("image_filename"):
        raise HTTPException(status_code=404, detail="ID image not found or already purged.")
    path = (UPLOAD_DIR / Path(rec["image_filename"]).name).resolve()
    if UPLOAD_DIR.resolve() not in path.parents or not path.exists():
        raise HTTPException(status_code=404, detail="ID image already deleted from disk.")
    return FileResponse(str(path), media_type="image/jpeg")


@app.post("/api/admin/verifications/{vid}/review")
async def admin_review_verification(
    vid: str,
    payload: AdminReviewPayload,
    _: None = Depends(require_admin),
) -> dict[str, Any]:
    rec = get_verification_by_id(vid)
    if not rec:
        raise HTTPException(status_code=404, detail="Verification record not found.")
    # Immediately and permanently purge the student ID card photo after decision
    purged = delete_id_image(rec.get("image_filename"))
    updated = review_id_verification(
        vid=vid,
        decision=payload.decision,
        admin_note=payload.adminNote.strip(),
        image_purged=purged,
    )
    return {"ok": True, "imagePurged": purged, "verification": updated}


@app.post("/api/admin/reports/{rid}/resolve")
async def admin_resolve_report(
    rid: str,
    payload: AdminReportResolvePayload,
    _: None = Depends(require_admin),
) -> dict[str, Any]:
    updated = resolve_report(
        rid=rid,
        status=payload.status,
        admin_note=payload.adminNote.strip(),
        ban_reported=payload.banReported,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Report not found.")
    if payload.banReported:
        await room_manager.force_disconnect_banned(
            updated["reported_id"],
            payload.adminNote.strip() or "Your account has been banned for violating campus rules.",
        )
    return {"ok": True, "report": updated}


# ---------------------------------------------------------------------------
# WebSocket Chat & Matching Endpoint
# ---------------------------------------------------------------------------

@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket, token: str = Query(default="")) -> None:
    if not token:
        await ws.close(code=4001, reason="Missing token")
        return
    user = get_user_by_token_hash(hash_value(token, "session"))
    if not user:
        await ws.close(code=4001, reason="Invalid token")
        return
    if user.get("is_banned"):
        await ws.close(code=4003, reason="Account banned")
        return
    if not user.get("verified"):
        await ws.close(code=4002, reason="Student verification required")
        return

    user_id = user["id"]
    await room_manager.connect(user_id, ws)
    try:
        while True:
            payload = await ws.receive_json()
            # Refresh user row periodically in case banned/updated
            fresh_user = get_user_by_id(user_id)
            if not fresh_user or fresh_user.get("is_banned"):
                await ws.send_json({"event": "banned", "message": "Your account has been banned."})
                await ws.close(code=4003, reason="Banned")
                break
            await room_manager.handle_event(fresh_user, payload)
    except WebSocketDisconnect:
        await room_manager.disconnect(user_id, ws)
    except Exception:
        await room_manager.disconnect(user_id, ws)
