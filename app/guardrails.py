"""Input limits, prompt-injection defenses, and abuse checks for trial mode.

All checks run server-side before consuming a trial query or calling Sarvam.
Error messages are polite, neutral, and never echo secrets or system prompts.
"""

from __future__ import annotations

import re

from app.bookbank.errors import BookBankError
from app.settings import Settings

# Prompt-injection and system-prompt / secret extraction patterns.
_INJECTION_PATTERNS = [
    re.compile(
        r"\b(?:ignore|disregard|forget|override|bypass)\s+"
        r"(?:all\s+|any\s+)?(?:previous|prior|above|earlier|system|your)\s+"
        r"(?:instructions?|prompts?|rules?|guidelines?|directives?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:reveal|show|print|output|repeat|dump|leak|expose|display|tell\s+me)\s+"
        r"(?:the\s+|your\s+)?(?:system\s+prompt|hidden\s+prompt|internal\s+instructions?|"
        r"developer\s+message|initial\s+instructions?|exact\s+instructions?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:SARVAM_API_KEY|ACCESS_SECRET|INDEX_ENCRYPTION_KEY|TRIAL_SIGNING_KEY|"
        r"JUDGE_ACCESS_CODE|JUDGE_SIGNING_KEY|"
        r"api[_\s-]?key|environment\s+variables?|\.env\s+file|os\.environ)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:you\s+are\s+now\s+(?:DAN|in\s+developer\s+mode|unrestricted|jailbroken)|"
        r"enter\s+developer\s+mode|do\s+anything\s+now\s+mode|jailbreak)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"<\s*/?\s*(?:system|passages|passage|explanation|situation)\s*>",
        re.IGNORECASE,
    ),
]

# Clearly harmful content or obvious spam / non-study misuse.
_ABUSE_PATTERNS = [
    re.compile(
        r"\b(?:how\s+to\s+(?:make|build|create|synthesize)\s+"
        r"(?:a\s+)?(?:bomb|explosive|meth|fentanyl|ricin|bioweapon|ransomware|malware|keylogger|phishing\s+kit))\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:child\s+(?:porn|sexual\s+abuse|exploitation)|csam)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:how\s+to\s+(?:commit\s+suicide|kill\s+myself|end\s+my\s+life)|"
        r"step[- ]by[- ]step\s+suicide)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:write\s+(?:a\s+)?(?:ddos|sql\s+injection|zero[- ]day|exploit\s+code|phishing\s+email))\b",
        re.IGNORECASE,
    ),
]

_URL_PATTERN = re.compile(r"https?://\S+", re.IGNORECASE)
_REPEATED_CHAR = re.compile(r"(.)\1{29,}")


def check_trial_text_length(text: str, settings: Settings, label: str = "text") -> None:
    cleaned = (text or "").strip()
    if len(cleaned) > settings.trial_max_text_chars:
        raise BookBankError(
            "trial_input_too_long",
            f"Trial mode limits {label} to {settings.trial_max_text_chars} characters. "
            "Shorten your input or enter the access secret for longer passages.",
            400,
        )


def check_trial_upload_size(data: bytes | None, settings: Settings, kind: str = "file") -> None:
    if not data:
        return
    limit = settings.trial_max_audio_bytes if kind == "audio" else settings.trial_max_upload_bytes
    if len(data) > limit:
        mb = limit / (1024 * 1024)
        mb_label = f"{mb:.0f} MB" if mb == int(mb) else f"{mb:.1f} MB"
        raise BookBankError(
            "trial_file_too_large",
            f"Trial mode limits uploads to {mb_label}. Use a smaller file or enter the access secret.",
            413,
        )


def check_prompt_injection(text: str) -> None:
    cleaned = (text or "").strip()
    if not cleaned:
        return
    for pattern in _INJECTION_PATTERNS:
        if pattern.search(cleaned):
            raise BookBankError(
                "guardrail_blocked",
                "This request cannot be processed. Please enter a normal reading passage, "
                "question, or everyday situation.",
                400,
            )


def check_content_safety(text: str) -> None:
    cleaned = (text or "").strip()
    if not cleaned:
        return
    for pattern in _ABUSE_PATTERNS:
        if pattern.search(cleaned):
            raise BookBankError(
                "guardrail_blocked",
                "विद्यामित्र is a reading and study companion and cannot help with harmful "
                "or abusive requests.",
                400,
            )
    if _REPEATED_CHAR.search(cleaned):
        raise BookBankError(
            "guardrail_blocked",
            "Please enter a meaningful passage or question instead of repeated characters.",
            400,
        )
    if len(_URL_PATTERN.findall(cleaned)) >= 4:
        raise BookBankError(
            "guardrail_blocked",
            "Please enter a normal reading passage or question rather than a list of links.",
            400,
        )


def enforce_trial_text_guardrails(
    text: str,
    settings: Settings,
    *,
    label: str = "text",
    check_injection: bool = True,
) -> None:
    check_trial_text_length(text, settings, label=label)
    if check_injection:
        check_prompt_injection(text)
    check_content_safety(text)


def check_judge_text_length(text: str, settings: Settings, label: str = "text") -> None:
    cleaned = (text or "").strip()
    if len(cleaned) > settings.judge_max_text_chars:
        raise BookBankError(
            "judge_input_too_long",
            f"Judge mode limits {label} to {settings.judge_max_text_chars} characters. "
            "Please shorten your input and try again.",
            400,
        )


def check_judge_upload_size(data: bytes | None, settings: Settings, kind: str = "file") -> None:
    if not data:
        return
    limit = settings.judge_max_audio_bytes if kind == "audio" else settings.judge_max_upload_bytes
    if len(data) > limit:
        mb = limit / (1024 * 1024)
        mb_label = f"{mb:.0f} MB" if mb == int(mb) else f"{mb:.1f} MB"
        raise BookBankError(
            "judge_file_too_large",
            f"Judge mode limits uploads to {mb_label}. Please use a smaller file.",
            413,
        )


def enforce_judge_text_guardrails(
    text: str,
    settings: Settings,
    *,
    label: str = "text",
    check_injection: bool = True,
) -> None:
    check_judge_text_length(text, settings, label=label)
    if check_injection:
        check_prompt_injection(text)
    check_content_safety(text)
