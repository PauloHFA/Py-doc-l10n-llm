import json
import tempfile
import unittest
from pathlib import Path

from localizador_doc.glossary import (
    check_glossary_adherence,
    extract_glossary_candidates,
    find_ptbr_dir,
    glossary_hash,
    learn_from_ptbr,
)


class GlossaryTests(unittest.TestCase):
    def test_glossary_adherence_accepts_accents_and_portuguese_plurals(self):
        glossary = {
            "documentation": "documentacao",
            "repository": "repositorio",
            "pull request": "pull request",
        }
        # Accepts accented "documentação" and plural "repositórios".
        self.assertEqual(
            check_glossary_adherence(
                "Update the documentation in the repository before opening a pull request.",
                "Atualize a documentação nos repositórios antes de abrir um pull request.",
                glossary,
            ),
            [],
        )

    def test_glossary_adherence_ignores_placeholders_and_detects_missing_term(self):
        glossary = {"documentation": "documentacao", "pull request": "pull request", "request": "solicitacao"}
        # "pull request" should mask "request" so "solicitacao" is not falsely required.
        self.assertEqual(
            check_glossary_adherence(
                "Open a pull request for __LOC_0000__.",
                "Abra um pull request para __LOC_0000__.",
                glossary,
            ),
            [],
        )
        warnings = check_glossary_adherence(
            "Read the documentation first.",
            "Leia o guia primeiro.",
            glossary,
        )
        self.assertEqual(len(warnings), 1)
        self.assertIn("documentation", warnings[0])

    def test_extract_glossary_candidates_ignores_code_and_does_not_double_count_acronyms(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / "docs").mkdir()
            (repo / "docs" / "a.md").write_text(
                "---\ntitle: Webhook\n---\n\n"
                "# Webhook API\n\n"
                "Configure the webhook pipeline with SDK and CI.\n\n"
                "```python\n"
                "internal_code_symbol = 123\n"
                "internal_code_symbol += 1\n"
                "```\n\n"
                "A webhook triggers the CI pipeline.\n",
                encoding="utf-8",
            )
            candidates = extract_glossary_candidates(
                repo,
                ["docs/a.md"],
                existing={"pipeline": "pipeline"},
                min_count=2,
            )
            self.assertIn("webhook", candidates)
            self.assertIn("CI", candidates)
            # SDK appeared only once -> must NOT be double-counted into count=2.
            self.assertNotIn("SDK", candidates)
            # Existing glossary term and code block symbols must be excluded.
            self.assertNotIn("pipeline", candidates)
            self.assertNotIn("internal_code_symbol", candidates)

    def test_extract_glossary_masks_existing_multiword_terms(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / "docs").mkdir()
            (repo / "docs" / "pr.md").write_text(
                "Open a pull request and review the pull request.\n",
                encoding="utf-8",
            )
            candidates = extract_glossary_candidates(
                repo,
                ["docs/pr.md"],
                existing={"pull request": "pull request"},
                min_count=2,
            )
            self.assertNotIn("pull", candidates)
            self.assertNotIn("request", candidates)

    def test_learn_from_ptbr_extracts_memory_kept_terms_and_pronoun_style(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / "docs").mkdir()
            (repo / "i18n" / "pt-BR" / "docs").mkdir(parents=True)
            (repo / "i18n" / "en").mkdir(parents=True)

            (repo / "docs" / "guide.md").write_text(
                "# Webhook Guide\n\nYou configure your webhook endpoint here.\n\nRestart the webhook service.\n",
                encoding="utf-8",
            )
            (repo / "i18n" / "pt-BR" / "docs" / "guide.md").write_text(
                "# Guia de Webhook\n\nVocê configura seu webhook endpoint aqui.\n\nReinicie o serviço de webhook.\n",
                encoding="utf-8",
            )
            (repo / "i18n" / "en" / "code.json").write_text(
                json.dumps({"nav.home": {"message": "Welcome {user}", "description": "Nav"}}),
                encoding="utf-8",
            )
            (repo / "i18n" / "pt-BR" / "code.json").write_text(
                json.dumps({"nav.home": {"message": "Bem-vindo {user}", "description": "Nav"}}),
                encoding="utf-8",
            )

            detected = find_ptbr_dir(repo)
            self.assertEqual(detected, (repo / "i18n" / "pt-BR").resolve())

            learned = learn_from_ptbr(
                repo,
                detected,
                ["docs/guide.md", "i18n/en/code.json"],
                existing_glossary={},
                existing_memory={},
                min_kept_count=2,
            )
            self.assertEqual(learned["paired_files"], 2)
            self.assertEqual(learned["pronoun_preference"], "voce")
            self.assertIn("webhook", learned["learned_glossary"])
            self.assertEqual(
                learned["learned_memory"]["# Webhook Guide"],
                "# Guia de Webhook",
            )
            self.assertEqual(
                learned["learned_memory"]["Welcome __LOC_0000__"],
                "Bem-vindo __LOC_0000__",
            )

    def test_glossary_hash_is_order_independent(self):
        self.assertEqual(
            glossary_hash({"a": "1", "b": "2"}),
            glossary_hash({"b": "2", "a": "1"}),
        )


if __name__ == "__main__":
    unittest.main()
