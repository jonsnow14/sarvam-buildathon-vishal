"""Language codes and names used by परिस्थिति (paristhiti) and अनुवाद (anuvāda).

Dictate reports Odia as `or-IN`. The architecture keeps that split in one
language module so later flows can map it to `od-IN` where they need to.
"""

from __future__ import annotations

LANGUAGE_NAMES = {
    "hi-IN": "Hindi",
    "bn-IN": "Bengali",
    "kn-IN": "Kannada",
    "ml-IN": "Malayalam",
    "mr-IN": "Marathi",
    "or-IN": "Odia",
    "od-IN": "Odia",
    "pa-IN": "Punjabi",
    "ta-IN": "Tamil",
    "te-IN": "Telugu",
    "en-IN": "English",
    "gu-IN": "Gujarati",
    "as-IN": "Assamese",
    "ur-IN": "Urdu",
    "ne-IN": "Nepali",
    "kok-IN": "Konkani",
    "ks-IN": "Kashmiri",
    "sd-IN": "Sindhi",
    "sa-IN": "Sanskrit",
    "sat-IN": "Santali",
    "mni-IN": "Manipuri",
    "brx-IN": "Bodo",
    "mai-IN": "Maithili",
    "doi-IN": "Dogri",
}


def clean_language(code: str | None) -> str:
    """Return a known code, or an empty string when the language is unknown."""
    if not code:
        return ""
    cleaned = code.strip()
    if cleaned.lower() == "auto":
        return ""
    return cleaned if cleaned in LANGUAGE_NAMES else ""


def language_name(code: str | None) -> str:
    return LANGUAGE_NAMES.get(clean_language(code), "")


# sarvam-translate:v1 supports English and the 22 scheduled languages.
TRANSLATE_LANGUAGES = {
    code: name
    for code, name in LANGUAGE_NAMES.items()
    if code != "or-IN"
}


def translation_language(code: str | None) -> str:
    """Return a Sarvam-Translate code. Accept Dictate's Odia alias or-IN."""
    cleaned = (code or "").strip()
    if cleaned == "or-IN":
        cleaned = "od-IN"
    return cleaned if cleaned in TRANSLATE_LANGUAGES else ""
