from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import unicodedata

from .formats import SUPPORTED_TRANSLATION_FORMATS, parse_document
from .markdown import PLACEHOLDER_RE, find_placeholder_issues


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


PTBR_DIR_CANDIDATES = (
    "i18n/pt-BR",
    "i18n/pt-br",
    "locales/pt-BR",
    "locales/pt_BR",
    "locale/pt_BR",
    "docs/pt-BR",
    "docs/pt_BR",
)

PTBR_VOCE_RE = re.compile(r"\b(?:voc[eê]|seu|sua|seus|suas)\b", re.IGNORECASE)
PTBR_TU_RE = re.compile(r"\b(?:tu|teu|tua|teus|tuas|podes|tens)\b", re.IGNORECASE)


def find_ptbr_dir(repo: Path) -> Path | None:
    repo = repo.resolve()
    for rel in PTBR_DIR_CANDIDATES:
        candidate = repo / rel
        if candidate.exists() and candidate.is_dir():
            return candidate
    return None


def _match_source_file(
    repo: Path,
    pt_file: Path,
    ptbr_dir: Path,
    source_files: list[str],
) -> Path | None:
    rel_inside_pt = pt_file.relative_to(ptbr_dir).as_posix()
    pt_parts = pt_file.relative_to(ptbr_dir).parts
    # Exact relative match (e.g., pt-BR/docs/guide.md <-> docs/guide.md)
    for rel in source_files:
        if rel == rel_inside_pt:
            return repo / rel
    # Suffix match (e.g., i18n/pt-BR/docusaurus-plugin-content-docs/current/guide.md <-> docs/guide.md)
    candidates: list[Path] = []
    for rel in source_files:
        src_path = repo / rel
        if src_path.suffix.lower() != pt_file.suffix.lower():
            continue
        if src_path.resolve() == pt_file.resolve():
            continue
        if rel.endswith("/" + rel_inside_pt) or rel_inside_pt.endswith("/" + rel):
            return src_path
        if src_path.name == pt_file.name and len(pt_parts) >= 1:
            candidates.append(src_path)
    if len(candidates) == 1:
        return candidates[0]
    return None


def learn_from_ptbr(
    repo: Path,
    ptbr_dir: Path,
    source_files: list[str],
    existing_glossary: dict[str, str] | None = None,
    existing_memory: dict[str, str] | None = None,
    *,
    min_kept_count: int = 2,
    max_terms: int = 25,
) -> dict:
    repo = repo.resolve()
    ptbr_dir = ptbr_dir.resolve()
    if not ptbr_dir.exists() or not ptbr_dir.is_dir():
        raise RuntimeError(f"Pasta de traducoes pt-BR nao encontrada: {ptbr_dir}")

    existing_gloss = existing_glossary or {}
    existing_gloss_lower = {key.lower() for key in existing_gloss}
    existing_mem = existing_memory or {}

    learned_memory: dict[str, str] = {}
    kept_counts: Counter[str] = Counter()
    kept_display: dict[str, str] = {}
    voce_hits = 0
    tu_hits = 0
    paired_files = 0

    pt_files = sorted(
        path
        for path in ptbr_dir.rglob("*")
        if path.is_file() and path.suffix.lower() in SUPPORTED_TRANSLATION_FORMATS
    )
    filtered_sources = [
        rel
        for rel in source_files
        if not (repo / rel).resolve().is_relative_to(ptbr_dir)
    ]

    for pt_file in pt_files:
        src_file = _match_source_file(repo, pt_file, ptbr_dir, filtered_sources)
        if not src_file or not src_file.exists():
            continue
        try:
            with src_file.open("r", encoding="utf-8", newline="") as handle:
                src_doc = parse_document(src_file.suffix, handle.read(), fallback_title=src_file.name)
            with pt_file.open("r", encoding="utf-8", newline="") as handle:
                pt_doc = parse_document(pt_file.suffix, handle.read(), fallback_title=pt_file.name)
        except Exception:
            continue

        pairs: list[tuple[str, str]] = []
        if src_file.suffix.lower() in {".json", ".po"}:
            pt_by_key = {seg.key: seg.source for seg in pt_doc.segments}
            for seg in src_doc.segments:
                if seg.key in pt_by_key:
                    pairs.append((seg.source, pt_by_key[seg.key]))
        elif len(src_doc.segments) == len(pt_doc.segments):
            pairs = [
                (s_seg.source, p_seg.source)
                for s_seg, p_seg in zip(src_doc.segments, pt_doc.segments)
            ]

        if not pairs:
            continue
        paired_files += 1

        for en_text, pt_text in pairs:
            if not en_text.strip() or not pt_text.strip():
                continue
            voce_hits += len(PTBR_VOCE_RE.findall(pt_text))
            tu_hits += len(PTBR_TU_RE.findall(pt_text))

            if (
                en_text != pt_text
                and en_text not in existing_mem
                and not find_placeholder_issues(en_text, pt_text)
            ):
                learned_memory[en_text] = pt_text

            en_clean = PLACEHOLDER_RE.sub(" ", en_text)
            pt_clean = PLACEHOLDER_RE.sub(" ", pt_text)
            en_words = {
                w.lower(): w
                for w in WORD_RE.findall(en_clean)
                if (len(w) >= 3 or ACRONYM_RE.match(w)) and w.lower() not in STOPWORDS
            }
            pt_words = {
                w.lower()
                for w in WORD_RE.findall(pt_clean)
                if len(w) >= 3 or ACRONYM_RE.match(w)
            }
            for key in en_words.keys() & pt_words:
                if key in existing_gloss_lower or key.isdigit():
                    continue
                kept_counts[key] += 1
                if ACRONYM_RE.match(en_words[key]) or key not in kept_display:
                    kept_display[key] = en_words[key] if ACRONYM_RE.match(en_words[key]) else key

    learned_glossary: dict[str, str] = {}
    for key, count in kept_counts.most_common():
        if count < min_kept_count:
            break
        term = kept_display[key]
        learned_glossary[term] = term
        if len(learned_glossary) >= max_terms:
            break

    if voce_hits >= tu_hits and (voce_hits > 0 or tu_hits == 0):
        pronoun = "voce"
    else:
        pronoun = "tu"

    return {
        "source_dir": str(ptbr_dir),
        "paired_files": paired_files,
        "learned_memory": learned_memory,
        "learned_glossary": learned_glossary,
        "pronoun_preference": pronoun,
        "voce_hits": voce_hits,
        "tu_hits": tu_hits,
    }
