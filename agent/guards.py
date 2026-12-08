"""
agent/guards.py
Code-level safety checks around the small local model. The model is told
these rules in the system prompt too, but a 3B model doesn't always follow
them, so the important ones are enforced here.

    reply_language(message, history)   "en" | "de": which language to answer in
    article_numbers_in(text)           digit strings of article numbers like 1004626.00
    looks_like_article_number(value)   True for "1004626.00", "10.0815"
    ungrounded_claims(answer, ...)     stock figures / site names not backed by a tool result
"""
from __future__ import annotations

import json
import re

# ── Reply language ────────────────────────────────────────────────────────────

_DE_WORDS = {
    "der", "die", "das", "und", "ist", "wie", "viele", "wir", "haben", "nicht", "ich", "mit",
    "für", "von", "bitte", "zeig", "zeige", "gib", "mir", "ein", "eine", "einen", "welche",
    "welcher", "was", "wo", "noch", "auf", "im", "zum", "zur", "bis", "vom", "gibt", "es",
    "sind", "kannst", "du", "den", "dem", "des", "frei", "verfügbar", "stück", "auftrag",
    "anfrage", "lager", "standort", "standorte", "brauchen", "benötigen", "aktuell", "neueste",
    "letzte", "letzten", "zu", "über", "insgesamt", "jeden", "jedem",
}
_EN_WORDS = {
    "the", "and", "is", "how", "many", "we", "have", "not", "with", "for", "from", "please",
    "show", "give", "me", "a", "an", "which", "what", "where", "still", "on", "in", "to",
    "until", "there", "are", "can", "you", "of", "free", "available", "status", "ticket",
    "details", "find", "need", "latest", "each", "site", "sites", "total", "about", "do",
}
# Only real requests count: "in English please", "auf Deutsch", "answer in German".
# A complaint like "they are still in german" is not a request for German.
_VERBS = r"(answer|reply|respond|write|translate|give|show|explain|antworte\w*|schreib\w*|übersetz\w*)"
_ASK_EN = re.compile(rf"^\W*(in\s+)?(english|englisch)\b|\b(auf|ins)\s+englisch\b|\bin\s+english\s+please\b"
                     rf"|\b{_VERBS}\b[^.?!]{{0,25}}\b(english|englisch)\b", re.I)
_ASK_DE = re.compile(rf"^\W*(in\s+)?(german|deutsch)\b|\bauf\s+deutsch\b|\bins\s+deutsche\b|\bin\s+german\s+please\b"
                     rf"|\b{_VERBS}\b[^.?!]{{0,25}}\b(german|deutsch)\b", re.I)


def _explicit(text: str) -> str | None:
    if _ASK_EN.search(text):
        return "en"
    if _ASK_DE.search(text):
        return "de"
    return None


def _detect(text: str) -> str | None:
    words = re.findall(r"[a-zäöüß]+", text.lower())
    de = sum(w in _DE_WORDS for w in words) + 2 * len(re.findall(r"[äöüß]", text.lower()))
    en = sum(w in _EN_WORDS for w in words)
    if de == en == 0 or de == en:
        return None
    return "de" if de > en else "en"


def reply_language(message: str, history: list[dict] | None = None) -> str:
    """Language of the reply: an explicit request ("in English") wins, then the
    language the user is writing in, then earlier user messages, then English."""
    earlier = [m.get("content", "") for m in (history or []) if m.get("role") == "user"][::-1]
    return (_explicit(message) or _detect(message)
            or next((l for l in map(_explicit, earlier) if l), None)
            or next((l for l in map(_detect, earlier) if l), None)
            or "en")


# ── Article numbers vs ticket numbers ─────────────────────────────────────────
# easyJOB article numbers have a dot (1004626.00, 10.0815); Freshdesk ticket
# numbers are plain integers (1107).

_ARTICLE_NO = re.compile(r"(?<![\d.,])(\d+)[.,](\d+)(?![\d.,])")


def looks_like_article_number(value) -> bool:
    return bool(re.fullmatch(r"\s*#?\d+[.,]\d+\s*", str(value)))


