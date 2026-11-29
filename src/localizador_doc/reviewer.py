from dataclasses import dataclass, field
import json
import re

from .glossary import check_glossary_adherence
from .markdown import PLACEHOLDER_RE, find_placeholder_issues
from .provider import TranslationResult, chat_complete


SECOND_PERSON_TU_RE = re.compile(
    r"\b(?:tu|teu|tua|teus|tuas|contigo|tens|podes|vais|fazes|estás|queres)\b",
    re.IGNORECASE,
)
META_CHATTER_RE = re.compile(
    r"(?:^\s*\[pt-BR\]\s*|(?:^|\n)\s*(?:aqui\s+est[aá]\s+a\s+tradu[cç][aã]o|segue\s+a\s+tradu[cç][aã]o|tradu[cç][aã]o\s*:))",
    re.IGNORECASE,
)


@dataclass
class AuditResult:
    ok: bool
    score: int
    issues: list[str] = field(default_factory=list)
    suggestion: str | None = None
    backtranslation: str | None = None
    usage: TranslationResult = field(default_factory=lambda: TranslationResult(text=""))


def check_ptbr_style(text: str) -> list[str]:
    cleaned = PLACEHOLDER_RE.sub(" ", text)
    issues: list[str] = []
    tu_matches = sorted({match.lower() for match in SECOND_PERSON_TU_RE.findall(cleaned)})
    if tu_matches:
        issues.append(
            f"estilo pt-BR: prefira 'voce' em vez de forma de 2a pessoa ({', '.join(tu_matches)})"
        )
    if META_CHATTER_RE.search(cleaned):
        issues.append("estilo pt-BR: possivel marcador artificial ou preambulo de IA na saida")
    return issues


def _parse_json_object(raw: str) -> dict:
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9_-]*\r?\n", "", cleaned)
        cleaned = re.sub(r"\r?\n```\s*$", "", cleaned)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        cleaned = cleaned[start : end + 1]
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


def audit_segment(
    source: str,
    target: str,
    glossary: dict[str, str],
    *,
    provider: str = "ollama",
    model: str | None = None,
) -> AuditResult:
    deterministic_issues: list[str] = []
    deterministic_issues.extend(find_placeholder_issues(source, target))
    deterministic_issues.extend(check_glossary_adherence(source, target, glossary))
    deterministic_issues.extend(check_ptbr_style(target))

    if provider == "demo":
        ok = len(deterministic_issues) == 0
        return AuditResult(
            ok=ok,
            score=5 if ok else max(1, 5 - len(deterministic_issues)),
            issues=deterministic_issues,
            suggestion=None,
            usage=TranslationResult(text=""),
        )

    terms = "\n".join(f"- {src}: {dst}" for src, dst in glossary.items())
    prompt = (
        "Voce e um revisor tecnico senior de localizacao de ingles para pt-BR neutro.\n"
        "Compare o original com a traducao em busca de omissoes, erros de sentido, "
        "quebra de placeholders __LOC_####__, desvios do glossario ou uso de 'tu' em vez de 'voce'.\n"
        "Responda SOMENTE com um objeto JSON valido neste formato:\n"
        '{"ok": true/false, "score": 1-5, "issues": ["..."], "suggestion": "texto corrigido ou null"}\n'
        "Se sugerir correcao, preserve exatamente todos os placeholders __LOC_####__.\n"
        f"Glossario:\n{terms}\n\n"
        f"Original (EN):\n{source}\n\n"
        f"Traducao (PT-BR):\n{target}"
    )
    response = chat_complete(prompt, provider=provider, model=model, temperature=0.1)
    parsed = _parse_json_object(response.text)

    ai_issues = [
        str(item).strip()
        for item in (parsed.get("issues") or [])
        if str(item).strip()
    ]
    all_issues = list(dict.fromkeys(deterministic_issues + ai_issues))

    raw_suggestion = parsed.get("suggestion")
    suggestion: str | None = None
    if isinstance(raw_suggestion, str) and raw_suggestion.strip():
        candidate = raw_suggestion.strip()
        if not find_placeholder_issues(source, candidate):
            suggestion = candidate

    raw_score = parsed.get("score")
    if isinstance(raw_score, (int, float)):
        score = max(1, min(5, int(raw_score)))
    else:
        score = 5 if not all_issues else max(1, 5 - len(all_issues))

    ai_ok = parsed.get("ok")
    ok = (bool(ai_ok) if isinstance(ai_ok, bool) else not ai_issues) and not deterministic_issues
    return AuditResult(
        ok=ok,
        score=score,
        issues=all_issues,
        suggestion=suggestion,
        usage=response,
    )


def backtranslate_segment(
    target: str,
    *,
    provider: str = "ollama",
    model: str | None = None,
) -> TranslationResult:
    if provider == "demo":
        return TranslationResult(text=f"[back-en] {target}")
    prompt = (
        "Traduza literalmente o trecho em portugues abaixo de volta para ingles. "
        "Responda somente com o texto em ingles, sem explicacoes. "
        "Preserve exatamente todos os placeholders __LOC_####__.\n\n"
        f"Texto (PT-BR):\n{target}"
    )
    return chat_complete(prompt, provider=provider, model=model, temperature=0.0)


def polish_style_segment(
    source: str,
    target: str,
    glossary: dict[str, str],
    *,
    provider: str = "ollama",
    model: str | None = None,
) -> TranslationResult:
    if provider == "demo":
        return TranslationResult(text=target)
    terms = "\n".join(f"- {src}: {dst}" for src, dst in glossary.items())
    prompt = (
        "Reescreva a traducao em portugues brasileiro tecnico neutro e fluido. "
        "Use sempre 'voce' (nunca 'tu'), mantenha tom consistente e fiel ao original, "
        "respeite o glossario e preserve exatamente todos os placeholders __LOC_####__ e a marcacao.\n"
        "Responda somente com o texto final revisado, sem explicacoes.\n"
        f"Glossario:\n{terms}\n\n"
        f"Original (EN):\n{source}\n\n"
        f"Traducao atual (PT-BR):\n{target}"
    )
    return chat_complete(prompt, provider=provider, model=model, temperature=0.1)
