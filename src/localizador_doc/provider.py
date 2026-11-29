from dataclasses import dataclass
import json
import os
import re
import time
import urllib.error
import urllib.request


PLACEHOLDER_SPLIT_RE = re.compile(r"(__LOC_\d{4}__)")
MARKDOWN_PREFIX_RE = re.compile(r"^((?:#{1,6}\s+|>\s+|[-*+]\s+|\d+\.\s+))(.*)$", re.DOTALL)
RETRYABLE_HTTP_CODES = {429, 500, 502, 503, 504}


@dataclass
class TranslationResult:
    text: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def demo_translate(text: str, glossary: dict[str, str]) -> str:
    result = text
    for source, target in sorted(glossary.items(), key=lambda item: -len(item[0])):
        result = re_replace(result, source, target)
    match = MARKDOWN_PREFIX_RE.match(result)
    if match:
        return match.group(1) + "[pt-BR] " + match.group(2)
    return "[pt-BR] " + result


def re_replace(text: str, source: str, target: str) -> str:
    pattern = re.compile(r"(?<!\w)" + re.escape(source) + r"(?!\w)", re.IGNORECASE)
    parts = PLACEHOLDER_SPLIT_RE.split(text)
    for idx in range(0, len(parts), 2):
        parts[idx] = pattern.sub(target, parts[idx])
    return "".join(parts)


def _format_context(previous_chunk: str, next_chunk: str) -> str:
    sections: list[str] = []
    if previous_chunk:
        sections.append(f"Contexto anterior (nao traduzir):\n{previous_chunk}")
    if next_chunk:
        sections.append(f"Contexto posterior (nao traduzir):\n{next_chunk}")
    return ("\n\n".join(sections) + "\n\n") if sections else ""


def build_translation_prompt(
    text: str,
    glossary: dict[str, str],
    *,
    title: str = "",
    previous_chunk: str = "",
    next_chunk: str = "",
    provider: str = "ollama",
) -> str:
    terms = "\n".join(f"- {source}: {target}" for source, target in glossary.items())
    context = _format_context(previous_chunk, next_chunk)
    if provider == "api":
        return (
            "Traduza o trecho a seguir para pt-BR neutro. Responda somente com a traducao. "
            "Preserve exatamente todos os placeholders __LOC_####__, a marcacao Markdown "
            "e os termos em ingles especificados no glossario.\n"
            f"Titulo da pagina: {title}\n"
            f"Glossario:\n{terms}\n\n"
            f"{context}"
            f"Trecho:\n{text}"
        )
    return (
        "Traduza o texto para portugues brasileiro neutro. Responda somente com "
        "a traducao, sem explicacoes. Preserve exatamente todos os placeholders "
        "__LOC_####__, a formatacao Markdown e o conteudo entre eles. "
        "Respeite os termos do glossario.\n"
        f"Titulo da pagina: {title}\n"
        f"Glossario:\n{terms}\n\n"
        f"{context}"
        f"Texto:\n{text}"
    )


def _urlopen_with_retry(
    request: urllib.request.Request,
    *,
    timeout: int,
    retries: int = 2,
    backoff: float = 1.0,
) -> bytes:
    attempt = 0
    while True:
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            if exc.code in RETRYABLE_HTTP_CODES and attempt < retries:
                attempt += 1
                time.sleep(backoff * attempt)
                continue
            raise
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, TimeoutError) and attempt < retries:
                attempt += 1
                time.sleep(backoff * attempt)
                continue
            raise
        except TimeoutError:
            if attempt < retries:
                attempt += 1
                time.sleep(backoff * attempt)
                continue
            raise


