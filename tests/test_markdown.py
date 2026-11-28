import unittest

from localizador_doc.markdown import (
    deterministic_check,
    extract_title,
    find_placeholder_issues,
    join_blocks,
    protect,
    restore,
    segment,
    split_blocks,
)


class MarkdownTests(unittest.TestCase):
    def test_protects_code_frontmatter_and_link_urls(self):
        source = """---
title: Example
---

# Hello

Use `deploy` here.

```python
print("unchanged")
```

[Docs](https://example.com/docs)
"""
        protected = protect(source)
        restored = restore(protected)

        self.assertIn("__LOC_", protected.text)
        self.assertEqual(source, restored)

    def test_protects_crlf_frontmatter_tilde_fences_anchors_and_balanced_urls(self):
        source = (
            "---\r\n"
            "title: Windows Doc\r\n"
            "---\r\n"
            "\r\n"
            "# Heading {#custom-id}\r\n"
            "\r\n"
            "Use ``code with `tick` `` and <https://example.com>.\r\n"
            "\r\n"
            "~~~bash\r\n"
            "echo ok\r\n"
            "~~~\r\n"
            "\r\n"
            "[Python](https://en.wikipedia.org/wiki/Python_(programming_language))\r\n"
        )
        protected = protect(source)
        restored = restore(protected)

        self.assertEqual(source, restored)
        self.assertNotIn("title: Windows Doc", protected.text)
        self.assertNotIn("echo ok", protected.text)
        self.assertNotIn("{#custom-id}", protected.text)
        self.assertNotIn("Python_(programming_language)", protected.text)
        self.assertNotIn("<https://example.com>", protected.text)

    def test_restores_nested_placeholders_and_mdx_dotted_tags(self):
        source = (
            "<!-- keep `deploy` untouched -->\n\n"
            "<Tabs.Item value=\"py\">Use `deploy`</Tabs.Item>\n\n"
            "[`docs`]: https://example.com/docs\n"
        )
        protected = protect(source)
        restored = restore(protected)

        self.assertEqual(restored, source)
        self.assertEqual(deterministic_check(source, restored), [])

    def test_split_and_join_blocks_preserves_whitespace_and_skips_placeholder_only(self):
        source = (
            "---\r\n"
            "title: Guide\r\n"
            "---\r\n"
            "\r\n"
            "# Guide\r\n"
            "\r\n"
            "  Indented paragraph.\r\n"
            "\r\n"
            "```py\r\n"
            "x = 1\r\n"
            "```\r\n"
        )
        protected = protect(source)
        blocks, separators = split_blocks(protected.text)

        self.assertEqual(join_blocks(blocks, separators), protected.text)
        self.assertEqual(restore(protected), source)

        translatable_texts = [block.text for block in blocks if block.translatable]
        self.assertEqual(translatable_texts, ["# Guide", "Indented paragraph."])

    def test_extract_title_prefers_frontmatter_then_heading(self):
        self.assertEqual(
            extract_title("---\ntitle: 'API Guide'\n---\n\n# Other\n", fallback="doc.md"),
            "API Guide",
        )
        self.assertEqual(
            extract_title("# Getting Started\n\nBody\n", fallback="doc.md"),
            "Getting Started",
        )
        self.assertEqual(extract_title("Plain text only.", fallback="doc.md"), "doc.md")

    def test_segment_split_by_paragraph(self):
        chunks = segment("# Title\n\nSome text\n\nMore text")
        self.assertEqual(chunks, ["# Title", "Some text", "More text"])

    def test_check_detects_changed_protected_content(self):
        original = "Use `deploy` and [Docs](https://example.com/docs)."
        changed = "Use `release` and [Docs](https://example.com/docs)."
        self.assertIn("conteudo protegido foi alterado", deterministic_check(original, changed))

    def test_check_detects_missing_duplicate_protected_token(self):
        original = "Run `deploy` first, then run `deploy` again."
        changed = "Execute `deploy` primeiro, depois execute novamente."
        self.assertIn("conteudo protegido foi alterado", deterministic_check(original, changed))

    def test_check_detects_leaked_placeholder_and_tilde_fence_mismatch(self):
        original = "~~~sh\necho hi\n~~~\n\nText."
        leaked = "~~~sh\necho hi\n\nTexto __LOC_0001__."
        errors = deterministic_check(original, leaked)
        self.assertIn("placeholder nao restaurado na saida", errors)
        self.assertIn("numero de blocos cercados foi alterado", errors)

    def test_check_accepts_protected_content(self):
        original = "Use `deploy` and [Docs](https://example.com/docs)."
        translated = "Use `deploy` and [Docs](https://example.com/docs)."
        self.assertEqual([], deterministic_check(original, translated))

    def test_find_placeholder_issues(self):
        self.assertEqual([], find_placeholder_issues("A __LOC_0000__ B", "X __LOC_0000__ Y"))
        issues = find_placeholder_issues("A __LOC_0000__ __LOC_0001__", "A __LOC_0000__ __LOC_0000__ __LOC_0009__")
        self.assertTrue(any("duplicado" in item for item in issues))
        self.assertTrue(any("ausente" in item for item in issues))
        self.assertTrue(any("inesperado" in item for item in issues))


if __name__ == "__main__":
    unittest.main()
