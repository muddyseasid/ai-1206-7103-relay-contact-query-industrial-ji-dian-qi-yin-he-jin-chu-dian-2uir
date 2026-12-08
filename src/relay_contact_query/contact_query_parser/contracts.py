"""Data contracts for industrial relay contact query parsing and dual-offset alignment."""

from dataclasses import dataclass, field


class QueryParseError(ValueError):
    """Raised when a query cannot be parsed due to invalid input type."""


@dataclass(frozen=True)
class AlignedToken:
    """Normalized token with exact character and UTF-8 byte offsets into raw text."""

    text: str
    raw_slice: str
    kind: str
    char_start: int
    char_end: int
    byte_start: int
    byte_end: int
    index: int

    def to_dict(self) -> dict[str, object]:
        return {
            "text": self.text,
            "raw_slice": self.raw_slice,
            "kind": self.kind,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "byte_start": self.byte_start,
            "byte_end": self.byte_end,
            "index": self.index,
        }


@dataclass(frozen=True)
class OffsetVerifyResult:
    """Result of verifying char/UTF-8 byte offset alignment across all tokens."""

    valid: bool
    token_count: int
    mismatches: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "valid": self.valid,
            "token_count": self.token_count,
            "mismatches": list(self.mismatches),
        }


@dataclass(frozen=True)
class ParsedQuery:
    """Normalized query representation preserving exact raw slice offsets."""

    raw_text: str
    normalized_text: str
    raw_char_len: int
    raw_byte_len: int
    bom_stripped: bool
    removed_cf_count: int
    tokens: tuple[AlignedToken, ...] = ()
    diagnostics: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, object]:
        return {
            "raw_text": self.raw_text,
            "normalized_text": self.normalized_text,
            "raw_char_len": self.raw_char_len,
            "raw_byte_len": self.raw_byte_len,
            "bom_stripped": self.bom_stripped,
            "removed_cf_count": self.removed_cf_count,
            "tokens": [tok.to_dict() for tok in self.tokens],
            "diagnostics": list(self.diagnostics),
        }
