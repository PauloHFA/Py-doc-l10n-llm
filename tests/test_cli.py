import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from localizador_doc.cli import (
    audit_project,
    check_project,
    export_project,
    glossary,
    init_project,
    main,
    pr_project,
    review,
    run_build,
    status_project,
    translate_project,
    triage_project,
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

    def test_translates_all_supported_formats_and_uses_custom_target(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / "docs").mkdir()
            (repo / "i18n" / "pt-BR").mkdir(parents=True)
            (repo / "docs" / "page.md").write_text("# Page\n", encoding="utf-8")
            (repo / "docs" / "comp.mdx").write_text("import X from 'x';\n\n# Comp\n", encoding="utf-8")
            (repo / "docs" / "guide.rst").write_text("Guide\n=====\n\nRun ``deploy``.\n", encoding="utf-8")
            (repo / "i18n" / "pt-BR" / "code.json").write_text(
                '{"home": {"message": "Hi {name}", "description": "Greeting"}}\n',
                encoding="utf-8",
            )
            (repo / "i18n" / "pt-BR" / "messages.po").write_text(
                'msgid ""\nmsgstr ""\n\nmsgid "Hello %s"\nmsgstr ""\n',
                encoding="utf-8",
            )

            init_project(repo)
            config_path = repo / ".localizador" / "config.json"
            config = read_json(config_path, {})
            config["target"] = "translated_out"
            write_json(config_path, config)

            translate_project(repo, "demo")
            out = repo / "translated_out"
            self.assertTrue((out / "docs" / "page.md").exists())
            self.assertTrue((out / "docs" / "comp.mdx").exists())
            self.assertTrue((out / "docs" / "guide.rst").exists())
            self.assertTrue((out / "i18n" / "pt-BR" / "code.json").exists())
            self.assertTrue((out / "i18n" / "pt-BR" / "messages.po").exists())
            check_project(repo)

            # Manual review --edit also rebuilds non-Markdown formats (JSON) cleanly.
            state = read_json(repo / ".localizador" / "state.json", {})
            json_item = next(item for item in state["pending"] if item["file"] == "i18n/pt-BR/code.json")
            review(
                repo,
                approve=None,
                reject=None,
                edit_id=json_item["id"],
                edit_text="Ola __LOC_0000__",
            )
            updated_json = read_json(out / "i18n" / "pt-BR" / "code.json", {})
            self.assertEqual(updated_json["home"]["message"], "Ola {name}")
            self.assertEqual(updated_json["home"]["description"], "Greeting")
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

    @patch("localizador_doc.cli.ollama_translate")
    def test_dry_run_estimates_without_calling_provider_or_writing_output(self, mock_ollama):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / "docs").mkdir()
            (repo / "docs" / "guide.md").write_text("# Guide\n\nRead the documentation.\n", encoding="utf-8")

            init_project(repo)
            buf = io.StringIO()
            with redirect_stdout(buf):
                translate_project(repo, "ollama", dry_run=True)

            mock_ollama.assert_not_called()
            self.assertFalse((repo / ".localizador" / "output" / "docs" / "guide.md").exists())
            output = buf.getvalue()
            self.assertIn("[DRY-RUN]", output)
            self.assertIn("2 trecho(s)", output)

    @patch("localizador_doc.cli.ollama_translate")
    def test_daily_token_budget_stops_run_and_resumes_when_increased(self, mock_ollama):
        mock_ollama.side_effect = lambda text, *args, **kwargs: f"PT:{text}"
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / "docs").mkdir()
            (repo / "docs" / "guide.md").write_text(
                "First paragraph with enough words.\n\nSecond paragraph with enough words.\n",
                encoding="utf-8",
            )

            init_project(repo)
            config_path = repo / ".localizador" / "config.json"
            config = read_json(config_path, {})
            # Allow first segment, then exceed budget before second segment.
            config["daily_token_budget"] = 10
            config["cost_per_1k_input_tokens"] = 0.5
            config["cost_per_1k_output_tokens"] = 1.5
            write_json(config_path, config)

            with self.assertRaisesRegex(RuntimeError, "Limite diario de tokens excedido"):
                translate_project(repo, "ollama")

            self.assertEqual(mock_ollama.call_count, 1)
            state_mid = read_json(repo / ".localizador" / "state.json", {})
            self.assertIn("docs/guide.md", state_mid["in_progress"])
            self.assertGreater(state_mid["metrics"]["total_tokens"], 0)
            self.assertGreater(state_mid["metrics"]["estimated_cost"], 0.0)

            # Raise budget and resume: only the second segment should be translated.
            config["daily_token_budget"] = 10000
            write_json(config_path, config)
            mock_ollama.reset_mock()
            translate_project(repo, "ollama")
            self.assertEqual(mock_ollama.call_count, 1)
            self.assertIn("Second paragraph", mock_ollama.call_args.args[0])

    def test_glossary_extract_add_approve_and_enforcement(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / "docs").mkdir()
            (repo / "docs" / "a.md").write_text(
                "# Webhook\n\nConfigure webhook and webhook retries.\n",
                encoding="utf-8",
            )
            init_project(repo)
            glossary(repo, extract=True, add_terms=["retry=nova tentativa"], min_count=2)

            glossary_map = read_json(repo / ".localizador" / "glossary.json", {})
            self.assertIn("webhook", glossary_map)
            self.assertEqual(glossary_map["retry"], "nova tentativa")

            with self.assertRaisesRegex(RuntimeError, "Glossario nao aprovado"):
                translate_project(repo, "demo", require_approved_glossary=True)

            glossary(repo, approve=True)
            translate_project(repo, "demo", require_approved_glossary=True)

    @patch("localizador_doc.cli.ollama_translate")
    def test_review_edit_and_retranslate_update_output_and_memory(self, mock_ollama):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / "docs").mkdir()
            (repo / "docs" / "page.md").write_text(
                "# Title\n\nRead the documentation.\n",
                encoding="utf-8",
            )
            init_project(repo)
            mock_ollama.side_effect = ["# Titulo", "Leia o guia."]
            translate_project(repo, "ollama")

            # Strict glossary check should fail because "documentacao" is missing.
            with self.assertRaises(SystemExit):
                check_project(repo, strict_glossary=True)

            state = read_json(repo / ".localizador" / "state.json", {})
            body_item = next(item for item in state["pending"] if item["source"] == "Read the documentation.")

            # Reject and retranslate via provider.
            review(repo, approve=None, reject=body_item["id"])
            mock_ollama.reset_mock()
            mock_ollama.side_effect = ["Leia a documentacao oficial."]
            review(repo, approve=None, reject=None, retranslate=True, provider="ollama")
            self.assertEqual(mock_ollama.call_count, 1)

            output_path = repo / ".localizador" / "output" / "docs" / "page.md"
            self.assertIn("Leia a documentacao oficial.", output_path.read_text(encoding="utf-8"))
            check_project(repo, strict_glossary=True)

            # Manual edit updates output file and promotes to translation_memory.
            review(
                repo,
                approve=None,
                reject=None,
                edit_id=body_item["id"],
                edit_text="Leia a documentacao completa.",
            )
            self.assertIn("Leia a documentacao completa.", output_path.read_text(encoding="utf-8"))
            memory = read_json(repo / ".localizador" / "translation_memory.json", {})
            self.assertEqual(memory["Read the documentation."], "Leia a documentacao completa.")

    def test_build_command_check_with_build_and_status_cli(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / "docs").mkdir()
            (repo / "docs" / "guide.md").write_text("# Guide\n\nSimple text.\n", encoding="utf-8")
            init_project(repo)
            translate_project(repo, "demo")

            config_path = repo / ".localizador" / "config.json"
            config = read_json(config_path, {})
            config["build_command"] = f'"{sys.executable}" -c "print(\'build ok\')"'
            write_json(config_path, config)

            self.assertEqual(main(["build", str(repo)]), 0)
            check_project(repo, with_build=True)

            buf = io.StringIO()
            with redirect_stdout(buf):
                status_project(repo)
            status_text = buf.getvalue()
            self.assertIn("Inventario: 1 arquivo(s)", status_text)
            self.assertIn("ultimo=OK", status_text)

            # Failing build returns RuntimeError
            with self.assertRaisesRegex(RuntimeError, "Build falhou"):
                run_build(repo, command=f'"{sys.executable}" -c "import sys; sys.exit(2)"')

    @patch("localizador_doc.reviewer.chat_complete")
    @patch("localizador_doc.cli.ollama_translate")
    def test_audit_backtranslate_style_apply_pr_and_triage_workflow(self, mock_ollama, mock_chat):
        from localizador_doc.provider import TranslationResult
        import json as _json

        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / "docs").mkdir()
            (repo / "LICENSE").write_text("MIT License\n", encoding="utf-8")
            (repo / "docs" / "intro.md").write_text("Read the documentation.\n", encoding="utf-8")

            # Triage works even before init.
            report = triage_project(repo)
            self.assertEqual(report["license_detected"], "MIT")
            self.assertEqual(report["recommended_first_file"], "docs/intro.md")

            init_project(repo)
            mock_ollama.return_value = "Tu podes ler a documentacao."
            translate_project(repo, "ollama")

            # Audit + backtranslate + style + apply
            mock_chat.side_effect = [
                TranslationResult(
                    text=_json.dumps({
                        "ok": False,
                        "score": 3,
                        "issues": ["Usa 'tu'"],
                        "suggestion": "Voce pode ler a documentacao.",
                    }),
                    prompt_tokens=40,
                    completion_tokens=20,
                    total_tokens=60,
                ),
                TranslationResult(
                    text="You can read the documentation.",
                    prompt_tokens=20,
                    completion_tokens=10,
                    total_tokens=30,
                ),
                TranslationResult(
                    text="Leia a documentacao.",
                    prompt_tokens=30,
                    completion_tokens=10,
                    total_tokens=40,
                ),
            ]
            audit_project(
                repo,
                provider="ollama",
                model="reviewer:latest",
                backtranslate=True,
                style=True,
                apply=True,
            )

            output_path = repo / ".localizador" / "output" / "docs" / "intro.md"
            self.assertEqual(output_path.read_text(encoding="utf-8"), "Leia a documentacao.\n")
            state = read_json(repo / ".localizador" / "state.json", {})
            self.assertEqual(state["pending"][0]["audit"]["backtranslation"], "You can read the documentation.")

            # Generate PR description to file via CLI
            pr_file = repo / "PR_BODY.md"
            self.assertEqual(main(["pr", str(repo), "--output", str(pr_file)]), 0)
            pr_content = pr_file.read_text(encoding="utf-8")
            self.assertIn("docs/intro.md", pr_content)
            self.assertIn("apoio de IA", pr_content)
            self.assertIn("1 trecho(s) auditado(s)", pr_content)

    @patch("localizador_doc.cli.ollama_translate")
    def test_glossary_learn_and_export_approved_only_workflow(self, mock_ollama):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / "docs").mkdir()
            (repo / "i18n" / "pt-BR" / "docs").mkdir(parents=True)
            (repo / "docs" / "existing.md").write_text(
                "# Webhook\n\nConfigure your webhook.\n\nMonitor the webhook.\n",
                encoding="utf-8",
            )
            (repo / "i18n" / "pt-BR" / "docs" / "existing.md").write_text(
                "# Webhook\n\nConfigure seu webhook.\n\nMonitore o webhook.\n",
                encoding="utf-8",
            )
            (repo / "docs" / "new.md").write_text(
                "# New Page\n\nConfigure your webhook.\n",
                encoding="utf-8",
            )

            init_project(repo)
            glossary(repo, learn=True)
            glossary_map = read_json(repo / ".localizador" / "glossary.json", {})
            memory = read_json(repo / ".localizador" / "translation_memory.json", {})
            self.assertIn("webhook", glossary_map)
            self.assertEqual(memory["Configure your webhook."], "Configure seu webhook.")

            # Translating docs/new.md should reuse the learned translation for "Configure your webhook."!
            mock_ollama.return_value = "# Nova Pagina"
            translate_project(repo, "ollama", files=["docs/new.md"])
            self.assertEqual(mock_ollama.call_count, 1)

            # Export refuses repo root directly
            with self.assertRaisesRegex(RuntimeError, "raiz do repositorio"):
                export_project(repo, repo)

            # Export skips unapproved files by default
            dest = repo / "i18n" / "pt-BR-out"
            res_pending = export_project(repo, dest, files=["docs/new.md"])
            self.assertEqual(res_pending["exported"], [])
            self.assertEqual(len(res_pending["skipped"]), 1)

            # Dry-run with --include-pending does not write
            res_dry = export_project(repo, dest, files=["docs/new.md"], include_pending=True, dry_run=True)
            self.assertEqual(res_dry["exported"], ["docs/new.md"])
            self.assertFalse((dest / "docs" / "new.md").exists())

            # Approve remaining pending segment -> export succeeds via CLI
            state = read_json(repo / ".localizador" / "state.json", {})
            pending_id = next(
                item["id"] for item in state["pending"] if item["file"] == "docs/new.md" and item["status"] == "pending"
            )
            review(repo, approve=pending_id, reject=None)
            self.assertEqual(main(["export", str(repo), "--dest", str(dest), "--file", "docs/new.md"]), 0)
            exported_text = (dest / "docs" / "new.md").read_text(encoding="utf-8")
            self.assertIn("# Nova Pagina", exported_text)
            self.assertIn("Configure seu webhook.", exported_text)


if __name__ == "__main__":
    unittest.main()
