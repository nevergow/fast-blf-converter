"""Enhanced signal list search matcher: case-insensitive, unordered tokens, fuzzy subsequence, and * / ? wildcards (Roadmap 3.5)."""
from __future__ import annotations

import re

_SEGMENT_SPLIT_RE = re.compile(r"[\s/,:;|()\[\]]+")


def _compile_wildcard(token: str) -> re.Pattern[str]:
    """Translate a glob-style token (``*`` -> ``.*``, ``?`` -> ``.``) into an anchored regex."""
    parts: list[str] = ["^"]
    for ch in token:
        if ch == "*":
            parts.append(".*")
        elif ch == "?":
            parts.append(".")
        else:
            parts.append(re.escape(ch))
    parts.append("$")
    return re.compile("".join(parts))


def _is_subsequence(needle: str, haystack: str) -> bool:
    """Return True when every character of *needle* appears in *haystack* in order."""
    if not needle:
        return True
    pos = 0
    n = len(needle)
    for ch in haystack:
        if ch == needle[pos]:
            pos += 1
            if pos == n:
                return True
    return False


class SignalQuery:
    """Compiled multi-token signal search query.

    Matching rules (case-insensitive):
    - Whitespace-separated tokens are matched in any order (logical AND).
    - Tokens containing ``*`` or ``?`` use wildcard matching against the full text
      or any individual segment (signal name, message name, unit, CAN ID).
    - Plain tokens match either as a substring or as an ordered subsequence (fuzzy match).
    """

    def __init__(self, raw: str | None = "") -> None:
        cleaned = str(raw or "").strip().lower()
        self.raw: str = cleaned
        self._tokens: list[tuple[str, re.Pattern[str] | None]] = []
        for term in cleaned.split():
            if not term:
                continue
            regex = _compile_wildcard(term) if ("*" in term or "?" in term) else None
            self._tokens.append((term, regex))

    def __bool__(self) -> bool:
        return bool(self._tokens)

    def matches(self, text: str | None) -> bool:
        if not self._tokens:
            return True
        hay = str(text or "").strip().lower()
        if not hay:
            return False
        segments: list[str] | None = None
        for term, regex in self._tokens:
            if regex is not None:
                if regex.match(hay):
                    continue
                if segments is None:
                    segments = [s for s in _SEGMENT_SPLIT_RE.split(hay) if s]
                if not any(regex.match(seg) for seg in segments):
                    return False
            else:
                if term in hay:
                    continue
                if len(term) >= 2:
                    if segments is None:
                        segments = [s for s in _SEGMENT_SPLIT_RE.split(hay) if s]
                    if any(_is_subsequence(term, seg) for seg in segments):
                        continue
                return False
        return True


def matches_signal_query(query: str | None, text: str | None) -> bool:
    """Convenience one-shot helper for matching *query* against *text*."""
    return SignalQuery(query).matches(text)
