"""Application configuration, campus registry, and environment settings."""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("CAMPUS_DATA_DIR", str(BASE_DIR / "data")))
UPLOAD_DIR = DATA_DIR / "id_uploads"
DB_PATH = Path(os.getenv("CAMPUS_DB_PATH", str(DATA_DIR / "campus.db")))
FRONTEND_DIR = BASE_DIR / "frontend"

# Ensure runtime directories exist
DATA_DIR.mkdir(parents=True, exist_ok=True)
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

# Security & admin config (override in production via environment variables)
SECRET_KEY = os.getenv("CAMPUS_SECRET_KEY", "dev-campus-secret-change-in-production-9f8a7b6c")
ADMIN_PASSPHRASE = os.getenv("ADMIN_PASSPHRASE", "campus-admin-2026")
DEV_MODE = os.getenv("CAMPUS_DEV_MODE", "true").lower() in ("1", "true", "yes")

# Optional SMTP settings for sending real campus OTP emails
SMTP_HOST = os.getenv("SMTP_HOST", "")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASS = os.getenv("SMTP_PASS", "")
SMTP_FROM = os.getenv("SMTP_FROM", "verify@campusstrangers.local")

# Limits & timings
MAX_ID_UPLOAD_BYTES = 5 * 1024 * 1024  # 5 MB
OTP_TTL_SECONDS = 300  # 5 minutes
OTP_RESEND_COOLDOWN_SECONDS = 30
OTP_MAX_ATTEMPTS = 5
NEXT_COOLDOWN_SECONDS = 1.5
SOFT_FILTER_TIMEOUT_SECONDS = 6.0
REMATCH_COOLDOWN_SECONDS = 90.0
RECONNECT_GRACE_SECONDS = 6.0
ROOM_DELETE_TTL_SECONDS = 120.0
REPORT_SNAPSHOT_LIMIT = 50
MSG_RATE_LIMIT_PER_5S = 10

# Supported campuses (Bangladesh universities + generic academic domain fallback)
CAMPUSES: list[dict] = [
    {"code": "DU", "name": "University of Dhaka", "domains": ["du.ac.bd", "univdhaka.edu"]},
    {"code": "BUET", "name": "BUET", "domains": ["buet.ac.bd"]},
    {"code": "NSU", "name": "North South University", "domains": ["northsouth.edu"]},
    {"code": "BRACU", "name": "BRAC University", "domains": ["bracu.ac.bd", "g.bracu.ac.bd"]},
    {"code": "IUB", "name": "Independent University, Bangladesh", "domains": ["iub.edu.bd"]},
    {"code": "AIUB", "name": "AIUB", "domains": ["aiub.edu", "student.aiub.edu"]},
    {"code": "EWU", "name": "East West University", "domains": ["ewubd.edu", "std.ewubd.edu"]},
    {"code": "AUST", "name": "AUST", "domains": ["aust.edu"]},
    {"code": "UIU", "name": "United International University", "domains": ["uiu.ac.bd"]},
    {"code": "DIU", "name": "Daffodil International University", "domains": ["diu.edu.bd"]},
    {"code": "RU", "name": "University of Rajshahi", "domains": ["ru.ac.bd"]},
    {"code": "CU", "name": "University of Chittagong", "domains": ["cu.ac.bd"]},
    {"code": "JU", "name": "Jahangirnagar University", "domains": ["juniv.edu"]},
    {"code": "KU", "name": "Khulna University", "domains": ["ku.ac.bd"]},
    {"code": "SUST", "name": "SUST", "domains": ["sust.edu", "student.sust.edu"]},
    {"code": "KUET", "name": "KUET", "domains": ["kuet.ac.bd", "stud.kuet.ac.bd"]},
    {"code": "RUET", "name": "RUET", "domains": ["ruet.ac.bd"]},
    {"code": "CUET", "name": "CUET", "domains": ["cuet.ac.bd", "student.cuet.ac.bd"]},
    {"code": "BUP", "name": "Bangladesh University of Professionals", "domains": ["bup.edu.bd"]},
    {"code": "MIST", "name": "MIST", "domains": ["mist.ac.bd"]},
    {"code": "IUT", "name": "Islamic University of Technology", "domains": ["iut-dhaka.edu"]},
    {"code": "OTHER", "name": "Other Verified University / College", "domains": []},
]

CAMPUS_BY_CODE = {c["code"]: c for c in CAMPUSES}

DEPARTMENTS = [
    "CSE / CS",
    "EEE",
    "ECE / ETE",
    "BBA / Business",
    "Economics",
    "English",
    "Law",
    "Architecture",
    "Civil Engineering",
    "Mechanical Engineering",
    "Pharmacy",
    "Biotech / Life Sciences",
    "Physics / Math",
    "Medicine / MBBS",
    "Media / Journalism",
    "Other",
]

INTEREST_OPTIONS = [
    "Coding",
    "Cricket",
    "Football",
    "Anime",
    "Movies",
    "Music",
    "Gaming",
    "Adda",
    "Exams & Study",
    "Startups",
    "Photography",
    "Books",
    "Coffee & Food",
    "Meming",
    "Travel",
    "Career & Internships",
]

ALLOWED_REACTIONS = {"❤️", "😂", "👍", "😮", "😢", "🔥"}
