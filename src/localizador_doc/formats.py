from collections import Counter
import copy
from dataclasses import dataclass
import json
import re
from typing import Callable

from .markdown import (
    ANCHOR_RE,
    AUTOLINK_RE,
    BARE_URL_RE,
    FENCED_CODE_RE,
    FENCE_LINE_RE,
    FRONT_MATTER_RE,
    HTML_COMMENT_RE,
    HTML_TAG_RE,
    INLINE_CODE_RE,
    LINK_URL_RE,
    PLACEHOLDER_RE,
    REF_LINK_RE,
    ProtectedText,
    TextBlock,
    apply_placeholders,
    deterministic_check as markdown_deterministic_check,
    extract_title as markdown_extract_title,
    is_translatable,
    join_blocks,
    protect as markdown_protect,
    restore as markdown_restore,
    split_blocks,
)


SUPPORTED_TRANSLATION_FORMATS = {".md", ".mdx", ".json", ".po", ".rst"}

# MDX-specific patterns
MDX_COMMENT_RE = re.compile(r"\{/\*[\s\S]*?\*/\}")
MDX_IMPORT_RE = re.compile(
    r"(?m)^import[ \t]+[\s\S]*?(?:from[ \t]+['\"][^'\"]+['\"]|['\"][^'\"]+['\"]);?[ \t]*(?=\r?\n|\Z)"
)
MDX_EXPORT_RE = re.compile(
    r"(?m)^export[ \t]+(?:default[ \t]+|const[ \t]+|let[ \t]+|var[ \t]+|function[ \t]+)[^\r\n]*(?:\r?\n(?![ \t]*\r?\n)[^\r\n]*)*(?=\r?\n|\Z)"
)
MDX_EXPR_RE = re.compile(r"\{[^{}\r\n]+\}")

# Inline placeholder patterns shared by JSON and PO strings
MSG_PRINTF_RE = re.compile(r"%(?:\([^)]+\))?[#0\- +]?(?:\d+|\*)?(?:\.(?:\d+|\*))?[hlL]?[diouxXeEfFgGcrs%]")
MSG_DOUBLE_BRACE_RE = re.compile(r"\{\{[^{}\r\n]+\}\}")
MSG_SINGLE_BRACE_RE = re.compile(r"\{[A-Za-z0-9_.-]+(?:,[^{}\r\n]+)?\}")

# RST-specific patterns
RST_CODE_BLOCK_RE = re.compile(
    r"(?m)^([ \t]*)\.\.[ \t]+(?:code-block|sourcecode|code|parsed-literal|literalinclude|math|raw)::[^\r\n]*"
    r"(?:(?:\r?\n[ \t]*)*\r?\n\1[ \t]+[^\r\n]+)*"
)
RST_DIRECTIVE_LINE_RE = re.compile(r"(?m)^[ \t]*\.\.[ \t]+(?:_[A-Za-z0-9_.: -]+:[^\r\n]*|[A-Za-z0-9_.-]+::[^\r\n]*)")
RST_OPTION_LINE_RE = re.compile(r"(?m)^[ \t]+:[A-Za-z0-9_.-]+:[^\r\n]*")
RST_INLINE_LITERAL_RE = re.compile(r"``[^`\r\n]+``")
RST_ROLE_RE = re.compile(r":[A-Za-z0-9_.:-]+:`[^`\r\n]+`")
RST_SUBSTITUTION_RE = re.compile(r"\|[A-Za-z0-9_.-]+\|")
RST_LINK_TARGET_RE = re.compile(r"<[^<>\r\n]+>`_?")
RST_HEADING_CHARS = set("=-~^\"'+`#*_:.")
RST_UNDERLINE_RE = re.compile(r"^([=\-~^\"'+`#*_:.\s])\1{2,}$")


@dataclass
class SegmentEntry:
    key: str
    source: str
    context_hint: str = ""
    segment_index: int | None = None


