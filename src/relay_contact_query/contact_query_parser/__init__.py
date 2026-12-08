"""Public interface for contact_query_parser."""

from .contracts import AlignedToken, OffsetVerifyResult, ParsedQuery, QueryParseError
from .service import ContactQueryParserService

__all__ = [
    "AlignedToken",
    "ContactQueryParserService",
    "OffsetVerifyResult",
    "ParsedQuery",
    "QueryParseError",
]
