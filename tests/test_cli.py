import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from localizador_doc.cli import (
    check_project,
    init_project,
    review,
    translate_project,
)
from localizador_doc.storage import read_json, write_json


class CliTests(unittest.TestCase):
    def test_demo_translation_keeps_original_unchanged_and_generates_output(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / "docs").mkdir()
            source = repo / "docs" / "guide.md"
            original_text = "# Guide\n\nUse `deploy`.\n\n[Docs](https://example.com)\n"
            source.write_text(original_text, encoding="utf-8")

            init_project(repo)
            translate_project(repo, "demo")
            check_project(repo)

            target = repo / ".localizador" / "output" / "docs" / "guide.md"
            self.assertTrue(target.exists())
            self.assertEqual(source.read_text(encoding="utf-8"), original_text)
            translated = target.read_text(encoding="utf-8")
            self.assertIn("# [pt-BR] Guide", translated)
            self.assertIn("`deploy`", translated)
            self.assertIn("https://example.com", translated)

            # Demo runs must never pollute translation_memory.json
            memory = read_json(repo / ".localizador" / "translation_memory.json", {})
            self.assertEqual(memory, {})

    def test_init_ignores_non_doc_directories_and_generic_json_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / "docs").mkdir()
            (repo / "node_modules" / "pkg").mkdir(parents=True)
            (repo / ".git").mkdir()
            (repo / "i18n" / "pt-BR").mkdir(parents=True)

            (repo / "docs" / "intro.md").write_text("# Intro\n", encoding="utf-8")
            (repo / "package.json").write_text('{"name": "app"}\n', encoding="utf-8")
            (repo / "node_modules" / "pkg" / "README.md").write_text("# Ignored\n", encoding="utf-8")
            (repo / ".git" / "notes.md").write_text("# Ignored\n", encoding="utf-8")
            (repo / "i18n" / "pt-BR" / "code.json").write_text('{"k": {"message": "Hi"}}\n', encoding="utf-8")

            init_project(repo)
            inventory = read_json(repo / ".localizador" / "inventory.json", {})
            self.assertEqual(inventory["Markdown"], ["docs/intro.md"])
            self.assertEqual(inventory["JSON"], ["i18n/pt-BR/code.json"])

            # Customize glossary and re-run init without --force: must keep custom glossary.
            glossary_path = repo / ".localizador" / "glossary.json"
            write_json(glossary_path, {"custom": "personalizado"})
            init_project(repo)
            self.assertEqual(read_json(glossary_path, {}), {"custom": "personalizado"})

    @patch("localizador_doc.cli.ollama_translate")
    def test_approved_review_promotes_to_memory_and_reuses_on_next_file(self, mock_ollama):
        mock_ollama.side_effect = lambda text, *args, **kwargs: f"PT:{text}"
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / "docs").mkdir()
            (repo / "docs" / "a.md").write_text("# Title\n\nShared paragraph.\n", encoding="utf-8")
            (repo / "docs" / "b.md").write_text("# Other\n\nShared paragraph.\n", encoding="utf-8")

            init_project(repo)
            translate_project(repo, "ollama", files=["docs/a.md"])

            # Before approval, translation_memory must still be empty.
            memory_path = repo / ".localizador" / "translation_memory.json"
            self.assertEqual(read_json(memory_path, {}), {})

            state = read_json(repo / ".localizador" / "state.json", {})
            shared_item = next(
                item for item in state["pending"] if item["source"] == "Shared paragraph."
            )
            review(repo, approve=shared_item["id"], reject=None)
            self.assertEqual(
                read_json(memory_path, {}),
                {"Shared paragraph.": "PT:Shared paragraph."},
            )

            # Translating docs/b.md should reuse approved memory for the shared paragraph.
            mock_ollama.reset_mock()
            translate_project(repo, "ollama", files=["docs/b.md"])
            called_texts = [call.args[0] for call in mock_ollama.call_args_list]
            self.assertEqual(called_texts, ["# Other"])

            # Rejecting removes it from memory.
            review(repo, approve=None, reject=shared_item["id"])
            self.assertEqual(read_json(memory_path, {}), {})

    @patch("localizador_doc.cli.ollama_translate")
    def test_resumes_mid_file_after_provider_failure_and_skips_code_blocks(self, mock_ollama):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / "docs").mkdir()
            source = repo / "docs" / "guide.md"
            content = (
                "---\r\n"
                "title: My Guide\r\n"
                "---\r\n"
                "\r\n"
                "First paragraph.\r\n"
                "\r\n"
                "```python\r\n"
                "print('ok')\r\n"
                "```\r\n"
                "\r\n"
                "Second paragraph.\r\n"
            )
            with source.open("w", encoding="utf-8", newline="") as handle:
                handle.write(content)

            init_project(repo)

            # First attempt translates first paragraph, fails on second.
            mock_ollama.side_effect = ["Primeiro paragrafo.", RuntimeError("timeout")]
            with self.assertRaises(RuntimeError):
                translate_project(repo, "ollama")

            # Verify progress was persisted.
            state_mid = read_json(repo / ".localizador" / "state.json", {})
            self.assertIn("docs/guide.md", state_mid["in_progress"])

            # Retry should ONLY call provider for the second paragraph, not front matter, code, or first paragraph.
            mock_ollama.reset_mock()
            mock_ollama.side_effect = ["Segundo paragrafo."]
            translate_project(repo, "ollama")

            self.assertEqual(mock_ollama.call_count, 1)
            self.assertEqual(mock_ollama.call_args.args[0], "Second paragraph.")
            self.assertEqual(mock_ollama.call_args.kwargs["title"], "My Guide")
            self.assertEqual(mock_ollama.call_args.kwargs["previous_chunk"], "First paragraph.")

            # Output preserves exact CRLF line endings and untouched front matter / code.
            target = repo / ".localizador" / "output" / "docs" / "guide.md"
            with target.open("r", encoding="utf-8", newline="") as handle:
                output = handle.read()
            self.assertIn("---\r\ntitle: My Guide\r\n---\r\n", output)
            self.assertIn("Primeiro paragrafo.\r\n\r\n```python\r\nprint('ok')\r\n```\r\n\r\nSegundo paragrafo.\r\n", output)
            check_project(repo)

    @patch("localizador_doc.cli.ollama_translate")
    def test_records_structured_errors_and_replaces_stale_pending_on_retranslate(self, mock_ollama):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / "docs").mkdir()
            source = repo / "docs" / "doc.md"
            source.write_text("Use `deploy` now.\n", encoding="utf-8")

            init_project(repo)
            # Simulate model dropping placeholder
            mock_ollama.return_value = "Use implantacao agora."
            translate_project(repo, "ollama")

            state = read_json(repo / ".localizador" / "state.json", {})
            self.assertGreaterEqual(len(state["errors"]), 1)
            self.assertEqual(state["errors"][0]["file"], "docs/doc.md")
            with self.assertRaises(SystemExit):
                check_project(repo)

            # Fix source and translate cleanly: old pending and errors must be replaced, not duplicated.
            source.write_text("Use `deploy` safely.\n", encoding="utf-8")
            mock_ollama.return_value = "Use __LOC_0000__ com seguranca."
            translate_project(repo, "ollama")

            state = read_json(repo / ".localizador" / "state.json", {})
            self.assertEqual(len(state["pending"]), 1)
            self.assertEqual(state["errors"], [])
            check_project(repo)

    def test_skips_non_markdown_formats_without_corrupting_and_uses_custom_target(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / "docs").mkdir()
            (repo / "i18n" / "pt-BR").mkdir(parents=True)
            (repo / "docs" / "page.md").write_text("# Page\n", encoding="utf-8")
            (repo / "i18n" / "pt-BR" / "code.json").write_text('{"a": {"message": "Hi"}}\n', encoding="utf-8")

            init_project(repo)
            config_path = repo / ".localizador" / "config.json"
            config = read_json(config_path, {})
            config["target"] = "translated_out"
            write_json(config_path, config)

            translate_project(repo, "demo")
            self.assertTrue((repo / "translated_out" / "docs" / "page.md").exists())
            self.assertFalse((repo / "translated_out" / "i18n" / "pt-BR" / "code.json").exists())
            check_project(repo)

    @patch("localizador_doc.cli.ollama_translate")
    def test_demo_run_does_not_block_real_translation_and_supports_dot_paths(self, mock_ollama):
        mock_ollama.side_effect = lambda text, *args, **kwargs: f"REAL:{text}"
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / ".github").mkdir()
            doc = repo / ".github" / "CONTRIBUTING.md"
            doc.write_text("# Contributing\n\nSend a PR.\n", encoding="utf-8")

            init_project(repo)
            translate_project(repo, "demo", files=[".github/CONTRIBUTING.md"])
            target = repo / ".localizador" / "output" / ".github" / "CONTRIBUTING.md"
            self.assertIn("[pt-BR]", target.read_text(encoding="utf-8"))

            # Switching from demo to ollama must re-translate the same file.
            translate_project(repo, "ollama", files=[".github/CONTRIBUTING.md"])
            self.assertIn("REAL:# Contributing", target.read_text(encoding="utf-8"))
            self.assertNotIn("[pt-BR]", target.read_text(encoding="utf-8"))

    def test_commands_require_init_first(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            with self.assertRaisesRegex(RuntimeError, "localizador init"):
                translate_project(repo, "demo")
            with self.assertRaisesRegex(RuntimeError, "localizador init"):
                review(repo, approve=None, reject=None)
            with self.assertRaisesRegex(RuntimeError, "localizador init"):
                check_project(repo)


if __name__ == "__main__":
    unittest.main()