@dataclass
class ParsedDocument:
    format_ext: str
    title: str
    segments: list[SegmentEntry]
    _renderer: Callable[[dict[str, str]], str]

    def render(self, translations: dict[str, str]) -> str:
        return self._renderer(translations)


def _protect_inline_message(text: str) -> ProtectedText:
    placeholders: dict[str, str] = {}

    def protect_match(match: re.Match[str]) -> str:
        key = f"__LOC_{len(placeholders):04d}__"
        placeholders[key] = match.group(0)
        return key

    protected = RST_INLINE_LITERAL_RE.sub(protect_match, text)
    protected = RST_ROLE_RE.sub(protect_match, protected)
    protected = INLINE_CODE_RE.sub(protect_match, protected)
    protected = HTML_TAG_RE.sub(protect_match, protected)
    protected = MSG_DOUBLE_BRACE_RE.sub(protect_match, protected)
    protected = MSG_SINGLE_BRACE_RE.sub(protect_match, protected)
    protected = MSG_PRINTF_RE.sub(protect_match, protected)
    protected = BARE_URL_RE.sub(protect_match, protected)
    return ProtectedText(text=protected, placeholders=placeholders)


# ---------------------------------------------------------------------------
# Markdown (.md)
# ---------------------------------------------------------------------------


def _parse_markdown(source: str, fallback_title: str) -> ParsedDocument:
    protected = markdown_protect(source)
    blocks, separators = split_blocks(protected.text)
    segments = [
        SegmentEntry(key=str(idx), source=block.text, segment_index=idx)
        for idx, block in enumerate(blocks)
        if block.translatable
    ]

    def render(translations: dict[str, str]) -> str:
        rebuilt: list[TextBlock] = list(blocks)
        for idx, block in enumerate(blocks):
            key = str(idx)
            if key in translations:
                rebuilt[idx] = TextBlock(
                    prefix=block.prefix,
                    text=translations[key],
                    suffix=block.suffix,
                    translatable=block.translatable,
                )
        joined = join_blocks(rebuilt, separators)
        return markdown_restore(ProtectedText(joined, protected.placeholders))

    return ParsedDocument(
        format_ext=".md",
        title=markdown_extract_title(source, fallback=fallback_title),
        segments=segments,
        _renderer=render,
    )


# ---------------------------------------------------------------------------
# MDX (.mdx)
# ---------------------------------------------------------------------------


def protect_mdx(text: str) -> ProtectedText:
    placeholders: dict[str, str] = {}

    def protect_match(match: re.Match[str]) -> str:
        key = f"__LOC_{len(placeholders):04d}__"
        placeholders[key] = match.group(0)
        return key

    def protect_value(value: str) -> str:
        key = f"__LOC_{len(placeholders):04d}__"
        placeholders[key] = value
        return key

    front_matter = FRONT_MATTER_RE.match(text)
    if front_matter:
        key = protect_value(front_matter.group(0))
        text = key + text[front_matter.end() :]

    text = FENCED_CODE_RE.sub(protect_match, text)
    text = HTML_COMMENT_RE.sub(protect_match, text)
    text = MDX_COMMENT_RE.sub(protect_match, text)
    text = MDX_IMPORT_RE.sub(protect_match, text)
    text = MDX_EXPORT_RE.sub(protect_match, text)
    text = INLINE_CODE_RE.sub(protect_match, text)
    text = AUTOLINK_RE.sub(protect_match, text)
    text = HTML_TAG_RE.sub(protect_match, text)
    text = ANCHOR_RE.sub(protect_match, text)
    text = MDX_EXPR_RE.sub(protect_match, text)
    text = LINK_URL_RE.sub(
        lambda m: m.group(1) + protect_value(m.group(2)) + (m.group(3) or "") + m.group(4),
        text,
    )
    text = BARE_URL_RE.sub(lambda m: protect_value(m.group(1)), text)
    text = REF_LINK_RE.sub(protect_match, text)
    return ProtectedText(text=text, placeholders=placeholders)


