"""Parser service stripping BOM/zero-width Cf, NFKC-normalizing, and aligning char/byte spans."""

import re
import unicodedata

from .contracts import AlignedToken, OffsetVerifyResult, ParsedQuery, QueryParseError

_EXPLICIT_FORMAT_CHARS = frozenset({"\ufeff", "\u200b", "\u200c", "\u200d", "\u2060", "\u180e"})
_COMBINING_CATEGORIES = frozenset({"Mn", "Mc", "Me"})
_DOMAIN_TOKEN_RE = re.compile(
    r"(?:"
    r"(?:AC|DC)-?\d+(?:\.\d+)?"
    r"|\d+(?:[.,]\d+)?\s*(?:kA|mA|A|kV|VDC|VAC|V)"
    r"|\d+NO\d*NC|\d+NO|\d+NC|[1-4][ABC](?:PDT)?"
    r"|[A-Za-z][A-Za-z0-9_/-]*"
    r"|[\u4e00-\u9fff]+"
    r"|\d+(?:[.,]\d+)?"
    r"|[^\s]"
    r")"
)
_CJK_RE = re.compile(r"^[\u4e00-\u9fff]+$")
_RATING_RE = re.compile(r"^\d+(?:[.,]\d+)?\s*(?:kA|mA|A|kV|VDC|VAC|V)$", re.IGNORECASE)
_FORM_RE = re.compile(r"^(?:\d+NO\d*NC|\d+NO|\d+NC|[1-4][ABC](?:PDT)?)$", re.IGNORECASE)


def _is_format_char(ch: str) -> bool:
    return ch in _EXPLICIT_FORMAT_CHARS or unicodedata.category(ch) == "Cf"


def _is_combining_char(ch: str) -> bool:
    return unicodedata.combining(ch) != 0 or unicodedata.category(ch) in _COMBINING_CATEGORIES


def _build_utf8_byte_prefix(raw_text: str) -> list[int]:
    prefix = [0] * (len(raw_text) + 1)
    acc = 0
    for idx, ch in enumerate(raw_text):
        acc += len(ch.encode("utf-8"))
        prefix[idx + 1] = acc
    return prefix


def _classify_token(text: str) -> str:
    if _RATING_RE.match(text):
        return "ELECTRICAL_RATING"
    if _FORM_RE.match(text):
        return "CONTACT_FORM"
    if _CJK_RE.match(text):
        return "CJK_TERM"
    if text.upper().startswith(("AC", "DC")) and any(c.isdigit() for c in text):
        return "UTILIZATION_CATEGORY"
    if any(c.isalnum() for c in text):
        return "ALNUM_TERM"
    return "SYMBOL"


def _cluster_and_normalize(raw_text: str) -> tuple[str, list[tuple[int, int]], bool, int]:
    """Normalize raw text via NFKC per grapheme cluster while mapping each output char to raw span."""
    if not raw_text:
        return "", [], False, 0

    bom_stripped = raw_text.startswith("\ufeff")
    removed_cf = 0
    norm_chars: list[str] = []
    char_spans: list[tuple[int, int]] = []
    n = len(raw_text)
    i = 0

    while i < n:
        ch = raw_text[i]
        if _is_format_char(ch):
            removed_cf += 1
            i += 1
            continue

        cluster_start = i
        cluster_buf = [ch]
        i += 1
        while i < n:
            nxt = raw_text[i]
            if _is_combining_char(nxt):
                cluster_buf.append(nxt)
                i += 1
            elif _is_format_char(nxt):
                # Look ahead: only attach format char inside cluster if a combining mark immediately follows
                j = i + 1
                while j < n and _is_format_char(raw_text[j]):
                    j += 1
                if j < n and _is_combining_char(raw_text[j]):
                    removed_cf += j - i
                    i = j
                else:
                    break
            else:
                break
        cluster_end = i
        nfkc_piece = unicodedata.normalize("NFKC", "".join(cluster_buf))
        for out_ch in nfkc_piece:
            if _is_format_char(out_ch):
                removed_cf += 1
                continue
            norm_chars.append(out_ch)
            char_spans.append((cluster_start, cluster_end))

    return "".join(norm_chars), char_spans, bom_stripped, removed_cf


