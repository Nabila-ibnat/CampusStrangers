"""Security utilities: hashing, tokens, rate limiting, and safe ID image handling."""

from __future__ import annotations

import hashlib
import hmac
import io
import re
import secrets
import time
import uuid
from collections import defaultdict, deque
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

from backend.config import (
    CAMPUSES,
    MAX_ID_UPLOAD_BYTES,
    SECRET_KEY,
    UPLOAD_DIR,
)

EMAIL_RE = re.compile(r"^[a-zA-Z0-9._%+\-]+@([a-zA-Z0-9.\-]+\.[a-zA-Z]{2,})$")
STUDENT_ID_RE = re.compile(r"^[a-zA-Z0-9\-/]{4,24}$")


def hash_value(value: str, namespace: str = "generic") -> str:
    """Deterministic HMAC-SHA256 hash so raw student IDs/emails are not stored plaintext for dedup/bans."""
    msg = f"{namespace}:{value.strip().lower()}".encode("utf-8")
    return hmac.new(SECRET_KEY.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def hash_otp(code: str, salt: str) -> str:
    return hashlib.sha256(f"{salt}:{code}".encode("utf-8")).hexdigest()


def generate_otp() -> str:
    return f"{secrets.randbelow(900000) + 100000:06d}"


def generate_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def mask_student_id(raw_id: str) -> str:
    cleaned = raw_id.strip()
    if len(cleaned) <= 4:
        return "••••"
    return "•" * (len(cleaned) - 4) + cleaned[-4:]


def mask_email(email: str) -> str:
    local, _, domain = email.partition("@")
    if len(local) <= 2:
        masked_local = local[0] + "*" if local else "*"
    else:
        masked_local = local[0] + "***" + local[-1]
    return f"{masked_local}@{domain}"


def validate_campus_email(email: str, selected_campus_code: str) -> tuple[bool, str, str]:
    """Validate that email is an academic address matching the selected campus (or auto-matched).

    Returns (ok, error_message, resolved_campus_code).
    """
    normalized = email.strip().lower()
    m = EMAIL_RE.match(normalized)
    if not m:
        return False, "Please enter a valid university email address.", ""
    domain = m.group(1)

    matched_code = ""
    for campus in CAMPUSES:
        if campus["code"] == "OTHER":
            continue
        for allowed in campus["domains"]:
            if domain == allowed or domain.endswith("." + allowed):
                matched_code = campus["code"]
                break
        if matched_code:
            break

    is_generic_edu = (
        domain.endswith(".edu.bd")
        or domain.endswith(".ac.bd")
        or domain.endswith(".edu")
    )

    if selected_campus_code and selected_campus_code != "OTHER":
        target = next((c for c in CAMPUSES if c["code"] == selected_campus_code), None)
        if not target:
            return False, "Selected campus is not recognized.", ""
        if matched_code and matched_code != selected_campus_code:
            return (
                False,
                f"This email domain belongs to {matched_code}, not {selected_campus_code}. Please select the matching campus.",
                "",
            )
        if not matched_code:
            if is_generic_edu:
                return True, "", selected_campus_code
            allowed_hint = ", ".join(target["domains"][:2])
            return (
                False,
                f"Expected a {target['code']} email (e.g. {allowed_hint}). No campus email? Use ID Card Photo Upload instead.",
                "",
            )
        return True, "", matched_code

    # OTHER or unspecified campus
    if matched_code:
        return True, "", matched_code
    if is_generic_edu:
        return True, "", "OTHER"
    return (
        False,
        "Only university email domains (.edu.bd, .ac.bd, .edu) are accepted for OTP verification. Use ID Card Photo Upload if your college has no email.",
        "",
    )


def validate_and_save_id_image(raw_bytes: bytes) -> tuple[str, str]:
    """Validate uploaded ID photo, strip EXIF/GPS metadata, resize, and store safely under UPLOAD_DIR.

    Returns (stored_filename, sha256_digest).
    """
    if not raw_bytes:
        raise ValueError("Uploaded image file is empty.")
    if len(raw_bytes) > MAX_ID_UPLOAD_BYTES:
        raise ValueError("ID card image must be 5 MB or smaller.")

    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            img_format = (img.format or "").upper()
            if img_format not in {"JPEG", "JPG", "PNG", "WEBP"}:
                raise ValueError("Only JPEG, PNG, or WebP images are accepted.")
            # Apply EXIF orientation then drop ALL metadata by creating a clean RGB copy
            img = ImageOps.exif_transpose(img)
            width, height = img.size
            if width < 200 or height < 120:
                raise ValueError("Image resolution is too low. Please upload a clear photo of your student ID card.")
            img = img.convert("RGB")
            img.thumbnail((1400, 1400), Image.Resampling.LANCZOS)

            clean_buf = io.BytesIO()
            img.save(clean_buf, format="JPEG", quality=86, optimize=True)
            clean_bytes = clean_buf.getvalue()
    except UnidentifiedImageError as exc:
        raise ValueError("Could not read image. Please upload a valid JPEG, PNG, or WebP photo.") from exc

    digest = hashlib.sha256(clean_bytes).hexdigest()
    filename = f"{uuid.uuid4().hex}.jpg"
    target = UPLOAD_DIR / filename
    target.write_bytes(clean_bytes)
    return filename, digest


def delete_id_image(filename: str | None) -> bool:
    """Permanently remove a stored ID card image file from disk."""
    if not filename:
        return False
    # Prevent path traversal
    safe_name = Path(filename).name
    target = (UPLOAD_DIR / safe_name).resolve()
    if UPLOAD_DIR.resolve() not in target.parents:
        return False
    if target.exists():
        try:
            target.unlink()
            return True
        except OSError:
            return False
    return False


def verify_admin_passphrase(provided: str | None, expected: str) -> bool:
    if not provided:
        return False
    return hmac.compare_digest(provided.strip().encode("utf-8"), expected.encode("utf-8"))


class SlidingWindowRateLimiter:
    """Lightweight in-memory sliding-window rate limiter."""

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str, limit: int, window_seconds: float) -> bool:
        now = time.monotonic()
        q = self._hits[key]
        cutoff = now - window_seconds
        while q and q[0] < cutoff:
            q.popleft()
        if len(q) >= limit:
            return False
        q.append(now)
        return True