def _parse_mdx(source: str, fallback_title: str) -> ParsedDocument:
    protected = protect_mdx(source)
    blocks, separators = split_blocks(protected.text)
    segments = [
        SegmentEntry(key=str(idx), source=block.text, segment_index=idx)
        for idx, block in enumerate(blocks)
        if block.translatable
    ]

    def render(translations: dict[str, str]) -> str:
        rebuilt: list[TextBlock] = list(blocks)
        for idx, block in enumerate(blocks):
            key = str(idx)
            if key in translations:
                rebuilt[idx] = TextBlock(
                    prefix=block.prefix,
                    text=translations[key],
                    suffix=block.suffix,
                    translatable=block.translatable,
                )
        joined = join_blocks(rebuilt, separators)
        return markdown_restore(ProtectedText(joined, protected.placeholders))

    return ParsedDocument(
        format_ext=".mdx",
        title=markdown_extract_title(source, fallback=fallback_title),
        segments=segments,
        _renderer=render,
    )


def _validate_mdx(original: str, translated: str) -> list[str]:
    orig_p = protect_mdx(original)
    trans_p = protect_mdx(translated)
    errors: list[str] = []

    orig_leaks = set(PLACEHOLDER_RE.findall(original))
    trans_leaks = set(PLACEHOLDER_RE.findall(translated)) - orig_leaks
    if trans_leaks:
        errors.append("placeholder nao restaurado na saida")

    if Counter(orig_p.placeholders.values()) != Counter(trans_p.placeholders.values()):
        errors.append("conteudo protegido foi alterado")

    if len(FENCE_LINE_RE.findall(original)) != len(FENCE_LINE_RE.findall(translated)):
        errors.append("numero de blocos cercados foi alterado")

    return errors


# ---------------------------------------------------------------------------
# Docusaurus / i18n JSON (.json)
# ---------------------------------------------------------------------------


def _escape_pointer(token: str) -> str:
    return token.replace("~", "~0").replace("/", "~1")


def _is_docusaurus_entry(value: object) -> bool:
    return (
        isinstance(value, dict)
        and isinstance(value.get("message"), str)
        and set(value.keys()) <= {"message", "description"}
    )


def _walk_json_entries(
    node: object,
    path: list[str],
    out: list[tuple[list[str], bool, str, str]],
) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            if _is_docusaurus_entry(value):
                out.append((path + [key], True, value["message"], str(value.get("description") or "")))
            elif isinstance(value, str):
                out.append((path + [key], False, value, ""))
            elif isinstance(value, dict):
                _walk_json_entries(value, path + [key], out)


def _set_json_value(root: dict, path: list[str], is_docusaurus: bool, new_value: str) -> None:
    target = root
    for token in path[:-1]:
        target = target[token]
    leaf_key = path[-1]
    if is_docusaurus:
        target[leaf_key]["message"] = new_value
    else:
        target[leaf_key] = new_value


def _parse_json(source: str, fallback_title: str) -> ParsedDocument:
    data = json.loads(source)
    if not isinstance(data, dict):
        raise RuntimeError(f"JSON de localizacao deve ser um objeto na raiz: {fallback_title}")

    newline = "\r\n" if "\r\n" in source else "\n"
    trailing_nl = source.endswith(("\n", "\r\n"))

    entries: list[tuple[list[str], bool, str, str]] = []
    _walk_json_entries(data, [], entries)

    segments: list[SegmentEntry] = []
    protected_by_key: dict[str, ProtectedText] = {}
    meta_by_key: dict[str, tuple[list[str], bool]] = {}

    for idx, (path, is_doc, raw_text, description) in enumerate(entries):
        pointer = "/" + "/".join(_escape_pointer(tok) for tok in path)
        prot = _protect_inline_message(raw_text)
        if not is_translatable(prot.text):
            continue
        protected_by_key[pointer] = prot
        meta_by_key[pointer] = (path, is_doc)
        segments.append(
            SegmentEntry(
                key=pointer,
                source=prot.text,
                context_hint=description,
                segment_index=idx,
            )
        )

    def render(translations: dict[str, str]) -> str:
        cloned = copy.deepcopy(data)
        for pointer, translated_text in translations.items():
            if pointer not in meta_by_key:
                continue
            path, is_doc = meta_by_key[pointer]
            restored = apply_placeholders(translated_text, protected_by_key[pointer].placeholders)
            _set_json_value(cloned, path, is_doc, restored)
        serialized = json.dumps(cloned, ensure_ascii=False, indent=2)
        if newline == "\r\n":
            serialized = serialized.replace("\n", "\r\n")
        if trailing_nl:
            serialized += newline
        return serialized

    return ParsedDocument(
        format_ext=".json",
        title=fallback_title,
        segments=segments,
        _renderer=render,
    )