def _collapse_whitespace_preserving_spans(
    norm_text: str,
    char_spans: list[tuple[int, int]],
) -> tuple[str, list[tuple[int, int]]]:
    collapsed_chars: list[str] = []
    collapsed_spans: list[tuple[int, int]] = []
    in_space = True
    for ch, span in zip(norm_text, char_spans):
        if ch.isspace():
            if not in_space:
                collapsed_chars.append(" ")
                collapsed_spans.append(span)
                in_space = True
        else:
            collapsed_chars.append(ch)
            collapsed_spans.append(span)
            in_space = False
    if collapsed_chars and collapsed_chars[-1] == " ":
        collapsed_chars.pop()
        collapsed_spans.pop()
    return "".join(collapsed_chars), collapsed_spans


class ContactQueryParserService:
    """Stateless query parser maintaining exact char and UTF-8 byte offset alignment."""

    def parse(self, raw_text: str) -> ParsedQuery:
        if not isinstance(raw_text, str):
            raise QueryParseError("raw_text must be a string")

        raw_bytes = raw_text.encode("utf-8")
        byte_prefix = _build_utf8_byte_prefix(raw_text)
        raw_norm, raw_spans, bom_stripped, removed_cf = _cluster_and_normalize(raw_text)
        clean_text, clean_spans = _collapse_whitespace_preserving_spans(raw_norm, raw_spans)

        diagnostics: list[str] = []
        if not raw_text:
            diagnostics.append("EMPTY_INPUT")
        elif not clean_text:
            diagnostics.append("ONLY_FORMAT_OR_WHITESPACE")
        if bom_stripped:
            diagnostics.append("BOM_STRIPPED")
        if removed_cf > 0:
            diagnostics.append("FORMAT_CHARS_REMOVED")
        if raw_text != clean_text and clean_text:
            diagnostics.append("NFKC_NORMALIZED")

        tokens: list[AlignedToken] = []
        for idx, match in enumerate(_DOMAIN_TOKEN_RE.finditer(clean_text)):
            t_start, t_end = match.span()
            if t_start >= t_end:
                continue
            token_text = re.sub(r"\s+", "", match.group(0))
            if not token_text:
                continue
            raw_char_start = clean_spans[t_start][0]
            raw_char_end = clean_spans[t_end - 1][1]
            raw_byte_start = byte_prefix[raw_char_start]
            raw_byte_end = byte_prefix[raw_char_end]
            raw_slice = raw_text[raw_char_start:raw_char_end]
            tokens.append(
                AlignedToken(
                    text=token_text,
                    raw_slice=raw_slice,
                    kind=_classify_token(token_text),
                    char_start=raw_char_start,
                    char_end=raw_char_end,
                    byte_start=raw_byte_start,
                    byte_end=raw_byte_end,
                    index=len(tokens),
                )
            )

        return ParsedQuery(
            raw_text=raw_text,
            normalized_text=clean_text,
            raw_char_len=len(raw_text),
            raw_byte_len=len(raw_bytes),
            bom_stripped=bom_stripped,
            removed_cf_count=removed_cf,
            tokens=tuple(tokens),
            diagnostics=tuple(diagnostics),
        )

    def verify_alignment(self, parsed: ParsedQuery) -> OffsetVerifyResult:
        raw_bytes = parsed.raw_text.encode("utf-8")
        mismatches: list[str] = []
        for tok in parsed.tokens:
            char_slice = parsed.raw_text[tok.char_start:tok.char_end]
            byte_slice = raw_bytes[tok.byte_start:tok.byte_end].decode("utf-8", errors="strict")
            if char_slice != byte_slice or char_slice != tok.raw_slice:
                mismatches.append(
                    f"token[{tok.index}] '{tok.text}': char_slice={char_slice!r} byte_slice={byte_slice!r}"
                )
        return OffsetVerifyResult(
            valid=len(mismatches) == 0,
            token_count=len(parsed.tokens),
            mismatches=tuple(mismatches),
        )

    def extract_term_strings(self, raw_text: str, include_symbols: bool = False) -> list[str]:
        parsed = self.parse(raw_text)
        return [
            tok.text
            for tok in parsed.tokens
            if include_symbols or tok.kind != "SYMBOL"
        ]
