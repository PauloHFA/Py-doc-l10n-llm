import json
import os
import unittest
import urllib.error
from unittest.mock import MagicMock, patch

from localizador_doc.provider import (
    api_translate,
    api_translate_detailed,
    chat_complete,
    demo_translate,
    ollama_translate,
    ollama_translate_detailed,
    re_replace,
)


class ProviderTests(unittest.TestCase):
    def test_demo_translate_preserves_markdown_prefix_and_word_boundaries(self):
        glossary = {"build": "build", "issue": "problema", "documentation": "documentacao"}
        self.assertEqual(
            demo_translate("# Open the documentation", glossary),
            "# [pt-BR] Open the documentacao",
        )
        # Should not replace "issue" inside "reissued" nor alter placeholders.
        replaced = re_replace("Reissued __LOC_0000__ issue.", "issue", "problema")
        self.assertEqual(replaced, "Reissued __LOC_0000__ problema.")

    @patch("localizador_doc.provider.urllib.request.urlopen")
    def test_posts_to_local_ollama_and_returns_translation(self, urlopen):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps({
            "message": {"content": "Abra a documentacao."}
        }).encode("utf-8")
        urlopen.return_value = response

        result = ollama_translate(
            "Open the documentation.",
            {"documentation": "documentacao"},
            title="guide.md",
            model="gemma4:12b",
            previous_chunk="# Guide",
            next_chunk="Next step.",
        )

        request = urlopen.call_args.args[0]
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(request.full_url, "http://127.0.0.1:11434/api/chat")
        self.assertEqual(payload["model"], "gemma4:12b")
        self.assertFalse(payload["think"])
        self.assertEqual(payload["options"]["num_ctx"], 4096)
        prompt = payload["messages"][0]["content"]
        self.assertIn("documentation: documentacao", prompt)
        self.assertIn("# Guide", prompt)
        self.assertIn("Next step.", prompt)
        self.assertEqual(result, "Abra a documentacao.")

    @patch.dict(os.environ, {"OLLAMA_HOST": "localhost:11435"}, clear=False)
    @patch("localizador_doc.provider.urllib.request.urlopen")
    def test_ollama_respects_ollama_host_env(self, urlopen):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps({
            "message": {"content": "Ola"}
        }).encode("utf-8")
        urlopen.return_value = response

        ollama_translate("Hello", {})
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "http://localhost:11435/api/chat")

    @patch("localizador_doc.provider.urllib.request.urlopen")
    def test_reports_empty_local_model_response(self, urlopen):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps({
            "message": {"content": ""}
        }).encode("utf-8")
        urlopen.return_value = response

        with self.assertRaisesRegex(RuntimeError, "traducao vazia"):
            ollama_translate("Hello", {})

    @patch.dict(
        os.environ,
        {
            "LOCALIZADOR_API_BASE": "https://api.example.com/v1",
            "LOCALIZADOR_API_KEY": "secret-key",
            "LOCALIZADOR_MODEL": "env-model",
        },
        clear=False,
    )
    @patch("localizador_doc.provider.time.sleep")
    @patch("localizador_doc.provider.urllib.request.urlopen")
    def test_api_translate_retries_on_503_and_allows_model_override(self, urlopen, _sleep):
        success = MagicMock()
        success.__enter__.return_value.read.return_value = json.dumps({
            "choices": [{"message": {"content": "Traduzido."}}]
        }).encode("utf-8")
        http_503 = urllib.error.HTTPError(
            "https://api.example.com/v1/chat/completions", 503, "Unavailable", {}, None
        )
        urlopen.side_effect = [http_503, success]

        result = api_translate(
            "Translated.",
            {"build": "build"},
            title="Intro",
            model="cli-model",
            previous_chunk="Before",
        )

        self.assertEqual(result, "Traduzido.")
        self.assertEqual(urlopen.call_count, 2)
        request = urlopen.call_args.args[0]
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["model"], "cli-model")
        self.assertIn("Before", payload["messages"][0]["content"])

    @patch("localizador_doc.provider.time.sleep")
    @patch("localizador_doc.provider.urllib.request.urlopen")
    def test_ollama_retries_on_urlerror_timeout(self, urlopen, _sleep):
        success = MagicMock()
        success.__enter__.return_value.read.return_value = json.dumps({
            "message": {"content": "Ola mundo."}
        }).encode("utf-8")
        urlopen.side_effect = [urllib.error.URLError(TimeoutError("timed out")), success]

        result = ollama_translate("Hello world.", {})
        self.assertEqual(result, "Ola mundo.")
        self.assertEqual(urlopen.call_count, 2)

    @patch.dict(
        os.environ,
        {"LOCALIZADOR_API_BASE": "", "LOCALIZADOR_API_KEY": "", "LOCALIZADOR_MODEL": ""},
        clear=False,
    )
    def test_api_translate_requires_configuration(self):
        with self.assertRaisesRegex(RuntimeError, "LOCALIZADOR_API_BASE"):
            api_translate("Hello", {})

    @patch.dict(
        os.environ,
        {
            "LOCALIZADOR_API_BASE": "https://api.example.com/v1",
            "LOCALIZADOR_API_KEY": "secret-key",
            "LOCALIZADOR_MODEL": "env-model",
        },
        clear=False,
    )
    @patch("localizador_doc.provider.urllib.request.urlopen")
    def test_api_translate_detailed_reads_usage_tokens(self, urlopen):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps({
            "choices": [{"message": {"content": "Ola mundo."}}],
            "usage": {"prompt_tokens": 120, "completion_tokens": 15, "total_tokens": 135},
        }).encode("utf-8")
        urlopen.return_value = response

        result = api_translate_detailed("Hello world.", {})
        self.assertEqual(result.text, "Ola mundo.")
        self.assertEqual(result.prompt_tokens, 120)
        self.assertEqual(result.completion_tokens, 15)
        self.assertEqual(result.total_tokens, 135)

    @patch("localizador_doc.provider.urllib.request.urlopen")
    def test_ollama_translate_detailed_reads_eval_counts(self, urlopen):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps({
            "message": {"content": "Ola mundo."},
            "prompt_eval_count": 90,
            "eval_count": 12,
        }).encode("utf-8")
        urlopen.return_value = response

        result = ollama_translate_detailed("Hello world.", {})
        self.assertEqual(result.text, "Ola mundo.")
        self.assertEqual(result.prompt_tokens, 90)
        self.assertEqual(result.completion_tokens, 12)
        self.assertEqual(result.total_tokens, 102)

    @patch.dict(
        os.environ,
        {
            "LOCALIZADOR_API_BASE": "https://api.example.com/v1",
            "LOCALIZADOR_API_KEY": "secret",
            "LOCALIZADOR_MODEL": "api-reviewer",
        },
        clear=False,
    )
    @patch("localizador_doc.provider.urllib.request.urlopen")
    def test_chat_complete_supports_api_and_ollama(self, urlopen):
        api_resp = MagicMock()
        api_resp.__enter__.return_value.read.return_value = json.dumps({
            "choices": [{"message": {"content": '{"ok": true}'}}],
            "usage": {"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60},
        }).encode("utf-8")
        ollama_resp = MagicMock()
        ollama_resp.__enter__.return_value.read.return_value = json.dumps({
            "message": {"content": "Backtranslated text."},
            "prompt_eval_count": 30,
            "eval_count": 8,
        }).encode("utf-8")
        urlopen.side_effect = [api_resp, ollama_resp]

        r1 = chat_complete("Audit this", provider="api")
        self.assertEqual(r1.text, '{"ok": true}')
        self.assertEqual(r1.total_tokens, 60)

        r2 = chat_complete("Backtranslate this", provider="ollama", model="gemma4:12b")
        self.assertEqual(r2.text, "Backtranslated text.")
        self.assertEqual(r2.total_tokens, 38)


if __name__ == "__main__":
    unittest.main()