def _validate_json(original: str, translated: str) -> list[str]:
    errors: list[str] = []
    try:
        orig_data = json.loads(original)
    except json.JSONDecodeError:
        return ["JSON original invalido"]
    try:
        trans_data = json.loads(translated)
    except json.JSONDecodeError:
        return ["JSON traduzido invalido"]

    orig_entries: list[tuple[list[str], bool, str, str]] = []
    trans_entries: list[tuple[list[str], bool, str, str]] = []
    _walk_json_entries(orig_data, [], orig_entries)
    _walk_json_entries(trans_data, [], trans_entries)

    orig_map = {tuple(path): (is_doc, msg, desc) for path, is_doc, msg, desc in orig_entries}
    trans_map = {tuple(path): (is_doc, msg, desc) for path, is_doc, msg, desc in trans_entries}

    if set(orig_map) != set(trans_map):
        errors.append("chaves do JSON foram alteradas")
        return errors

    for path_key, (is_doc, orig_msg, orig_desc) in orig_map.items():
        t_is_doc, trans_msg, trans_desc = trans_map[path_key]
        if is_doc != t_is_doc or orig_desc != trans_desc:
            errors.append(f"metadados alterados em {'.'.join(path_key)}")
            continue
        if PLACEHOLDER_RE.search(trans_msg) and not PLACEHOLDER_RE.search(orig_msg):
            errors.append("placeholder nao restaurado na saida")
        orig_prot = _protect_inline_message(orig_msg)
        trans_prot = _protect_inline_message(trans_msg)
        if Counter(orig_prot.placeholders.values()) != Counter(trans_prot.placeholders.values()):
            errors.append("conteudo protegido foi alterado")
    return list(dict.fromkeys(errors))


# ---------------------------------------------------------------------------
# Gettext PO (.po)
# ---------------------------------------------------------------------------


def _po_unescape(raw: str) -> str:
    return (
        raw.replace(r"\\", "\x00")
        .replace(r"\n", "\n")
        .replace(r"\t", "\t")
        .replace(r"\"", '"')
        .replace("\x00", "\\")
    )


def _po_escape(text: str) -> str:
    return (
        text.replace("\\", r"\\")
        .replace('"', r"\"")
        .replace("\t", r"\t")
        .replace("\n", r"\n")
    )


def _format_po_msgstr(text: str, newline: str) -> list[str]:
    if "\n" not in text:
        return [f'msgstr "{_po_escape(text)}"{newline}']
    parts = text.split("\n")
    lines = [f'msgstr ""{newline}']
    for idx, part in enumerate(parts):
        is_last = idx == len(parts) - 1
        if is_last and part == "":
            continue
        escaped = _po_escape(part) + ("" if is_last else r"\n")
        lines.append(f'"{escaped}"{newline}')
    return lines


@dataclass
class _PoEntry:
    index: int
    msgctxt: str
    msgid: str
    msgstr_start: int
    msgstr_end: int
    has_plural: bool


