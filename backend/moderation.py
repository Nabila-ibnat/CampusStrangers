"""Real-time safety & moderation filter for Bangla, Banglish, and English text."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

# Bangla digits -> ASCII digits
BANGLA_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")

ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff\u00ad]")
URL_RE = re.compile(r"(?i)\b(?:https?://|www\.)\S+|\b[a-z0-9\-]+\.(?:com|net|org|bd|me|ly|gg|io|xyz|top|site|link|t\.me|wa\.me)(?:/\S*)?")
EMAIL_RE = re.compile(r"(?i)[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}")
# Bangladesh mobile numbers (013-019) & generic long digit sequences even with spaces/dashes/dots
BD_PHONE_RE = re.compile(r"(?:\+?88[\s\-\.]*)?01[3-9](?:[\s\-\.]*\d){8}")
LONG_NUMBER_RE = re.compile(r"\b\d(?:[\s\-\.]*\d){8,13}\b")
HANDLE_RE = re.compile(r"(?i)\b(?:insta|instagram|snap|snapchat|telegram|tg|whatsapp|wa|fb|facebook|imo|discord)\s*[:\-@]?\s*@?[a-z0-9._]{3,}")

LEET_MAP = str.maketrans({
    "@": "a",
    "4": "a",
    "3": "e",
    "1": "i",
    "!": "i",
    "0": "o",
    "$": "s",
    "5": "s",
    "7": "t",
})

# High-severity abusive/harassment terms (kept concise for MVP; extend via external list in production)
BLOCKED_EN_TERMS = [
    r"kill\s*your\s*self",
    r"\bkys\b",
    r"\brape\b",
    r"\bnude(?:s)?\b",
    r"\bsexting\b",
    r"\bdick\s*pic\b",
    r"\bsend\s*pics?\b",
    r"\bfuck\s*you\b",
    r"\bmother\s*fucker\b",
    r"\bbitch\b",
    r"\bslut\b",
    r"\bwhore\b",
    r"\bbastard\b",
]

# Common severe Banglish harassment/slur patterns (normalized)
BLOCKED_BANGLISH_TERMS = [
    r"\bmagi\b",
    r"\bkhanki\b",
    r"\bbesa\b",
    r"\bchudi\b",
    r"\bchod\b",
    r"\bbara\b",
    r"\bharami\b",
    r"\bshuor\b",
    r"\bkutta\b",
    r"\bbokachoda\b",
    r"\bmadarchod\b",
    r"\bbainchod\b",
]

# Bangla script abusive words (normalized NFKC)
BLOCKED_BANGLA_TERMS = [
    "মাগী",
    "খানকি",
    "বেশ্যা",
    "চোদা",
    "চুদ",
    "বোকাচোদা",
    "মাদারচোদ",
    "বাইনচোদ",
    "হারামি",
    "কুত্তার বাচ্চা",
]

COMPILED_EN_BANGLISH = [re.compile(p, re.IGNORECASE) for p in BLOCKED_EN_TERMS + BLOCKED_BANGLISH_TERMS]


def _normalize_for_check(text: str) -> str:
    s = unicodedata.normalize("NFKC", text)
    s = ZERO_WIDTH_RE.sub("", s)
    s = s.translate(BANGLA_DIGITS)
    return s


def _fold_evasion(text: str) -> str:
    """Fold separators & leetspeak to catch obfuscated abuse like 'f.u.c.k' or 'm@gi'."""
    s = _normalize_for_check(text).lower().translate(LEET_MAP)
    # Collapse dot/dash/underscore/star obfuscation: "b.o.k.a" -> "boka" (won't swallow preceding "a ")
    s = re.sub(
        r"\b(?:[a-z][.\-_*]+){2,}[a-z]\b",
        lambda m: re.sub(r"[.\-_*]+", "", m.group(0)),
        s,
    )
    # Also collapse explicit space-spelled chains of 4+ letters: "f u c k" -> "fuck"
    s = re.sub(
        r"\b(?:[a-z] ){3,}[a-z]\b",
        lambda m: m.group(0).replace(" ", ""),
        s,
    )
    # Collapse repeated chars > 2: "maaaagiii" -> "maagii"
    s = re.sub(r"(.)\1{2,}", r"\1\1", s)
    return s


@dataclass
class FilterResult:
    allowed: bool
    text: str
    masked: bool = False
    warnings: list[str] | None = None
    block_reason: str | None = None


def filter_message(raw_text: str, mask_contact_info: bool = True) -> FilterResult:
    """Inspect and sanitize an outgoing chat message.

    - Blocks severe harassment/abuse in English, Banglish, and Bangla.
    - Masks phone numbers, emails, and links by default to protect student privacy.
    """
    cleaned = ZERO_WIDTH_RE.sub("", unicodedata.normalize("NFKC", raw_text)).strip()
    if not cleaned:
        return FilterResult(allowed=False, text="", block_reason="Empty message.")
    if len(cleaned) > 1000:
        cleaned = cleaned[:1000]

    folded = _fold_evasion(cleaned)
    for pattern in COMPILED_EN_BANGLISH:
        if pattern.search(folded):
            return FilterResult(
                allowed=False,
                text="",
                block_reason="Message blocked by safety filter (abusive or inappropriate language).",
            )

    normalized_bn = _normalize_for_check(cleaned)
    for term in BLOCKED_BANGLA_TERMS:
        if term in normalized_bn:
            return FilterResult(
                allowed=False,
                text="",
                block_reason="Message blocked by safety filter (abusive or inappropriate language).",
            )

    warnings: list[str] = []
    masked = False
    output = cleaned

    if mask_contact_info:
        # Check with Bangla digits normalized too
        digit_norm = normalized_bn
        if BD_PHONE_RE.search(digit_norm) or LONG_NUMBER_RE.search(digit_norm):
            output = BD_PHONE_RE.sub("[phone hidden]", output)
            output = re.sub(r"[০-৯0-9](?:[\s\-\.]*[০-৯0-9]){8,13}", "[number hidden]", output)
            masked = True
            warnings.append("Phone numbers are hidden by default to protect your privacy.")

        if EMAIL_RE.search(output):
            output = EMAIL_RE.sub("[email hidden]", output)
            masked = True
            warnings.append("Email addresses are hidden by default.")

        if URL_RE.search(output):
            output = URL_RE.sub("[link hidden]", output)
            masked = True
            warnings.append("External links are hidden to prevent phishing/spam.")

        if HANDLE_RE.search(output):
            warnings.append("Be careful sharing social media handles with strangers.")

    return FilterResult(
        allowed=True,
        text=output,
        masked=masked,
        warnings=warnings or None,
    )