def article_numbers_in(text: str) -> set[str]:
    """Digit strings a model might turn an article number into when it wrongly
    calls get_ticket: 1015002.00 → {"1015002", "101500200"}."""
    out = set()
    for whole, frac in _ARTICLE_NO.findall(text or ""):
        out.add(whole.lstrip("0") or "0")
        out.add((whole + frac).lstrip("0") or "0")
    return out


# ── Grounding: stock figures and site names must come from tool results ───────

_DATES = re.compile(r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?Z?)?\b"
                    r"|\b\d{1,2}\.\d{1,2}\.(?:\d{4}|\d{2})\b")
_THOUSANDS = re.compile(r"(?<![\d.,])\d{1,3}(?:[.,]\d{3})+(?![\d.,])")
_DECIMAL_ID = re.compile(r"(?<![\d.,])\d+[.,]\d+(?![\d.,])")
_SITE = re.compile(r"\b[A-Z]{2}\s?-\s?[A-ZÄÖÜ][\wäöüß]+(?:[ -][A-ZÄÖÜ][\wäöüß]+)?")

STOCK_TOOLS = {"check_inventory", "stock_by_site"}

_STOCK_WORDS = (
    "unit", "units", "pcs", "piece", "pieces", "stück", "stk", "einheit", "einheiten",
    "available", "availability", "free", "frei", "verfügbar", "owned", "stock", "lager",
    "bestand", "overbooked", "überbucht", "short",
)
_TOKEN = re.compile(r"-?\d+|[A-Za-zÄÖÜäöüß]+")


def _normalise(text: str) -> str:
    """Drop dates and article numbers; turn 1.200 / 1,200 into 1200."""
    text = _DATES.sub(" ", text)
    text = _THOUSANDS.sub(lambda m: re.sub(r"[.,]", "", m.group()), text)
    return _DECIMAL_ID.sub(" ", text)


def _numbers(text: str) -> set[int]:
    """Every number in the evidence: normalised (1.200 → 1200) plus raw digit
    runs, so day numbers inside dates and parts of article numbers count too."""
    raw = re.findall(r"\d+", text) + re.findall(r"\d+", _normalise(text))
    return {int(n) for n in raw}


def _stock_claims(answer: str) -> set[int]:
    """Numbers written right next to a stock word ('120 units', 'available: 80')."""
    tokens = _TOKEN.findall(_normalise(answer))
    claims = set()
    for i, tok in enumerate(tokens):
        if not re.fullmatch(r"-?\d+", tok):
            continue
        window = [t.lower() for t in tokens[max(0, i - 3): i + 4] if not t[0].isdigit() and t[0] != "-"]
        if any(w.startswith(_STOCK_WORDS) for w in window):
            claims.add(abs(int(tok)))
    return claims


def ungrounded_claims(answer: str, tool_calls: list[dict], user_message: str = "",
                      history: list[dict] | None = None) -> list[str]:
    """Stock figures and site names in the answer that appear in no tool result,
    in the user's question or in earlier conversation. Empty list = all good."""
    evidence = " ".join(
        [json.dumps(c.get("output"), ensure_ascii=False, default=str) for c in tool_calls]
        + [user_message] + [str(m.get("content", "")) for m in (history or [])]
    )
    known_numbers = _numbers(evidence)
    issues = [f"number {n}" for n in sorted(_stock_claims(answer) - known_numbers)]

    def key(site: str) -> str:
        return re.sub(r"\s", "", site).lower()

    known_sites = {key(s) for s in _SITE.findall(evidence)}
    for site in dict.fromkeys(_SITE.findall(answer)):
        k = key(site)
        if not any(k == ks or k.startswith(ks) or ks.startswith(k) for ks in known_sites):
            issues.append(f"site '{site}'")
    return issues


def stock_tool_succeeded(tool_calls: list[dict]) -> bool:
    return any(c["tool"] in STOCK_TOOLS and isinstance(c.get("output"), dict)
               and "error" not in c["output"] for c in tool_calls)