def _scan_po_entries(lines: list[str]) -> list[_PoEntry]:
    entries: list[_PoEntry] = []
    i = 0
    entry_idx = 0
    n = len(lines)

    def read_quoted_block(start: int, prefix_len: int) -> tuple[str, int]:
        first = lines[start][prefix_len:].strip()
        chunks: list[str] = []
        if first.startswith('"') and first.endswith('"') and len(first) >= 2:
            chunks.append(_po_unescape(first[1:-1]))
        pos = start + 1
        while pos < n:
            stripped = lines[pos].strip()
            if stripped.startswith('"') and stripped.endswith('"') and len(stripped) >= 2:
                chunks.append(_po_unescape(stripped[1:-1]))
                pos += 1
            else:
                break
        return "".join(chunks), pos

    cur_msgctxt = ""
    cur_msgid: str | None = None
    cur_has_plural = False

    while i < n:
        stripped = lines[i].strip()
        if not stripped:
            cur_msgctxt = ""
            cur_msgid = None
            cur_has_plural = False
            i += 1
            continue
        if stripped.startswith("#"):
            i += 1
            continue
        if stripped.startswith("msgctxt "):
            cur_msgctxt, i = read_quoted_block(i, len("msgctxt "))
            continue
        if stripped.startswith("msgid "):
            cur_msgid, i = read_quoted_block(i, len("msgid "))
            cur_has_plural = False
            continue
        if stripped.startswith("msgid_plural "):
            _, i = read_quoted_block(i, len("msgid_plural "))
            cur_has_plural = True
            continue
        if stripped.startswith("msgstr ") and cur_msgid is not None:
            start_line = i
            _, end_line = read_quoted_block(i, len("msgstr "))
            entries.append(
                _PoEntry(
                    index=entry_idx,
                    msgctxt=cur_msgctxt,
                    msgid=cur_msgid,
                    msgstr_start=start_line,
                    msgstr_end=end_line,
                    has_plural=cur_has_plural,
                )
            )
            entry_idx += 1
            cur_msgctxt = ""
            cur_msgid = None
            cur_has_plural = False
            i = end_line
            continue
        i += 1
    return entries


def _parse_po(source: str, fallback_title: str) -> ParsedDocument:
    newline = "\r\n" if "\r\n" in source else "\n"
    lines = source.splitlines(keepends=True)
    entries = _scan_po_entries(lines)

    segments: list[SegmentEntry] = []
    entry_by_key: dict[str, tuple[_PoEntry, ProtectedText]] = {}

    for entry in entries:
        if not entry.msgid or entry.has_plural:
            continue
        prot = _protect_inline_message(entry.msgid)
        if not is_translatable(prot.text):
            continue
        key = f"po:{entry.index}"
        entry_by_key[key] = (entry, prot)
        segments.append(
            SegmentEntry(
                key=key,
                source=prot.text,
                context_hint=entry.msgctxt,
                segment_index=entry.index,
            )
        )

    def render(translations: dict[str, str]) -> str:
        output_lines = list(lines)
        # Apply replacements from bottom to top so line indices remain valid.
        replacements: list[tuple[int, int, list[str]]] = []
        for key, translated_text in translations.items():
            if key not in entry_by_key:
                continue
            entry, prot = entry_by_key[key]
            restored = apply_placeholders(translated_text, prot.placeholders)
            replacements.append(
                (entry.msgstr_start, entry.msgstr_end, _format_po_msgstr(restored, newline))
            )
        for start, end, new_lines in sorted(replacements, key=lambda item: item[0], reverse=True):
            output_lines[start:end] = new_lines
        return "".join(output_lines)

    return ParsedDocument(
        format_ext=".po",
        title=fallback_title,
        segments=segments,
        _renderer=render,
    )


