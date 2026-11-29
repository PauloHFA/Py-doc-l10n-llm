from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import unicodedata

from .formats import SUPPORTED_TRANSLATION_FORMATS, parse_document
from .markdown import PLACEHOLDER_RE


STOPWORDS = {
    "about", "above", "after", "again", "against", "all", "also", "and", "any",
    "are", "because", "been", "before", "being", "below", "between", "both",
    "but", "can", "could", "did", "does", "doing", "down", "during", "each",
    "few", "for", "from", "further", "had", "has", "have", "having", "here",
    "how", "into", "its", "just", "more", "most", "must", "need", "new", "not",
    "now", "off", "once", "only", "other", "our", "out", "over", "own", "same",
    "see", "should", "some", "such", "than", "that", "the", "their", "them",
    "then", "there", "these", "they", "this", "those", "through", "too", "under",
    "until", "use", "used", "using", "very", "want", "was", "were", "what",
    "when", "where", "which", "while", "who", "will", "with", "without", "would",
    "you", "your",
}

WORD_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9_-]{1,}\b")
ACRONYM_RE = re.compile(r"^[A-Z]{2,}(?:[0-9]+[A-Z]*)?$")


def normalize_text(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return stripped.lower()


def glossary_hash(glossary: dict[str, str]) -> str:
    canonical = json.dumps(glossary, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def check_glossary_adherence(
    source_chunk: str,
    translated_chunk: str,
    glossary: dict[str, str],
) -> list[str]:
    if not glossary:
        return []

    source_clean = normalize_text(PLACEHOLDER_RE.sub(" ", source_chunk))
    translated_clean = normalize_text(PLACEHOLDER_RE.sub(" ", translated_chunk))
    warnings: list[str] = []

    remaining_source = source_clean
    for source_term, target_term in sorted(glossary.items(), key=lambda item: -len(item[0])):
        norm_src = normalize_text(source_term).strip()
        norm_dst = normalize_text(target_term).strip()
        if not norm_src or not norm_dst:
            continue
        src_pattern = re.compile(r"(?<!\w)" + re.escape(norm_src) + r"(?!\w)")
        if not src_pattern.search(remaining_source):
            continue
        # Mask matched longer phrase so sub-terms don't trigger redundant warnings.
        remaining_source = src_pattern.sub(" ", remaining_source)
        # Allow basic Portuguese pluralization (s / es) on the target term.
        dst_pattern = re.compile(r"(?<!\w)" + re.escape(norm_dst) + r"(?:s|es)?(?!\w)")
        if not dst_pattern.search(translated_clean):
            warnings.append(
                f"termo do glossario ausente: '{source_term}' -> '{target_term}'"
            )
    return warnings


def extract_glossary_candidates(
    repo: Path,
    relative_files: list[str],
    existing: dict[str, str] | None = None,
    *,
    min_count: int = 2,
    max_terms: int = 30,
) -> dict[str, str]:
    existing_lower = {key.lower() for key in (existing or {})}
    multiword_patterns = [
        re.compile(r"(?<!\w)" + re.escape(term) + r"(?!\w)", re.IGNORECASE)
        for term in sorted((existing or {}), key=len, reverse=True)
        if " " in term.strip()
    ]
    counts: Counter[str] = Counter()
    display_form: dict[str, str] = {}

    for relative in relative_files:
        path = repo / relative
        if not path.exists() or path.suffix.lower() not in SUPPORTED_TRANSLATION_FORMATS:
            continue
        with path.open("r", encoding="utf-8", newline="") as handle:
            content = handle.read()
        try:
            doc = parse_document(path.suffix, content, fallback_title=relative)
        except Exception:
            continue
        for seg in doc.segments:
            cleaned = PLACEHOLDER_RE.sub(" ", seg.source)
            for pattern in multiword_patterns:
                cleaned = pattern.sub(" ", cleaned)
            for match in WORD_RE.findall(cleaned):
                is_acronym = bool(ACRONYM_RE.match(match))
                if len(match) < 3 and not is_acronym:
                    continue
                key = match.lower()
                if key in existing_lower or key in STOPWORDS or key.isdigit():
                    continue
                counts[key] += 1
                if is_acronym or key not in display_form:
                    display_form[key] = match if is_acronym else key

    candidates: dict[str, str] = {}
    for key, count in counts.most_common():
        if count < min_count:
            break
        term = display_form[key]
        candidates[term] = term
        if len(candidates) >= max_terms:
            break
    return candidates
