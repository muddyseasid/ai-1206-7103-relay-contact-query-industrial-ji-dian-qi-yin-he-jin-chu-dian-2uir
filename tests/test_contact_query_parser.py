"""Unit tests for contact_query_parser."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from relay_contact_query.contact_query_parser import (  # noqa: E402
    ContactQueryParserService,
    QueryParseError,
)


class TestContactQueryParser(unittest.TestCase):
    def setUp(self) -> None:
        self.parser = ContactQueryParserService()

    def test_mixed_cjk_fullwidth_zero_width_offsets(self) -> None:
        raw = "\ufeffＡｇ\u200bＮｉ１０\u200c　１ＮＯ１ＮＣ　24VDC 15A 感性直流"
        parsed = self.parser.parse(raw)
        self.assertTrue(parsed.bom_stripped)
        self.assertGreaterEqual(parsed.removed_cf_count, 3)
        self.assertEqual(parsed.normalized_text, "AgNi10 1NO1NC 24VDC 15A 感性直流")
        verify = self.parser.verify_alignment(parsed)
        self.assertTrue(verify.valid, msg=str(verify.mismatches))
        raw_bytes = raw.encode("utf-8")
        for tok in parsed.tokens:
            self.assertEqual(raw[tok.char_start:tok.char_end], tok.raw_slice)
            self.assertEqual(
                raw_bytes[tok.byte_start:tok.byte_end].decode("utf-8"),
                tok.raw_slice,
            )

    def test_combining_marks_and_emoji_preserve_exact_spans(self) -> None:
        raw = "⚡纯银\u200d 10A A\u030ag 直流电机"
        parsed = self.parser.parse(raw)
        verify = self.parser.verify_alignment(parsed)
        self.assertTrue(verify.valid, msg=str(verify.mismatches))
        token_texts = [t.text for t in parsed.tokens]
        self.assertIn("纯银", token_texts)
        self.assertIn("10A", token_texts)
        self.assertIn("直流电机", token_texts)
        silver_tok = next(t for t in parsed.tokens if t.text == "纯银")
        self.assertEqual(raw[silver_tok.char_start:silver_tok.char_end], "纯银")

    def test_nfkc_compatibility_expansion_alignment(self) -> None:
        raw = "银氧化锡 ㎏ 30Ａ 220Ｖ"
        parsed = self.parser.parse(raw)
        verify = self.parser.verify_alignment(parsed)
        self.assertTrue(verify.valid)
        texts = [t.text for t in parsed.tokens]
        self.assertEqual(texts, ["银氧化锡", "kg", "30A", "220V"])
        kg_tok = parsed.tokens[1]
        self.assertEqual(raw[kg_tok.char_start:kg_tok.char_end], "㎏")

    def test_empty_and_format_only_inputs_emit_diagnostics(self) -> None:
        empty = self.parser.parse("")
        self.assertEqual(empty.tokens, ())
        self.assertIn("EMPTY_INPUT", empty.diagnostics)

        only_cf = self.parser.parse("\ufeff\u200b\u200c\u2060   ")
        self.assertEqual(only_cf.normalized_text, "")
        self.assertEqual(only_cf.tokens, ())
        self.assertIn("ONLY_FORMAT_OR_WHITESPACE", only_cf.diagnostics)

    def test_non_string_input_raises_parse_error(self) -> None:
        with self.assertRaises(QueryParseError):
            self.parser.parse(12345)  # type: ignore[arg-type]

    def test_token_classification_and_extract_terms(self) -> None:
        terms = self.parser.extract_term_strings("⚡ AgSnO2 1NO1NC 30A 24VDC DC-13")
        self.assertNotIn("⚡", terms)
        self.assertEqual(terms, ["AgSnO2", "1NO1NC", "30A", "24VDC", "DC-13"])

    def test_utf8_byte_offsets_strictly_monotonic(self) -> None:
        raw = "耐弧钨银 50A 220VDC 电磁阀感性"
        parsed = self.parser.parse(raw)
        prev_byte_end = 0
        for tok in parsed.tokens:
            self.assertGreaterEqual(tok.byte_start, prev_byte_end)
            self.assertGreater(tok.byte_end, tok.byte_start)
            prev_byte_end = tok.byte_end