def _validate_po(original: str, translated: str) -> list[str]:
    orig_lines = original.splitlines(keepends=True)
    trans_lines = translated.splitlines(keepends=True)
    orig_entries = _scan_po_entries(orig_lines)
    trans_entries = _scan_po_entries(trans_lines)
    errors: list[str] = []

    if [e.msgid for e in orig_entries] != [e.msgid for e in trans_entries]:
        errors.append("entradas msgid do arquivo PO foram alteradas")
        return errors

    def extract_msgstr(lines: list[str], entry: _PoEntry) -> str:
        block = lines[entry.msgstr_start : entry.msgstr_end]
        chunks: list[str] = []
        for idx, line in enumerate(block):
            s = line.strip()
            if idx == 0 and s.startswith("msgstr "):
                s = s[len("msgstr ") :].strip()
            if s.startswith('"') and s.endswith('"') and len(s) >= 2:
                chunks.append(_po_unescape(s[1:-1]))
        return "".join(chunks)

    for orig_e, trans_e in zip(orig_entries, trans_entries):
        if not orig_e.msgid or orig_e.has_plural:
            continue
        msgstr = extract_msgstr(trans_lines, trans_e)
        if not msgstr:
            continue
        if PLACEHOLDER_RE.search(msgstr) and not PLACEHOLDER_RE.search(orig_e.msgid):
            errors.append("placeholder nao restaurado na saida")
        orig_prot = _protect_inline_message(orig_e.msgid)
        trans_prot = _protect_inline_message(msgstr)
        if Counter(orig_prot.placeholders.values()) != Counter(trans_prot.placeholders.values()):
            errors.append("conteudo protegido foi alterado")

    return list(dict.fromkeys(errors))


# ---------------------------------------------------------------------------
# reStructuredText (.rst)
# ---------------------------------------------------------------------------


def protect_rst(text: str) -> ProtectedText:
    placeholders: dict[str, str] = {}

    def protect_match(match: re.Match[str]) -> str:
        key = f"__LOC_{len(placeholders):04d}__"
        placeholders[key] = match.group(0)
        return key

    text = RST_CODE_BLOCK_RE.sub(protect_match, text)
    text = RST_DIRECTIVE_LINE_RE.sub(protect_match, text)
    text = RST_OPTION_LINE_RE.sub(protect_match, text)
    text = RST_INLINE_LITERAL_RE.sub(protect_match, text)
    text = RST_ROLE_RE.sub(protect_match, text)
    text = RST_SUBSTITUTION_RE.sub(protect_match, text)
    text = RST_LINK_TARGET_RE.sub(protect_match, text)
    text = BARE_URL_RE.sub(protect_match, text)
    return ProtectedText(text=text, placeholders=placeholders)


def _is_rst_adornment(line: str) -> bool:
    stripped = line.strip()
    return (
        len(stripped) >= 3
        and len(set(stripped)) == 1
        and stripped[0] in RST_HEADING_CHARS
    )


def _extract_rst_title(source: str, fallback: str) -> str:
    lines = source.splitlines()
    for idx in range(len(lines) - 1):
        title_line = lines[idx].strip()
        next_line = lines[idx + 1].strip()
        if title_line and not _is_rst_adornment(title_line) and _is_rst_adornment(next_line):
            return title_line
    return fallback


def _split_rst_heading(block_text: str) -> tuple[str | None, str, str | None, str]:
    """Return (overline_char, title_text, underline_char, newline) if block is an RST heading."""
    newline = "\r\n" if "\r\n" in block_text else "\n"
    lines = block_text.splitlines()
    if len(lines) == 2 and lines[0].strip() and _is_rst_adornment(lines[1]):
        return None, lines[0], lines[1].strip()[0], newline
    if (
        len(lines) == 3
        and _is_rst_adornment(lines[0])
        and lines[1].strip()
        and _is_rst_adornment(lines[2])
        and lines[0].strip()[0] == lines[2].strip()[0]
    ):
        return lines[0].strip()[0], lines[1], lines[2].strip()[0], newline
    return None, block_text, None, newline


