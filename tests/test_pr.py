import tempfile
import unittest
from pathlib import Path

from localizador_doc.cli import collect_inventory
from localizador_doc.pr import (
    format_triage_report,
    generate_pr_description,
    triage_repository,
)


class PrAndTriageTests(unittest.TestCase):
    def test_triage_detects_i18n_license_ai_policy_and_smallest_doc(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / "i18n" / "pt-BR").mkdir(parents=True)
            (repo / "docs").mkdir()
            (repo / "mkdocs.yml").write_text("site_name: Demo\n", encoding="utf-8")
            (repo / "LICENSE").write_text("MIT License\nPermission is hereby granted, free of charge", encoding="utf-8")
            (repo / "CONTRIBUTING.md").write_text(
                "# Contributing\nPlease disclose AI-generated translations.\n",
                encoding="utf-8",
            )
            (repo / "docs" / "short.md").write_text("# Short\n", encoding="utf-8")
            (repo / "docs" / "long.md").write_text("# Long\n\n" + ("word " * 100), encoding="utf-8")

            inventory = collect_inventory(repo)
            report = triage_repository(repo, inventory)
            self.assertEqual(report["license_detected"], "MIT")
            self.assertTrue(any("MkDocs" in sig for sig in report["i18n_signals"]))
            self.assertTrue(any("i18n/" in sig for sig in report["i18n_signals"]))
            self.assertEqual(len(report["ai_policy_mentions"]), 1)
            self.assertEqual(report["recommended_first_file"], "docs/short.md")

            text = format_triage_report(report)
            self.assertIn("MIT", text)
            self.assertIn("docs/short.md", text)
            self.assertIn("AVISO - Mencoes a politica de IA", text)

    def test_generate_pr_description_contains_disclosure_glossary_and_checklist(self):
        repo = Path("C:/tmp/awesome-docs")
        state = {
            "processed": {"docs/intro.md": "abc"},
            "processed_providers": {"docs/intro.md": "ollama"},
            "pending": [
                {
                    "id": "111111111111",
                    "file": "docs/intro.md",
                    "source": "Hello",
                    "target": "Ola",
                    "status": "approved",
                    "provider": "ollama",
                    "glossary_warnings": [],
                    "audit": {"ok": True, "score": 5},
                }
            ],
            "errors": [],
            "metrics": {"total_tokens": 250},
            "last_build": {"command": "mkdocs build", "returncode": 0, "ok": True},
        }
        pr_md = generate_pr_description(repo, state, {"documentation": "documentacao"})
        self.assertIn("docs/intro.md", pr_md)
        self.assertIn("apoio de IA", pr_md)
        self.assertIn("revisada por um ser humano", pr_md)
        self.assertIn("| `documentation` | `documentacao` |", pr_md)
        self.assertIn("[x] Todos os trechos revisados e aprovados por humano", pr_md)
        self.assertIn("[x] Build local da documentacao validado", pr_md)


if __name__ == "__main__":
    unittest.main()