def api_translate_detailed(
    text: str,
    glossary: dict[str, str],
    title: str = "",
    model: str | None = None,
    previous_chunk: str = "",
    next_chunk: str = "",
) -> TranslationResult:
    base = os.environ.get("LOCALIZADOR_API_BASE", "").rstrip("/")
    api_key = os.environ.get("LOCALIZADOR_API_KEY", "")
    resolved_model = model or os.environ.get("LOCALIZADOR_MODEL", "")
    if not base or not api_key or not resolved_model:
        raise RuntimeError(
            "Configure LOCALIZADOR_API_BASE, LOCALIZADOR_API_KEY e LOCALIZADOR_MODEL."
        )

    prompt = build_translation_prompt(
        text,
        glossary,
        title=title,
        previous_chunk=previous_chunk,
        next_chunk=next_chunk,
        provider="api",
    )
    payload = json.dumps({
        "model": resolved_model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.2,
    }).encode("utf-8")
    request = urllib.request.Request(
        base + "/chat/completions",
        data=payload,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        raw = _urlopen_with_retry(request, timeout=120)
        data = json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(
            f"Erro HTTP {exc.code} ao consultar o provedor de IA."
        ) from exc
    except OSError as exc:
        raise RuntimeError(
            f"Nao foi possivel acessar o provedor de IA em {base}."
        ) from exc
    try:
        result = data["choices"][0]["message"]["content"].strip()
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError("Resposta invalida do provedor de IA.") from exc
    if not result:
        raise RuntimeError("O provedor de IA retornou uma traducao vazia.")

    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    prompt_tokens = int(usage.get("prompt_tokens") or estimate_tokens(prompt))
    completion_tokens = int(usage.get("completion_tokens") or estimate_tokens(result))
    total_tokens = int(usage.get("total_tokens") or (prompt_tokens + completion_tokens))
    return TranslationResult(
        text=result,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
    )


def api_translate(
    text: str,
    glossary: dict[str, str],
    title: str = "",
    model: str | None = None,
    previous_chunk: str = "",
    next_chunk: str = "",
) -> str:
    return api_translate_detailed(
        text,
        glossary,
        title=title,
        model=model,
        previous_chunk=previous_chunk,
        next_chunk=next_chunk,
    ).text


def ollama_translate_detailed(
    text: str,
    glossary: dict[str, str],
    title: str = "",
    model: str = "gemma4:12b",
    previous_chunk: str = "",
    next_chunk: str = "",
) -> TranslationResult:
    raw_host = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").strip().rstrip("/")
    host = raw_host if raw_host.startswith(("http://", "https://")) else f"http://{raw_host}"
    prompt = build_translation_prompt(
        text,
        glossary,
        title=title,
        previous_chunk=previous_chunk,
        next_chunk=next_chunk,
        provider="ollama",
    )
    num_ctx = int(os.environ.get("OLLAMA_NUM_CTX", "4096"))
    payload = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        "think": False,
        "options": {"temperature": 0.1, "num_ctx": num_ctx},
    }).encode("utf-8")
    request = urllib.request.Request(
        f"{host}/api/chat",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        raw = _urlopen_with_retry(request, timeout=300)
        data = json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(
            f"Erro HTTP {exc.code} ao consultar o Ollama local em {host}."
        ) from exc
    except OSError as exc:
        raise RuntimeError(
            f"Nao foi possivel acessar o Ollama local em {host}. "
            "Inicie o Ollama e confirme que o modelo esta instalado com "
            "`ollama list`."
        ) from exc
    try:
        result = data["message"]["content"].strip()
    except (KeyError, TypeError) as exc:
        raise RuntimeError("Resposta invalida do modelo Ollama local.") from exc
    if not result:
        raise RuntimeError("O modelo Ollama local retornou uma traducao vazia.")

    prompt_tokens = int(data.get("prompt_eval_count") or estimate_tokens(prompt))
    completion_tokens = int(data.get("eval_count") or estimate_tokens(result))
    return TranslationResult(
        text=result,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
    )


def ollama_translate(
    text: str,
    glossary: dict[str, str],
    title: str = "",
    model: str = "gemma4:12b",
    previous_chunk: str = "",
    next_chunk: str = "",
) -> str:
    return ollama_translate_detailed(
        text,
        glossary,
        title=title,
        model=model,
        previous_chunk=previous_chunk,
        next_chunk=next_chunk,
    ).text


def chat_complete(
    prompt: str,
    *,
    provider: str,
    model: str | None = None,
    temperature: float = 0.1,
) -> TranslationResult:
    if provider == "api":
        base = os.environ.get("LOCALIZADOR_API_BASE", "").rstrip("/")
        api_key = os.environ.get("LOCALIZADOR_API_KEY", "")
        resolved_model = model or os.environ.get("LOCALIZADOR_MODEL", "")
        if not base or not api_key or not resolved_model:
            raise RuntimeError(
                "Configure LOCALIZADOR_API_BASE, LOCALIZADOR_API_KEY e LOCALIZADOR_MODEL."
            )
        payload = json.dumps({
            "model": resolved_model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": temperature,
        }).encode("utf-8")
        request = urllib.request.Request(
            base + "/chat/completions",
            data=payload,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            raw = _urlopen_with_retry(request, timeout=120)
            data = json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"Erro HTTP {exc.code} ao consultar o provedor de IA.") from exc
        except OSError as exc:
            raise RuntimeError(f"Nao foi possivel acessar o provedor de IA em {base}.") from exc
        try:
            result = data["choices"][0]["message"]["content"].strip()
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError("Resposta invalida do provedor de IA.") from exc
        if not result:
            raise RuntimeError("O provedor de IA retornou uma resposta vazia.")
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        p_tok = int(usage.get("prompt_tokens") or estimate_tokens(prompt))
        c_tok = int(usage.get("completion_tokens") or estimate_tokens(result))
        t_tok = int(usage.get("total_tokens") or (p_tok + c_tok))
        return TranslationResult(text=result, prompt_tokens=p_tok, completion_tokens=c_tok, total_tokens=t_tok)

    if provider == "ollama":
        raw_host = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").strip().rstrip("/")
        host = raw_host if raw_host.startswith(("http://", "https://")) else f"http://{raw_host}"
        num_ctx = int(os.environ.get("OLLAMA_NUM_CTX", "4096"))
        payload = json.dumps({
            "model": model or "gemma4:12b",
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
            "think": False,
            "options": {"temperature": temperature, "num_ctx": num_ctx},
        }).encode("utf-8")
        request = urllib.request.Request(
            f"{host}/api/chat",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            raw = _urlopen_with_retry(request, timeout=300)
            data = json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"Erro HTTP {exc.code} ao consultar o Ollama local em {host}.") from exc
        except OSError as exc:
            raise RuntimeError(
                f"Nao foi possivel acessar o Ollama local em {host}. "
                "Inicie o Ollama e confirme que o modelo esta instalado com `ollama list`."
            ) from exc
        try:
            result = data["message"]["content"].strip()
        except (KeyError, TypeError) as exc:
            raise RuntimeError("Resposta invalida do modelo Ollama local.") from exc
        if not result:
            raise RuntimeError("O modelo Ollama local retornou uma resposta vazia.")
        p_tok = int(data.get("prompt_eval_count") or estimate_tokens(prompt))
        c_tok = int(data.get("eval_count") or estimate_tokens(result))
        return TranslationResult(text=result, prompt_tokens=p_tok, completion_tokens=c_tok, total_tokens=p_tok + c_tok)

    raise RuntimeError(f"Provedor nao suportado para chat_complete: {provider}")
