import json
import unittest
from unittest.mock import patch

from localizador_doc.provider import TranslationResult
from localizador_doc.reviewer import (
    audit_segment,
    backtranslate_segment,
    check_ptbr_style,
    polish_style_segment,
)


class ReviewerTests(unittest.TestCase):
    def test_check_ptbr_style_flags_tu_and_meta_chatter_without_false_positive_on_estas(self):
        self.assertEqual(check_ptbr_style("Voce pode consultar estas paginas."), [])
        tu_issues = check_ptbr_style("Tu podes configurar o teu ambiente __LOC_0000__.")
        self.assertTrue(any("voce" in issue for issue in tu_issues))

        chatter_issues = check_ptbr_style("Aqui esta a traducao:\nOla mundo.")
        self.assertTrue(any("preambulo" in issue for issue in chatter_issues))

    def test_audit_segment_demo_mode_runs_deterministic_checks(self):
        result = audit_segment(
            "Open the documentation __LOC_0000__.",
            "Tu podes abrir o guia.",
            {"documentation": "documentacao"},
            provider="demo",
        )
        self.assertFalse(result.ok)
        self.assertTrue(any("placeholder ausente" in issue for issue in result.issues))
        self.assertTrue(any("documentation" in issue for issue in result.issues))
        self.assertTrue(any("voce" in issue for issue in result.issues))

    @patch("localizador_doc.reviewer.chat_complete")
    def test_audit_segment_parses_fenced_json_and_validates_suggestion_placeholders(self, mock_chat):
        mock_chat.return_value = TranslationResult(
            text="```json\n"
            + json.dumps({
                "ok": False,
                "score": 3,
                "issues": ["Traducao muito literal"],
                "suggestion": "Execute __LOC_0000__ com seguranca.",
            })
            + "\n```",
            prompt_tokens=80,
            completion_tokens=30,
            total_tokens=110,
        )
        result = audit_segment(
            "Run __LOC_0000__ safely.",
            "Corra __LOC_0000__ com seguranca.",
            {},
            provider="ollama",
            model="reviewer-model",
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.score, 3)
        self.assertEqual(result.suggestion, "Execute __LOC_0000__ com seguranca.")
        self.assertEqual(result.usage.total_tokens, 110)

        # If AI suggestion drops a placeholder, suggestion must be discarded safely.
        mock_chat.return_value = TranslationResult(
            text=json.dumps({
                "ok": False,
                "score": 2,
                "issues": ["Falha"],
                "suggestion": "Execute sem placeholder.",
            }),
            prompt_tokens=50,
            completion_tokens=20,
            total_tokens=70,
        )
        result_bad = audit_segment("Run __LOC_0000__ safely.", "Execute __LOC_0000__.", {}, provider="ollama")
        self.assertIsNone(result_bad.suggestion)

    @patch("localizador_doc.reviewer.chat_complete")
    def test_backtranslate_and_style_polish(self, mock_chat):
        mock_chat.side_effect = [
            TranslationResult(text="Run __LOC_0000__ safely.", prompt_tokens=30, completion_tokens=10, total_tokens=40),
            TranslationResult(text="Execute __LOC_0000__ com seguranca.", prompt_tokens=40, completion_tokens=12, total_tokens=52),
        ]
        bt = backtranslate_segment("Execute __LOC_0000__ com seguranca.", provider="ollama")
        self.assertEqual(bt.text, "Run __LOC_0000__ safely.")
        styled = polish_style_segment(
            "Run __LOC_0000__ safely.",
            "Tu executas __LOC_0000__ com seguranca.",
            {},
            provider="ollama",
        )
        self.assertEqual(styled.text, "Execute __LOC_0000__ com seguranca.")


if __name__ == "__main__":
    unittest.main()
