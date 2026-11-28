from collections import Counter
from dataclasses import dataclass
import re


PLACEHOLDER_RE = re.compile(r"__LOC_\d{4}__")
FRONT_MATTER_RE = re.compile(
    r"\A---[ \t]*\r?\n[\s\S]*?\r?\n---[ \t]*(?=\r?\n|\Z)"
)
FENCED_CODE_RE = re.compile(
    r"(?m)^([ \t]{0,3})(`{3,}|~{3,})[^\r\n]*\r?\n[\s\S]*?^[ \t]{0,3}\2[ \t]*(?=\r?\n|\Z)"
)
INLINE_CODE_RE = re.compile(r"(?<!`)(`+)(?!`)(?:(?!\1)[^\r\n])+?\1(?!`)")
HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")
AUTOLINK_RE = re.compile(r"<https?://[^>\s]+>")
HTML_TAG_RE = re.compile(r"</?[A-Za-z][A-Za-z0-9_.-]*(?:\s+[^<>]*)?/?>")
ANCHOR_RE = re.compile(r"\{#[A-Za-z0-9_.:-]+\}")
LINK_URL_RE = re.compile(
    r"(!?\[[^\]]*\]\()((?:[^()\s]|\([^()]*\))+)(\s+[\"'][^\"']*[\"'])?(\))"
)
BARE_URL_RE = re.compile(r"(?<!\S)(https?://[^\s<>]+?)(?=[.,;:!?]*(?:\s|\Z))")
REF_LINK_RE = re.compile(r"^[ \t]{0,3}\[[^\]]+\]:[ \t]+\S+", re.MULTILINE)
BLANK_LINE_SPLIT_RE = re.compile(r"([ \t]*\r?\n(?:[ \t]*\r?\n)+)")
FENCE_LINE_RE = re.compile(r"^[ \t]{0,3}(?:```+|~~~+)", re.MULTILINE)


@dataclass
class ProtectedText:
    text: str
    placeholders: dict[str, str]


@dataclass
class TextBlock:
    prefix: str
    text: str
    suffix: str
    translatable: bool


def protect(text: str) -> ProtectedText:
    placeholders: dict[str, str] = {}

    def protect_match(match: re.Match[str]) -> str:
        key = f"__LOC_{len(placeholders):04d}__"
        placeholders[key] = match.group(0)
        return key

    def protect_value(value: str) -> str:
        key = f"__LOC_{len(placeholders):04d}__"
        placeholders[key] = value
        return key

    # Front matter must remain byte-for-byte identical (LF or CRLF).
    front_matter = FRONT_MATTER_RE.match(text)
    if front_matter:
        key = protect_value(front_matter.group(0))
        text = key + text[front_matter.end() :]

    text = FENCED_CODE_RE.sub(protect_match, text)
    text = HTML_COMMENT_RE.sub(protect_match, text)
    text = INLINE_CODE_RE.sub(protect_match, text)
    text = AUTOLINK_RE.sub(protect_match, text)
    text = HTML_TAG_RE.sub(protect_match, text)
    text = ANCHOR_RE.sub(protect_match, text)
    text = LINK_URL_RE.sub(
        lambda m: (
            m.group(1)
            + protect_value(m.group(2))
            + (m.group(3) or "")
            + m.group(4)
        ),
        text,
    )
    text = BARE_URL_RE.sub(lambda m: protect_value(m.group(1)), text)
    text = REF_LINK_RE.sub(protect_match, text)
    return ProtectedText(text=text, placeholders=placeholders)


def restore(protected: ProtectedText) -> str:
    return apply_placeholders(protected.text, protected.placeholders)


def apply_placeholders(text: str, placeholders: dict[str, str]) -> str:
    result = text
    for key, original in reversed(list(placeholders.items())):
        result = result.replace(key, original)
    return result


def is_translatable(chunk: str) -> bool:
    without_placeholders = PLACEHOLDER_RE.sub("", chunk)
    return bool(re.search(r"[A-Za-zÀ-ÖØ-öø-ÿ0-9]", without_placeholders))


def extract_title(source: str, fallback: str = "") -> str:
    front_matter = FRONT_MATTER_RE.match(source)
    if front_matter:
        title_match = re.search(
            r"(?m)^title\s*:\s*['\"]?(.+?)['\"]?\s*$",
            front_matter.group(0),
        )
        if title_match:
            return title_match.group(1).strip()
    heading = re.search(r"(?m)^#\s+(.+?)\s*$", source)
    if heading:
        return heading.group(1).strip()
    return fallback


def split_blocks(text: str) -> tuple[list[TextBlock], list[str]]:
    if not text:
        return [], []
    parts = BLANK_LINE_SPLIT_RE.split(text)
    blocks: list[TextBlock] = []
    separators: list[str] = []
    for idx, part in enumerate(parts):
        if idx % 2 == 1:
            separators.append(part)
            continue
        leading = re.match(r"\A([ \t\r\n]*)", part).group(1)
        trailing = re.search(r"([ \t\r\n]*)\Z", part).group(1)
        if len(leading) + len(trailing) >= len(part):
            core = ""
            prefix = part
            suffix = ""
        else:
            core = part[len(leading) : len(part) - len(trailing) if trailing else len(part)]
            prefix = leading
            suffix = trailing
        blocks.append(
            TextBlock(
                prefix=prefix,
                text=core,
                suffix=suffix,
                translatable=bool(core) and is_translatable(core),
            )
        )
    return blocks, separators


def join_blocks(blocks: list[TextBlock], separators: list[str]) -> str:
    parts: list[str] = []
    for idx, block in enumerate(blocks):
        parts.append(block.prefix + block.text + block.suffix)
        if idx < len(separators):
            parts.append(separators[idx])
    return "".join(parts)


def segment(text: str) -> list[str]:
    chunks: list[str] = []
    current: list[str] = []
    for line in text.splitlines():
        if not line.strip():
            if current:
                chunks.append("\n".join(current).strip())
                current = []
        else:
            current.append(line)
    if current:
        chunks.append("\n".join(current).strip())
    return [chunk for chunk in chunks if chunk]


def find_placeholder_issues(source_chunk: str, translated_chunk: str) -> list[str]:
    expected = Counter(PLACEHOLDER_RE.findall(source_chunk))
    actual = Counter(PLACEHOLDER_RE.findall(translated_chunk))
    errors: list[str] = []
    for key, count in expected.items():
        if actual[key] < count:
            errors.append(f"placeholder ausente na traducao: {key}")
        elif actual[key] > count:
            errors.append(f"placeholder duplicado na traducao: {key}")
    for key in actual:
        if key not in expected:
            errors.append(f"placeholder inesperado na traducao: {key}")
    return errors


def deterministic_check(original: str, translated: str) -> list[str]:
    original_protected = protect(original)
    translated_protected = protect(translated)
    errors: list[str] = []

    original_leaks = set(PLACEHOLDER_RE.findall(original))
    translated_leaks = set(PLACEHOLDER_RE.findall(translated)) - original_leaks
    if translated_leaks:
        errors.append("placeholder nao restaurado na saida")

    if Counter(original_protected.placeholders.values()) != Counter(
        translated_protected.placeholders.values()
    ):
        errors.append("conteudo protegido foi alterado")

    fenced = lambda value: len(FENCE_LINE_RE.findall(value))
    if fenced(original) != fenced(translated):
        errors.append("numero de blocos cercados foi alterado")

    return errors