def _parse_rst(source: str, fallback_title: str) -> ParsedDocument:
    protected = protect_rst(source)
    blocks, separators = split_blocks(protected.text)
    segments: list[SegmentEntry] = []
    heading_meta: dict[int, tuple[str | None, str, int, str]] = {}

    for idx, block in enumerate(blocks):
        if not block.translatable:
            continue
        overline_char, inner_text, underline_char, nl = _split_rst_heading(block.text)
        if underline_char is not None:
            orig_len = len(block.text.splitlines()[-1].strip())
            heading_meta[idx] = (overline_char, underline_char, orig_len, nl)
            if is_translatable(inner_text):
                segments.append(SegmentEntry(key=str(idx), source=inner_text, segment_index=idx))
        else:
            segments.append(SegmentEntry(key=str(idx), source=block.text, segment_index=idx))

    def render(translations: dict[str, str]) -> str:
        rebuilt: list[TextBlock] = list(blocks)
        for idx, block in enumerate(blocks):
            key = str(idx)
            if key not in translations:
                continue
            translated_text = translations[key]
            if idx in heading_meta:
                overline_char, underline_char, orig_len, nl = heading_meta[idx]
                restored_title = apply_placeholders(translated_text, protected.placeholders)
                width = max(orig_len, len(restored_title.strip()))
                bar = underline_char * width
                if overline_char is not None:
                    full_text = f"{bar}{nl}{translated_text}{nl}{bar}"
                else:
                    full_text = f"{translated_text}{nl}{bar}"
                rebuilt[idx] = TextBlock(
                    prefix=block.prefix,
                    text=full_text,
                    suffix=block.suffix,
                    translatable=True,
                )
            else:
                rebuilt[idx] = TextBlock(
                    prefix=block.prefix,
                    text=translated_text,
                    suffix=block.suffix,
                    translatable=True,
                )
        joined = join_blocks(rebuilt, separators)
        return apply_placeholders(joined, protected.placeholders)

    return ParsedDocument(
        format_ext=".rst",
        title=_extract_rst_title(source, fallback=fallback_title),
        segments=segments,
        _renderer=render,
    )


def _validate_rst(original: str, translated: str) -> list[str]:
    orig_p = protect_rst(original)
    trans_p = protect_rst(translated)
    errors: list[str] = []

    orig_leaks = set(PLACEHOLDER_RE.findall(original))
    trans_leaks = set(PLACEHOLDER_RE.findall(translated)) - orig_leaks
    if trans_leaks:
        errors.append("placeholder nao restaurado na saida")

    if Counter(orig_p.placeholders.values()) != Counter(trans_p.placeholders.values()):
        errors.append("conteudo protegido foi alterado")

    # Verify top-level heading underlines are not shorter than their title text.
    lines = translated.splitlines()
    for idx in range(len(lines) - 1):
        if lines[idx].startswith((" ", "\t")) or lines[idx + 1].startswith((" ", "\t")):
            continue
        title_line = lines[idx].strip()
        next_line = lines[idx + 1].strip()
        if title_line and not _is_rst_adornment(title_line) and _is_rst_adornment(next_line):
            if len(next_line) < len(title_line):
                errors.append(f"sublinhado RST menor que o titulo: '{title_line}'")
    return errors


# ---------------------------------------------------------------------------
# Unified Dispatcher
# ---------------------------------------------------------------------------


def parse_document(suffix: str, source: str, fallback_title: str = "") -> ParsedDocument:
    ext = suffix.lower()
    if ext == ".md":
        return _parse_markdown(source, fallback_title)
    if ext == ".mdx":
        return _parse_mdx(source, fallback_title)
    if ext == ".json":
        return _parse_json(source, fallback_title)
    if ext == ".po":
        return _parse_po(source, fallback_title)
    if ext == ".rst":
        return _parse_rst(source, fallback_title)
    raise RuntimeError(f"Formato nao suportado: {suffix}")


def validate_document(suffix: str, original: str, translated: str) -> list[str]:
    ext = suffix.lower()
    if ext == ".md":
        return markdown_deterministic_check(original, translated)
    if ext == ".mdx":
        return _validate_mdx(original, translated)
    if ext == ".json":
        return _validate_json(original, translated)
    if ext == ".po":
        return _validate_po(original, translated)
    if ext == ".rst":
        return _validate_rst(original, translated)
    return []
