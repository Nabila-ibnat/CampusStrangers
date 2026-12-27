# CampusStrangers

A privacy-first, **campus-based random text chat** web app where **only verified university students** can enter — supporting both **instant campus email OTP** (`.edu.bd`, `.ac.bd`, `.edu`) and **student ID card photo upload** with moderator review.

## Quick Start

```powershell
py -3.12 run.py
```

Then open **http://127.0.0.1:8000** in your browser.

- To test live 1-on-1 matching locally, open a **second Incognito window** (so each tab gets its own student session).
- **Dev OTP mode:** When `SMTP_HOST` is not set, the 6-digit OTP code is displayed right inside the verification box for fast local testing.
- **Admin console:** Click **Admin** in the top bar. Default dev passphrase: `campus-admin-2026` (override with `ADMIN_PASSPHRASE`).

## Features Built

- **Dual Student Verification**
  - **Campus Email OTP:** Validates official Bangladesh university domains (DU, BUET, NSU, BRACU, IUB, AIUB, EWU, AUST, UIU, DIU, RU, CU, JU, KU, SUST, KUET, RUET, CUET, BUP, MIST, IUT, plus any `*.edu.bd` / `*.ac.bd` / `*.edu`). Hashed 6-digit OTP, 5-min expiry, attempt limit, and resend cooldown.
  - **Student ID Card Photo Upload:** Validates real JPEG/PNG/WebP images (max 5 MB), **strips all EXIF/GPS metadata** using Pillow, stores only an HMAC hash of the student ID number for duplicate/ban checks, queues for admin review, and **permanently deletes the ID photo file** the moment an admin approves or rejects it.
- **Campus-Aware Atomic Matching**
  - Hard scope filter (**never** bypassed on timeout): *My campus only*, *Any verified campus*, or *Other campuses only*.
  - Soft preferences (interests & same department) with automatic 6-second fallback inside the hard scope.
  - Cooldown map (prevents immediate re-match after Next) + permanent blocks.
- **Anonymous Ephemeral Real-Time Chat**
  - Typing indicators, timestamps, reply-to quotes, emoji reactions, **Next**, **Block**, **Report** (captures last 50 messages to SQLite), double opt-in **Add friend**, and client-side **Save chat** (`.txt` download, never stored on server).
  - Rooms live in memory only and wipe cleanly on leave / reconnect grace expiry.
- **Bangla + Banglish + English Moderation**
  - Unicode + zero-width + leetspeak/separator normalization to block severe abuse.
  - Auto-masks phone numbers (including Bangla digits `০১৭...`), emails, and external links.
- **Admin Verification & Moderation Console**
  - Live stats, pending student ID photo review (with duplicate ID/image alerts + instant purge on decision), and open report transcripts with dismiss/review/ban (bans by account + email hash + student ID hash).

## Environment Variables (Production)

| Variable | Default | Purpose |
|---|---|---|
| `CAMPUS_SECRET_KEY` | dev string | HMAC secret for hashing sessions, emails, and student IDs |
| `ADMIN_PASSPHRASE` | `campus-admin-2026` | Moderator console passphrase |
| `CAMPUS_DEV_MODE` | `true` | Set `false` in production so OTPs are never returned in API responses |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`, `SMTP_FROM` | unset | Real SMTP server for sending campus email OTPs |
| `HOST`, `PORT` | `127.0.0.1`, `8000` | Server bind address |

## Scaling Path

For high concurrency (10k–100k+ students):
1. Move `RoomManager` matching queues and `cooldown` sets to **Redis Sorted Sets (`ZSET`) + Lua scripts** for atomic multi-worker matching.
2. Swap SQLite for **PostgreSQL** and run behind HTTPS/WSS (`nginx` or Caddy).
3. Add a CAPTCHA/Turnstile check on OTP requests and ID card uploads, plus an AI toxicity classifier after the fast rule-based filter.
