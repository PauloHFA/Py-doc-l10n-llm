import json
import unittest

from localizador_doc.formats import parse_document, validate_document


class FormatsTests(unittest.TestCase):
    def test_mdx_protects_imports_exports_jsx_comments_and_expressions(self):
        source = (
            "---\n"
            "title: Interactive\n"
            "---\n\n"
            "import Tabs from '@theme/Tabs';\n"
            "export const version = '2.0';\n\n"
            "{/* internal note */}\n\n"
            "# Welcome\n\n"
            "<Tabs.Item value=\"py\">Current version: {version}</Tabs.Item>\n"
        )
        doc = parse_document(".mdx", source, fallback_title="intro.mdx")
        self.assertEqual(doc.title, "Interactive")
        sources = [seg.source for seg in doc.segments]
        # Front matter, import, export, and JSX comment must NOT be in translatable segments.
        self.assertEqual(len(sources), 2)
        self.assertEqual(sources[0], "# Welcome")
        self.assertNotIn("import Tabs", "\n".join(sources))
        self.assertNotIn("export const", "\n".join(sources))
        self.assertNotIn("{version}", "\n".join(sources))

        translations = {
            doc.segments[0].key: "# Bem-vindo",
            doc.segments[1].key: doc.segments[1].source.replace("Current version:", "Versao atual:"),
        }
        rendered = doc.render(translations)
        self.assertIn("import Tabs from '@theme/Tabs';", rendered)
        self.assertIn("export const version = '2.0';", rendered)
        self.assertIn("{/* internal note */}", rendered)
        self.assertIn("Versao atual: {version}", rendered)
        self.assertEqual(validate_document(".mdx", source, rendered), [])

    def test_docusaurus_and_nested_json_translates_messages_only_and_protects_placeholders(self):
        source = json.dumps(
            {
                "theme.common.greeting": {
                    "message": "Hello {user}, check <b>docs</b>!",
                    "description": "Greeting shown on navbar",
                },
                "nav": {
                    "home": "Home page",
                },
            },
            indent=2,
        ) + "\n"

        doc = parse_document(".json", source, fallback_title="code.json")
        self.assertEqual(len(doc.segments), 2)
        self.assertEqual(doc.segments[0].context_hint, "Greeting shown on navbar")
        self.assertIn("__LOC_", doc.segments[0].source)
        self.assertNotIn("{user}", doc.segments[0].source)

        rendered = doc.render({
            doc.segments[0].key: doc.segments[0].source.replace("Hello", "Ola").replace("check", "veja"),
            doc.segments[1].key: "Pagina inicial",
        })
        parsed = json.loads(rendered)
        self.assertEqual(
            parsed["theme.common.greeting"]["message"],
            "Ola {user}, veja <b>docs</b>!",
        )
        # Description must remain untouched.
        self.assertEqual(
            parsed["theme.common.greeting"]["description"],
            "Greeting shown on navbar",
        )
        self.assertEqual(parsed["nav"]["home"], "Pagina inicial")
        self.assertEqual(validate_document(".json", source, rendered), [])

        # Tampering with placeholder must be caught by validation.
        broken = rendered.replace("{user}", "{usuario}")
        self.assertIn("conteudo protegido foi alterado", validate_document(".json", source, broken))

    def test_gettext_po_preserves_header_comments_escapes_and_placeholders(self):
        source = (
            'msgid ""\n'
            'msgstr ""\n'
            '"Content-Type: text/plain; charset=UTF-8\\n"\n\n'
            '#: docs/index.rst:10\n'
            'msgctxt "button"\n'
            'msgid "Deploy %(app)s now"\n'
            'msgstr ""\n\n'
            'msgid ""\n'
            '"Line one\\n"\n'
            '"Line two with \\"quotes\\""\n'
            'msgstr ""\n'
        )
        doc = parse_document(".po", source, fallback_title="messages.po")
        self.assertEqual(len(doc.segments), 2)
        self.assertEqual(doc.segments[0].context_hint, "button")
        self.assertNotIn("%(app)s", doc.segments[0].source)

        rendered = doc.render({
            doc.segments[0].key: doc.segments[0].source.replace("Deploy", "Implante").replace("now", "agora"),
            doc.segments[1].key: 'Linha um\nLinha dois com "aspas"',
        })
        self.assertIn('"Content-Type: text/plain; charset=UTF-8\\n"', rendered)
        self.assertIn('#: docs/index.rst:10', rendered)
        self.assertIn('msgstr "Implante %(app)s agora"', rendered)
        self.assertIn('"Linha dois com \\"aspas\\""', rendered)
        self.assertEqual(validate_document(".po", source, rendered), [])

        broken_msgstr = rendered.replace('msgstr "Implante %(app)s agora"', 'msgstr "Implante %(nome)s agora"')
        self.assertIn("conteudo protegido foi alterado", validate_document(".po", source, broken_msgstr))
        broken_msgid = rendered.replace('msgid "Deploy %(app)s now"', 'msgid "Deploy %(nome)s now"')
        self.assertIn("entradas msgid do arquivo PO foram alteradas", validate_document(".po", source, broken_msgid))

    def test_rst_protects_code_roles_and_expands_heading_underline(self):
        source = (
            "Guide\n"
            "=====\n\n"
            "Use ``deploy`` and see :ref:`intro`.\n\n"
            ".. code-block:: python\n\n"
            "   print('keep me')\n"
        )
        doc = parse_document(".rst", source, fallback_title="guide.rst")
        self.assertEqual(doc.title, "Guide")
        self.assertEqual([seg.source for seg in doc.segments][0], "Guide")
        self.assertEqual(len(doc.segments), 2)
        self.assertNotIn("print('keep me')", "\n".join(seg.source for seg in doc.segments))

        rendered = doc.render({
            doc.segments[0].key: "Guia de Inicio Rapido",
            doc.segments[1].key: doc.segments[1].source.replace("Use", "Use").replace("and see", "e veja"),
        })
        self.assertIn("Guia de Inicio Rapido\n=====================", rendered)
        self.assertIn("Use ``deploy`` e veja :ref:`intro`.", rendered)
        self.assertIn(".. code-block:: python\n\n   print('keep me')", rendered)
        self.assertEqual(validate_document(".rst", source, rendered), [])

        short_underline = rendered.replace("=====================", "====")
        errors = validate_document(".rst", source, short_underline)
        self.assertTrue(any("sublinhado RST menor" in err for err in errors))


if __name__ == "__main__":
    unittest.main()
