import argparse
import datetime
import hashlib
import json
import subprocess
import sys
from pathlib import Path

from .formats import (
    SUPPORTED_TRANSLATION_FORMATS,
    parse_document,
    validate_document,
)
from .glossary import (
    check_glossary_adherence,
    extract_glossary_candidates,
    find_ptbr_dir,
    glossary_hash,
    learn_from_ptbr,
)
from .markdown import find_placeholder_issues
from .pr import (
    format_triage_report,
    generate_pr_description,
    triage_repository,
)
from .provider import (
    TranslationResult,
    api_translate as _real_api_translate,
    api_translate_detailed,
    build_translation_prompt,
    demo_translate,
    estimate_tokens,
    ollama_translate as _real_ollama_translate,
    ollama_translate_detailed,
)
from .reviewer import (
    audit_segment,
    backtranslate_segment,
    polish_style_segment,
)
from .storage import read_json, write_json


api_translate = _real_api_translate
ollama_translate = _real_ollama_translate

SUPPORTED = {
    ".md": "Markdown",
    ".mdx": "MDX",
    ".rst": "reStructuredText",
    ".po": "Gettext PO",
    ".json": "JSON",
}

DEFAULT_IGNORED_DIRS = {
    ".localizador",
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "dist",
    "build",
    ".next",
    ".docusaurus",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "site-packages",
}

LOCALIZATION_DIRS = {"i18n", "locales", "locale"}
DOCUSAURUS_JSON_NAMES = {"code.json", "current.json"}

DEFAULT_GLOSSARY = {
    "commit": "commit",
    "deploy": "deploy",
    "pull request": "pull request",
    "issue": "issue",
    "repository": "repositório",
    "documentation": "documentação",
    "build": "build",
}


def project_root(repo: Path) -> tuple[Path, Path]:
    repo = repo.resolve()
    metadata = repo / ".localizador"
    return repo, metadata


def default_config(repo: Path, metadata: Path) -> dict:
    return {
        "source": str(repo),
        "target": str(metadata / "output"),
        "supported_extensions": list(SUPPORTED),
        "ignored_dirs": sorted(DEFAULT_IGNORED_DIRS),
        "build_command": None,
        "daily_token_budget": None,
        "cost_per_1k_input_tokens": 0.0,
        "cost_per_1k_output_tokens": 0.0,
        "require_approved_glossary": False,
    }


def load_config(repo: Path, metadata: Path) -> dict:
    defaults = default_config(repo, metadata)
    stored = read_json(metadata / "config.json", {})
    if not isinstance(stored, dict):
        return defaults
    return {**defaults, **stored}


def resolve_target_dir(repo: Path, metadata: Path, config: dict) -> Path:
    raw = config.get("target") or str(metadata / "output")
    target = Path(raw)
    return target if target.is_absolute() else (repo / target).resolve()


def default_state() -> dict:
    return {
        "processed": {},
        "processed_providers": {},
        "in_progress": {},
        "pending": [],
        "errors": [],
        "glossary_approved_hash": None,
        "daily_usage": {},
        "last_build": None,
        "metrics": {
            "files": 0,
            "segments": 0,
            "memory_hits": 0,
            "review_errors": 0,
            "glossary_warnings": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "estimated_cost": 0.0,
        },
    }


def load_state(metadata: Path) -> dict:
    state = read_json(metadata / "state.json", default_state())
    base = default_state()
    if not isinstance(state, dict):
        return base
    state.setdefault("processed", {})
    state.setdefault("processed_providers", {})
    state.setdefault("in_progress", {})
    state.setdefault("pending", [])
    state.setdefault("errors", [])
    state.setdefault("glossary_approved_hash", None)
    state.setdefault("daily_usage", {})
    state.setdefault("last_build", None)
    metrics = state.setdefault("metrics", {})
    for key, value in base["metrics"].items():
        metrics.setdefault(key, value)
    return state


def _today_key() -> str:
    return datetime.date.today().isoformat()


def _estimate_cost(prompt_tokens: int, completion_tokens: int, config: dict) -> float:
    input_rate = float(config.get("cost_per_1k_input_tokens") or 0.0)
    output_rate = float(config.get("cost_per_1k_output_tokens") or 0.0)
    return round(
        (prompt_tokens / 1000.0) * input_rate + (completion_tokens / 1000.0) * output_rate,
        6,
    )


def _check_daily_budget(state: dict, config: dict, metadata: Path) -> None:
    budget = config.get("daily_token_budget")
    if budget is None:
        return
    budget_limit = int(budget)
    today = _today_key()
    used_today = int(state["daily_usage"].get(today, {}).get("total_tokens", 0))
    if used_today >= budget_limit:
        write_json(metadata / "state.json", state)
        raise RuntimeError(
            f"Limite diario de tokens excedido ({used_today}/{budget_limit}). "
            "Retome amanha ou ajuste daily_token_budget em .localizador/config.json."
        )


def _record_usage(state: dict, usage: TranslationResult, config: dict) -> None:
    if usage.total_tokens <= 0:
        return
    cost = _estimate_cost(usage.prompt_tokens, usage.completion_tokens, config)
    today = _today_key()
    daily = state["daily_usage"].setdefault(
        today,
        {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "estimated_cost": 0.0,
        },
    )
    daily["prompt_tokens"] += usage.prompt_tokens
    daily["completion_tokens"] += usage.completion_tokens
    daily["total_tokens"] += usage.total_tokens
    daily["estimated_cost"] = round(daily["estimated_cost"] + cost, 6)

    state["metrics"]["prompt_tokens"] += usage.prompt_tokens
    state["metrics"]["completion_tokens"] += usage.completion_tokens
    state["metrics"]["total_tokens"] += usage.total_tokens
    state["metrics"]["estimated_cost"] = round(state["metrics"]["estimated_cost"] + cost, 6)


def _translate_chunk(
    provider: str,
    chunk: str,
    glossary_map: dict[str, str],
    *,
    title: str,
    model: str | None,
    previous_chunk: str,
    next_chunk: str,
) -> TranslationResult:
    if provider == "demo":
        return TranslationResult(text=demo_translate(chunk, glossary_map))
    if provider == "api":
        if api_translate is _real_api_translate:
            return api_translate_detailed(
                chunk,
                glossary_map,
                title=title,
                model=model,
                previous_chunk=previous_chunk,
                next_chunk=next_chunk,
            )
        text = api_translate(
            chunk,
            glossary_map,
            title=title,
            model=model,
            previous_chunk=previous_chunk,
            next_chunk=next_chunk,
        )
        prompt = build_translation_prompt(
            chunk,
            glossary_map,
            title=title,
            previous_chunk=previous_chunk,
            next_chunk=next_chunk,
            provider="api",
        )
        p_tok = estimate_tokens(prompt)
        c_tok = estimate_tokens(text)
        return TranslationResult(text=text, prompt_tokens=p_tok, completion_tokens=c_tok, total_tokens=p_tok + c_tok)
    if ollama_translate is _real_ollama_translate:
        return ollama_translate_detailed(
            chunk,
            glossary_map,
            title=title,
            model=model or "gemma4:12b",
            previous_chunk=previous_chunk,
            next_chunk=next_chunk,
        )
    text = ollama_translate(
        chunk,
        glossary_map,
        title=title,
        model=model or "gemma4:12b",
        previous_chunk=previous_chunk,
        next_chunk=next_chunk,
    )
    prompt = build_translation_prompt(
        chunk,
        glossary_map,
        title=title,
        previous_chunk=previous_chunk,
        next_chunk=next_chunk,
        provider="ollama",
    )
    p_tok = estimate_tokens(prompt)
    c_tok = estimate_tokens(text)
    return TranslationResult(text=text, prompt_tokens=p_tok, completion_tokens=c_tok, total_tokens=p_tok + c_tok)


def _is_ignored(relative_parts: tuple[str, ...], ignored_dirs: set[str]) -> bool:
    for part in relative_parts[:-1]:
        if part in ignored_dirs or part.endswith(".egg-info"):
            return True
    return False


def _is_docusaurus_i18n_json(relative_parts: tuple[str, ...]) -> bool:
    filename = relative_parts[-1].lower()
    if filename in DOCUSAURUS_JSON_NAMES or filename.endswith(".i18n.json"):
        return True
    parent_parts = {part.lower() for part in relative_parts[:-1]}
    return bool(parent_parts & LOCALIZATION_DIRS)


def collect_inventory(
    repo: Path,
    supported_extensions: set[str] | None = None,
    ignored_dirs: set[str] | None = None,
) -> dict[str, list[str]]:
    extensions = supported_extensions or set(SUPPORTED)
    ignored = ignored_dirs if ignored_dirs is not None else DEFAULT_IGNORED_DIRS
    inventory: dict[str, list[str]] = {name: [] for name in SUPPORTED.values()}
    for path in repo.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(repo)
        if _is_ignored(relative.parts, ignored):
            continue
        suffix = path.suffix.lower()
        if suffix not in extensions:
            continue
        if suffix == ".json" and not _is_docusaurus_i18n_json(relative.parts):
            continue
        label = SUPPORTED.get(suffix)
        if label:
            inventory[label].append(relative.as_posix())
    for label in inventory:
        inventory[label].sort()
    return inventory


def init_project(repo: Path, force: bool = False) -> None:
    repo, metadata = project_root(repo)
    if not repo.exists() or not repo.is_dir():
        raise RuntimeError(f"Repositorio nao encontrado: {repo}")
    metadata.mkdir(parents=True, exist_ok=True)

    config_path = metadata / "config.json"
    if force or not config_path.exists():
        config = default_config(repo, metadata)
        write_json(config_path, config)
    else:
        config = load_config(repo, metadata)

    if force or not (metadata / "glossary.json").exists():
        write_json(metadata / "glossary.json", DEFAULT_GLOSSARY)
    if force or not (metadata / "translation_memory.json").exists():
        write_json(metadata / "translation_memory.json", {})
    if force or not (metadata / "state.json").exists():
        write_json(metadata / "state.json", default_state())

    inventory = collect_inventory(
        repo,
        supported_extensions={ext.lower() for ext in config.get("supported_extensions", SUPPORTED)},
        ignored_dirs=set(config.get("ignored_dirs", DEFAULT_IGNORED_DIRS)),
    )
    write_json(metadata / "inventory.json", inventory)
    print(f"Projeto inicializado em {metadata}")


def glossary(
    repo: Path,
    *,
    extract: bool = False,
    approve: bool = False,
    add_terms: list[str] | None = None,
    min_count: int = 2,
    max_terms: int = 30,
    learn: bool = False,
    learn_from: Path | None = None,
) -> None:
    repo, metadata = project_root(repo)
    path = metadata / "glossary.json"
    glossary_map = read_json(path, dict(DEFAULT_GLOSSARY))

    if add_terms:
        for entry in add_terms:
            if "=" not in entry:
                raise RuntimeError(f"Formato invalido em --add: '{entry}'. Use ORIGEM=DESTINO.")
            src, dst = entry.split("=", 1)
            src = src.strip()
            dst = dst.strip()
            if not src or not dst:
                raise RuntimeError(f"Termo vazio em --add: '{entry}'.")
            glossary_map[src] = dst

    inventory = read_json(metadata / "inventory.json", {})
    all_files = sum(inventory.values(), []) if inventory else sum(collect_inventory(repo).values(), [])

    added_count = 0
    if extract:
        candidates = extract_glossary_candidates(
            repo,
            all_files,
            existing=glossary_map,
            min_count=min_count,
            max_terms=max_terms,
        )
        for term, target in candidates.items():
            if term not in glossary_map:
                glossary_map[term] = target
                added_count += 1

    state = load_state(metadata)
    learned_summary: dict | None = None
    if learn or learn_from is not None:
        ptbr_dir = (
            (learn_from if learn_from.is_absolute() else (repo / learn_from))
            if learn_from is not None
            else find_ptbr_dir(repo)
        )
        if ptbr_dir is None:
            raise RuntimeError(
                "Nenhuma pasta de traducoes pt-BR encontrada automaticamente. "
                "Informe o caminho com --learn-from CAMINHO."
            )
        memory_path = metadata / "translation_memory.json"
        memory = read_json(memory_path, {})
        learned = learn_from_ptbr(
            repo,
            ptbr_dir,
            all_files,
            existing_glossary=glossary_map,
            existing_memory=memory,
            min_kept_count=min_count,
            max_terms=max_terms,
        )
        learned_terms_added = 0
        for term, target in learned["learned_glossary"].items():
            if term not in glossary_map:
                glossary_map[term] = target
                learned_terms_added += 1
        learned_mem_added = 0
        for src_seg, pt_seg in learned["learned_memory"].items():
            if src_seg not in memory:
                memory[src_seg] = pt_seg
                learned_mem_added += 1
        if learned_mem_added:
            write_json(memory_path, memory)
        learned_summary = {
            "source_dir": learned["source_dir"],
            "paired_files": learned["paired_files"],
            "learned_terms": learned_terms_added,
            "learned_memory": learned_mem_added,
            "pronoun_preference": learned["pronoun_preference"],
        }
        state["learned_style"] = learned_summary
        write_json(metadata / "state.json", state)

    write_json(path, glossary_map)

    current_hash = glossary_hash(glossary_map)
    if approve:
        state["glossary_approved_hash"] = current_hash
        write_json(metadata / "state.json", state)
        print(f"Glossario aprovado ({len(glossary_map)} termos).")
        return

    approved = state.get("glossary_approved_hash") == current_hash
    status_label = "aprovado" if approved else "pendente de aprovacao"
    if extract:
        print(f"{added_count} novo(s) termo(s) extraido(s).")
    if learned_summary is not None:
        print(
            f"Aprendizado pt-BR ({learned_summary['source_dir']}): "
            f"{learned_summary['paired_files']} arquivo(s) pareado(s), "
            f"{learned_summary['learned_terms']} termo(s) novo(s), "
            f"{learned_summary['learned_memory']} trecho(s) na memoria, "
            f"estilo='{learned_summary['pronoun_preference']}'."
        )
    print(f"Glossario ({len(glossary_map)} termos, {status_label}):")
    for source, target in glossary_map.items():
        print(f"- {source} -> {target}")
    print(f"Edite {path} e execute `localizador glossary {repo} --approve` para aprovar.")


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read_text_exact(path: Path) -> str:
    with path.open("r", encoding="utf-8", newline="") as handle:
        return handle.read()


def _write_text_exact(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        handle.write(content)


def _require_initialized(metadata: Path) -> None:
    if not (metadata / "config.json").exists():
        raise RuntimeError("Projeto nao inicializado. Execute `localizador init` primeiro.")


def _normalize_relpath(repo: Path, value: str) -> str:
    candidate = Path(value)
    resolved = candidate.resolve() if candidate.is_absolute() else (repo / candidate).resolve()
    try:
        return resolved.relative_to(repo).as_posix()
    except ValueError as exc:
        raise RuntimeError(f"Arquivo fora do repositorio: {value}") from exc


def _item_segment_key(item: dict) -> str | None:
    if item.get("segment_key") is not None:
        return str(item["segment_key"])
    if item.get("segment_index") is not None:
        return str(item["segment_index"])
    return None


def _rebuild_output_file(
    repo: Path,
    output_root: Path,
    relative: str,
    file_pending: list[dict],
) -> list[dict]:
    source_path = repo / relative
    if not source_path.exists():
        raise RuntimeError(f"Arquivo de origem ausente: {relative}")
    source = _read_text_exact(source_path)
    doc = parse_document(source_path.suffix, source, fallback_title=relative)
    by_key = {
        key: item
        for item in file_pending
        if (key := _item_segment_key(item)) is not None
    }

    translations: dict[str, str] = {}
    file_errors: list[dict] = []
    for seg in doc.segments:
        item = by_key.get(seg.key)
        if not item:
            continue
        target_text = item["target"]
        translations[seg.key] = target_text
        for issue in find_placeholder_issues(seg.source, target_text):
            file_errors.append({
                "file": relative,
                "segment_index": seg.segment_index,
                "segment_key": seg.key,
                "segment_id": item["id"],
                "message": issue,
            })

    restored = doc.render(translations)
    for error in validate_document(source_path.suffix, source, restored):
        file_errors.append({
            "file": relative,
            "segment_index": None,
            "segment_key": None,
            "segment_id": None,
            "message": error,
        })
    _write_text_exact(output_root / relative, restored)
    return file_errors


def _run_dry_run(
    repo: Path,
    candidates: list[str],
    provider: str,
    glossary_map: dict[str, str],
    memory: dict[str, str],
    state: dict,
    config: dict,
) -> dict:
    files_to_process = 0
    total_segments = 0
    memory_hits = 0
    provider_calls = 0
    est_prompt_tokens = 0
    est_completion_tokens = 0

    for relative in candidates:
        source_path = repo / relative
        if not source_path.exists():
            continue
        if source_path.suffix.lower() not in SUPPORTED_TRANSLATION_FORMATS:
            continue
        source = _read_text_exact(source_path)
        source_hash = sha256(source)
        previous_provider = state["processed_providers"].get(relative)
        if state["processed"].get(relative) == source_hash and (
            provider == "demo" or previous_provider != "demo"
        ):
            continue

        doc = parse_document(source_path.suffix, source, fallback_title=relative)
        files_to_process += 1

        for pos, seg in enumerate(doc.segments):
            total_segments += 1
            if provider != "demo" and seg.source in memory:
                memory_hits += 1
                continue
            provider_calls += 1
            if provider != "demo":
                prev_chunk = doc.segments[pos - 1].source if pos > 0 else ""
                next_chunk = doc.segments[pos + 1].source if pos + 1 < len(doc.segments) else ""
                seg_title = f"{doc.title} ({seg.context_hint})" if seg.context_hint else doc.title
                prompt = build_translation_prompt(
                    seg.source,
                    glossary_map,
                    title=seg_title,
                    previous_chunk=prev_chunk,
                    next_chunk=next_chunk,
                    provider=provider,
                )
                est_prompt_tokens += estimate_tokens(prompt)
                est_completion_tokens += max(1, int(estimate_tokens(seg.source) * 1.15))

    est_total = est_prompt_tokens + est_completion_tokens
    est_cost = _estimate_cost(est_prompt_tokens, est_completion_tokens, config)
    budget = config.get("daily_token_budget")
    used_today = int(state["daily_usage"].get(_today_key(), {}).get("total_tokens", 0))

    print(
        f"[DRY-RUN] {files_to_process} arquivo(s), {total_segments} trecho(s) "
        f"({memory_hits} da memoria, {provider_calls} chamada(s) ao provedor '{provider}')."
    )
    print(
        f"[DRY-RUN] Estimativa: {est_total} tokens "
        f"(prompt={est_prompt_tokens}, saida={est_completion_tokens}), custo={est_cost:.6f}."
    )
    if budget is not None:
        projected = used_today + est_total
        print(f"[DRY-RUN] Orcamento diario: {used_today}/{budget} usados hoje (projetado: {projected}/{budget}).")
        if projected > int(budget):
            print("AVISO: a estimativa excede o limite diario configurado (daily_token_budget).")

    return {
        "files": files_to_process,
        "segments": total_segments,
        "memory_hits": memory_hits,
        "provider_calls": provider_calls,
        "estimated_tokens": est_total,
        "estimated_cost": est_cost,
    }


def translate_project(
    repo: Path,
    provider: str,
    model: str | None = None,
    files: list[str] | None = None,
    *,
    dry_run: bool = False,
    require_approved_glossary: bool = False,
) -> None:
    if provider not in {"ollama", "api", "demo"}:
        raise RuntimeError("Provedor invalido. Use ollama, api ou demo.")

    repo, metadata = project_root(repo)
    _require_initialized(metadata)
    config = load_config(repo, metadata)
    output_root = resolve_target_dir(repo, metadata, config)
    inventory = read_json(metadata / "inventory.json", {})
    glossary_map = read_json(metadata / "glossary.json", {})
    memory = read_json(metadata / "translation_memory.json", {})
    state = load_state(metadata)

    enforce_glossary = require_approved_glossary or bool(config.get("require_approved_glossary"))
    if enforce_glossary and state.get("glossary_approved_hash") != glossary_hash(glossary_map):
        raise RuntimeError(
            "Glossario nao aprovado. Revise .localizador/glossary.json e execute "
            "`localizador glossary <repo> --approve`."
        )

    if files:
        candidates = [_normalize_relpath(repo, item) for item in files]
        for relative in candidates:
            if not (repo / relative).exists():
                raise RuntimeError(f"Arquivo nao encontrado no repositorio: {relative}")
    else:
        candidates = sum(inventory.values(), [])

    if dry_run:
        _run_dry_run(repo, candidates, provider, glossary_map, memory, state, config)
        return

    changed_files = 0
    translated_segments = 0
    memory_hits = 0
    run_tokens = 0
    glossary_warning_count = 0

    for relative in candidates:
        source_path = repo / relative
        if not source_path.exists():
            continue
        suffix = source_path.suffix.lower()
        if suffix not in SUPPORTED_TRANSLATION_FORMATS:
            print(f"AVISO {relative}: formato {suffix} nao suportado para traducao; pulando.")
            continue

        source = _read_text_exact(source_path)
        source_hash = sha256(source)
        previous_provider = state["processed_providers"].get(relative)
        if state["processed"].get(relative) == source_hash and (
            provider == "demo" or previous_provider != "demo"
        ):
            continue

        doc = parse_document(suffix, source, fallback_title=relative)

        checkpoint = state["in_progress"].get(relative)
        if (
            isinstance(checkpoint, dict)
            and checkpoint.get("source_hash") == source_hash
            and checkpoint.get("provider") == provider
            and isinstance(checkpoint.get("chunks"), dict)
        ):
            saved_chunks: dict[str, str] = dict(checkpoint["chunks"])
        else:
            saved_chunks = {}
            state["in_progress"][relative] = {
                "source_hash": source_hash,
                "provider": provider,
                "chunks": saved_chunks,
            }

        translated_by_key: dict[str, str] = {}
        file_pending: list[dict] = []
        file_errors: list[dict] = []

        for pos, seg in enumerate(doc.segments):
            chunk = seg.source
            seg_id = sha256(f"{relative}:{seg.key}:{chunk}")[:12]
            prev_chunk = doc.segments[pos - 1].source if pos > 0 else ""
            next_chunk = doc.segments[pos + 1].source if pos + 1 < len(doc.segments) else ""
            seg_title = f"{doc.title} ({seg.context_hint})" if seg.context_hint else doc.title

            from_memory = False
            if seg.key in saved_chunks:
                result = saved_chunks[seg.key]
            elif provider != "demo" and chunk in memory:
                result = memory[chunk]
                from_memory = True
                memory_hits += 1
            else:
                if provider != "demo":
                    _check_daily_budget(state, config, metadata)
                translated_result = _translate_chunk(
                    provider,
                    chunk,
                    glossary_map,
                    title=seg_title,
                    model=model,
                    previous_chunk=prev_chunk,
                    next_chunk=next_chunk,
                )
                result = translated_result.text
                if provider != "demo":
                    _record_usage(state, translated_result, config)
                    run_tokens += translated_result.total_tokens

            saved_chunks[seg.key] = result
            state["in_progress"][relative]["chunks"] = saved_chunks
            if provider != "demo" and not from_memory:
                write_json(metadata / "state.json", state)

            for issue in find_placeholder_issues(chunk, result):
                file_errors.append({
                    "file": relative,
                    "segment_index": seg.segment_index,
                    "segment_key": seg.key,
                    "segment_id": seg_id,
                    "message": issue,
                })

            seg_warnings = check_glossary_adherence(chunk, result, glossary_map)
            glossary_warning_count += len(seg_warnings)

            translated_by_key[seg.key] = result
            file_pending.append({
                "id": seg_id,
                "file": relative,
                "segment_index": seg.segment_index,
                "segment_key": seg.key,
                "source": chunk,
                "target": result,
                "status": "approved" if from_memory else "pending",
                "provider": "memory" if from_memory else provider,
                "glossary_warnings": seg_warnings,
            })
            translated_segments += 1

        restored = doc.render(translated_by_key)
        for error in validate_document(suffix, source, restored):
            file_errors.append({
                "file": relative,
                "segment_index": None,
                "segment_key": None,
                "segment_id": None,
                "message": error,
            })

        target_path = output_root / relative
        _write_text_exact(target_path, restored)

        state["pending"] = [item for item in state["pending"] if item.get("file") != relative]
        state["pending"].extend(file_pending)
        state["errors"] = [item for item in state["errors"] if item.get("file") != relative]
        state["errors"].extend(file_errors)
        state["processed"][relative] = source_hash
        state["processed_providers"][relative] = provider
        state["in_progress"].pop(relative, None)
        state["metrics"]["files"] += 1
        state["metrics"]["segments"] += len(file_pending)
        state["metrics"]["memory_hits"] += sum(1 for item in file_pending if item["provider"] == "memory")
        state["metrics"]["review_errors"] = len(state["errors"])
        state["metrics"]["glossary_warnings"] = sum(
            len(item.get("glossary_warnings", [])) for item in state["pending"]
        )
        write_json(metadata / "state.json", state)
        changed_files += 1

    print(
        f"{changed_files} arquivo(s) alterado(s), {translated_segments} trecho(s) "
        f"({memory_hits} da memoria, {run_tokens} tokens, {glossary_warning_count} aviso(s) de glossario)."
    )
    print(f"Saida: {output_root}")


def review(
    repo: Path,
    approve: str | None,
    reject: str | None,
    status_filter: str | None = None,
    file_filter: str | None = None,
    *,
    edit_id: str | None = None,
    edit_text: str | None = None,
    retranslate: bool = False,
    provider: str = "ollama",
    model: str | None = None,
) -> None:
    repo, metadata = project_root(repo)
    _require_initialized(metadata)
    config = load_config(repo, metadata)
    output_root = resolve_target_dir(repo, metadata, config)
    glossary_map = read_json(metadata / "glossary.json", {})
    state = load_state(metadata)
    pending = state.get("pending", [])

    if approve:
        found = next((item for item in pending if item["id"] == approve), None)
        if not found:
            raise RuntimeError(f"ID nao encontrado: {approve}")
        found["status"] = "approved"
        write_json(metadata / "state.json", state)
        if found.get("provider") != "demo":
            memory = read_json(metadata / "translation_memory.json", {})
            memory[found["source"]] = found["target"]
            write_json(metadata / "translation_memory.json", memory)
        print(f"Aprovado: {approve}")
        return

    if reject:
        found = next((item for item in pending if item["id"] == reject), None)
        if not found:
            raise RuntimeError(f"ID nao encontrado: {reject}")
        found["status"] = "rejected"
        write_json(metadata / "state.json", state)
        memory = read_json(metadata / "translation_memory.json", {})
        if memory.get(found["source"]) == found["target"]:
            memory.pop(found["source"], None)
            write_json(metadata / "translation_memory.json", memory)
        print(f"Rejeitado: {reject}")
        return

    if edit_id:
        if edit_text is None:
            raise RuntimeError("Informe o novo texto com --text ao usar --edit.")
        found = next((item for item in pending if item["id"] == edit_id), None)
        if not found:
            raise RuntimeError(f"ID nao encontrado: {edit_id}")
        found["target"] = edit_text
        found["status"] = "approved"
        found["provider"] = "human"
        found["glossary_warnings"] = check_glossary_adherence(
            found["source"], edit_text, glossary_map
        )
        relative = found["file"]
        file_items = [item for item in pending if item.get("file") == relative]
        file_errors = _rebuild_output_file(repo, output_root, relative, file_items)
        state["errors"] = [err for err in state["errors"] if err.get("file") != relative]
        state["errors"].extend(file_errors)
        state["metrics"]["review_errors"] = len(state["errors"])
        state["metrics"]["glossary_warnings"] = sum(
            len(item.get("glossary_warnings", [])) for item in pending
        )
        write_json(metadata / "state.json", state)

        memory = read_json(metadata / "translation_memory.json", {})
        memory[found["source"]] = edit_text
        write_json(metadata / "translation_memory.json", memory)
        print(f"Editado e aprovado: {edit_id} ({relative} atualizado)")
        return

    if retranslate:
        if provider not in {"ollama", "api", "demo"}:
            raise RuntimeError("Provedor invalido. Use ollama, api ou demo.")
        normalized_file = _normalize_relpath(repo, file_filter) if file_filter else None
        rejected_items = [
            item
            for item in pending
            if item.get("status") == "rejected"
            and (not normalized_file or item.get("file") == normalized_file)
        ]
        if not rejected_items:
            print("Nenhum trecho rejeitado para retraduzir.")
            return

        affected_files: set[str] = set()
        for item in rejected_items:
            relative = item["file"]
            source_path = repo / relative
            page_title = (
                parse_document(source_path.suffix, _read_text_exact(source_path), fallback_title=relative).title
                if source_path.exists() and source_path.suffix.lower() in SUPPORTED_TRANSLATION_FORMATS
                else relative
            )
            file_items = [p for p in pending if p.get("file") == relative]
            idx_in_file = next(i for i, p in enumerate(file_items) if p["id"] == item["id"])
            prev_chunk = file_items[idx_in_file - 1]["source"] if idx_in_file > 0 else ""
            next_chunk = (
                file_items[idx_in_file + 1]["source"]
                if idx_in_file + 1 < len(file_items)
                else ""
            )

            if provider != "demo":
                _check_daily_budget(state, config, metadata)
            translated_result = _translate_chunk(
                provider,
                item["source"],
                glossary_map,
                title=page_title,
                model=model,
                previous_chunk=prev_chunk,
                next_chunk=next_chunk,
            )
            if provider != "demo":
                _record_usage(state, translated_result, config)
            item["target"] = translated_result.text
            item["status"] = "pending"
            item["provider"] = provider
            item["glossary_warnings"] = check_glossary_adherence(
                item["source"], translated_result.text, glossary_map
            )
            affected_files.add(relative)

        for relative in sorted(affected_files):
            file_items = [item for item in pending if item.get("file") == relative]
            file_errors = _rebuild_output_file(repo, output_root, relative, file_items)
            state["errors"] = [err for err in state["errors"] if err.get("file") != relative]
            state["errors"].extend(file_errors)

        state["metrics"]["review_errors"] = len(state["errors"])
        state["metrics"]["glossary_warnings"] = sum(
            len(item.get("glossary_warnings", [])) for item in pending
        )
        write_json(metadata / "state.json", state)
        print(
            f"{len(rejected_items)} trecho(s) retraduzido(s) em "
            f"{len(affected_files)} arquivo(s)."
        )
        return

    normalized_file = _normalize_relpath(repo, file_filter) if file_filter else None
    for item in pending:
        if status_filter and item.get("status") != status_filter:
            continue
        if normalized_file and item.get("file") != normalized_file:
            continue
        print(f"{item['id']} [{item['status']}] {item['file']}")
        print(f"  ORIG: {item['source'][:120]}")
        print(f"  PT-BR: {item['target'][:120]}")
        for warning in item.get("glossary_warnings", []):
            print(f"  AVISO GLOSSARIO: {warning}")
        if "audit" in item:
            audit_info = item["audit"]
            print(f"  AUDITORIA: ok={audit_info.get('ok')} score={audit_info.get('score')}/5")
            for issue in audit_info.get("issues", []):
                print(f"    - {issue}")
            if audit_info.get("backtranslation"):
                print(f"    BACK-EN: {audit_info['backtranslation'][:120]}")


def audit_project(
    repo: Path,
    *,
    provider: str = "ollama",
    model: str | None = None,
    files: list[str] | None = None,
    status_filter: str = "pending",
    backtranslate: bool = False,
    style: bool = False,
    apply: bool = False,
) -> None:
    if provider not in {"ollama", "api", "demo"}:
        raise RuntimeError("Provedor invalido. Use ollama, api ou demo.")

    repo, metadata = project_root(repo)
    _require_initialized(metadata)
    config = load_config(repo, metadata)
    output_root = resolve_target_dir(repo, metadata, config)
    glossary_map = read_json(metadata / "glossary.json", {})
    state = load_state(metadata)
    pending = state.get("pending", [])

    file_set = {_normalize_relpath(repo, item) for item in files} if files else None
    selected = [
        item
        for item in pending
        if (status_filter == "all" or item.get("status") == status_filter)
        and (file_set is None or item.get("file") in file_set)
    ]
    if not selected:
        print("Nenhum trecho encontrado para auditoria.")
        return

    ok_count = 0
    applied_count = 0
    affected_files: set[str] = set()

    for item in selected:
        if provider != "demo":
            _check_daily_budget(state, config, metadata)

        result = audit_segment(
            item["source"],
            item["target"],
            glossary_map,
            provider=provider,
            model=model,
        )
        if provider != "demo":
            _record_usage(state, result.usage, config)

        if backtranslate:
            if provider != "demo":
                _check_daily_budget(state, config, metadata)
            bt = backtranslate_segment(item["target"], provider=provider, model=model)
            result.backtranslation = bt.text
            if provider != "demo":
                _record_usage(state, bt, config)

        style_suggestion: str | None = None
        if style:
            if provider != "demo":
                _check_daily_budget(state, config, metadata)
            polished = polish_style_segment(
                item["source"],
                item["target"],
                glossary_map,
                provider=provider,
                model=model,
            )
            if provider != "demo":
                _record_usage(state, polished, config)
            if (
                polished.text
                and polished.text != item["target"]
                and not find_placeholder_issues(item["source"], polished.text)
            ):
                style_suggestion = polished.text

        chosen_suggestion = style_suggestion or result.suggestion
        if apply and chosen_suggestion and chosen_suggestion != item["target"]:
            item["target"] = chosen_suggestion
            item["glossary_warnings"] = check_glossary_adherence(
                item["source"], chosen_suggestion, glossary_map
            )
            affected_files.add(item["file"])
            applied_count += 1

        item["audit"] = {
            "ok": result.ok,
            "score": result.score,
            "issues": result.issues,
            "suggestion": chosen_suggestion,
            "backtranslation": result.backtranslation,
            "provider": provider,
            "model": model,
        }
        if result.ok:
            ok_count += 1

        status_tag = "OK" if result.ok else "ATENCAO"
        print(f"{item['id']} [{status_tag} {result.score}/5] {item['file']}")
        for issue in result.issues:
            print(f"  - {issue}")
        if result.backtranslation:
            print(f"  BACK-EN: {result.backtranslation[:120]}")
        if chosen_suggestion:
            print(f"  SUGESTAO: {chosen_suggestion[:120]}")

    for relative in sorted(affected_files):
        file_items = [item for item in pending if item.get("file") == relative]
        file_errors = _rebuild_output_file(repo, output_root, relative, file_items)
        state["errors"] = [err for err in state["errors"] if err.get("file") != relative]
        state["errors"].extend(file_errors)

    state["metrics"]["review_errors"] = len(state["errors"])
    state["metrics"]["glossary_warnings"] = sum(
        len(item.get("glossary_warnings", [])) for item in pending
    )
    write_json(metadata / "state.json", state)
    print(
        f"Auditoria concluida: {ok_count}/{len(selected)} trecho(s) OK, "
        f"{applied_count} sugestao(oes) aplicada(s)."
    )


def run_build(repo: Path, command: str | None = None) -> None:
    repo, metadata = project_root(repo)
    _require_initialized(metadata)
    config = load_config(repo, metadata)
    state = load_state(metadata)
    cmd = command or config.get("build_command")
    if not cmd:
        raise RuntimeError(
            "Nenhum build_command configurado em .localizador/config.json "
            "e nenhum --command informado."
        )

    proc = subprocess.run(cmd, cwd=repo, shell=True, capture_output=True, text=True)
    state["last_build"] = {
        "command": cmd,
        "returncode": proc.returncode,
        "ok": proc.returncode == 0,
        "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    write_json(metadata / "state.json", state)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        excerpt = detail[-400:] if len(detail) > 400 else detail
        raise RuntimeError(
            f"Build falhou (codigo {proc.returncode}): {excerpt or cmd}"
        )
    print(f"Build concluido com sucesso: {cmd}")


def check_project(
    repo: Path,
    *,
    strict_glossary: bool = False,
    with_build: bool = False,
) -> None:
    repo, metadata = project_root(repo)
    _require_initialized(metadata)
    config = load_config(repo, metadata)
    glossary_map = read_json(metadata / "glossary.json", {})
    state = load_state(metadata)
    output_root = resolve_target_dir(repo, metadata, config)
    errors = 0
    glossary_warnings = 0

    for relative, source_hash in state.get("processed", {}).items():
        source_path = repo / relative
        target_path = output_root / relative
        if not source_path.exists():
            print(f"FALHA {relative}: origem removida")
            errors += 1
            continue
        if not target_path.exists():
            print(f"FALHA {relative}: saida ausente")
            errors += 1
            continue
        source = _read_text_exact(source_path)
        target = _read_text_exact(target_path)
        if sha256(source) != source_hash:
            print(f"AVISO {relative}: origem mudou desde a ultima traducao")
        file_errors = validate_document(source_path.suffix, source, target)
        for error in file_errors:
            print(f"FALHA {relative}: {error}")
            errors += 1

        for item in state.get("pending", []):
            if item.get("file") != relative:
                continue
            for warning in check_glossary_adherence(item["source"], item["target"], glossary_map):
                glossary_warnings += 1
                if strict_glossary:
                    print(f"FALHA {relative} [{item['id']}]: {warning}")
                    errors += 1
                else:
                    print(f"AVISO {relative} [{item['id']}]: {warning}")

    if with_build and config.get("build_command"):
        try:
            run_build(repo)
        except RuntimeError as exc:
            print(f"FALHA build: {exc}")
            errors += 1

    print(
        f"Verificacao concluida: {errors} erro(s), {glossary_warnings} aviso(s) de glossario."
    )
    if errors:
        raise SystemExit(1)


def status_project(repo: Path) -> None:
    repo, metadata = project_root(repo)
    _require_initialized(metadata)
    config = load_config(repo, metadata)
    inventory = read_json(metadata / "inventory.json", {})
    glossary_map = read_json(metadata / "glossary.json", {})
    memory = read_json(metadata / "translation_memory.json", {})
    state = load_state(metadata)

    total_inventory = sum(len(items) for items in inventory.values())
    processed = len(state.get("processed", {}))
    in_progress = len(state.get("in_progress", {}))
    pending_items = state.get("pending", [])
    counts = {
        "pending": sum(1 for item in pending_items if item.get("status") == "pending"),
        "approved": sum(1 for item in pending_items if item.get("status") == "approved"),
        "rejected": sum(1 for item in pending_items if item.get("status") == "rejected"),
    }
    approved_glossary = state.get("glossary_approved_hash") == glossary_hash(glossary_map)
    today = _today_key()
    today_usage = state["daily_usage"].get(today, {})
    today_tokens = int(today_usage.get("total_tokens", 0))
    budget = config.get("daily_token_budget")
    budget_text = f"{today_tokens}/{budget}" if budget is not None else f"{today_tokens} (sem limite)"
    metrics = state["metrics"]

    print(f"Projeto: {repo}")
    print(f"Saida: {resolve_target_dir(repo, metadata, config)}")
    print(f"Inventario: {total_inventory} arquivo(s) | Processados: {processed} | Em andamento: {in_progress}")
    for label, items in inventory.items():
        if items:
            print(f"  - {label}: {len(items)}")
    print(
        f"Revisao: {len(pending_items)} trecho(s) "
        f"(pendentes={counts['pending']}, aprovados={counts['approved']}, rejeitados={counts['rejected']})"
    )
    print(
        f"Glossario: {len(glossary_map)} termo(s) "
        f"({'aprovado' if approved_glossary else 'pendente'}) | Memoria aprovada: {len(memory)} trecho(s)"
    )
    print(
        f"Tokens hoje ({today}): {budget_text} | Acumulado: {metrics['total_tokens']} "
        f"(prompt={metrics['prompt_tokens']}, saida={metrics['completion_tokens']}) | "
        f"Custo estimado: {metrics['estimated_cost']:.6f}"
    )
    print(
        f"Erros registrados: {len(state['errors'])} | "
        f"Avisos de glossario: {metrics['glossary_warnings']}"
    )
    build_cmd = config.get("build_command")
    last_build = state.get("last_build")
    if build_cmd:
        last_info = (
            f"ultimo={'OK' if last_build['ok'] else 'FALHA'} (rc={last_build['returncode']})"
            if last_build
            else "nunca executado"
        )
        print(f"Build: {build_cmd} ({last_info})")
    else:
        print("Build: nao configurado")


def pr_project(
    repo: Path,
    *,
    files: list[str] | None = None,
    output: Path | None = None,
) -> str:
    repo, metadata = project_root(repo)
    _require_initialized(metadata)
    glossary_map = read_json(metadata / "glossary.json", {})
    state = load_state(metadata)
    normalized = [_normalize_relpath(repo, item) for item in files] if files else None
    markdown = generate_pr_description(repo, state, glossary_map, files=normalized)
    if output is not None:
        _write_text_exact(output, markdown)
        print(f"Descricao de PR gravada em {output}")
    else:
        print(markdown, end="")
    return markdown


def triage_project(repo: Path) -> dict:
    repo, metadata = project_root(repo)
    if not repo.exists() or not repo.is_dir():
        raise RuntimeError(f"Repositorio nao encontrado: {repo}")
    inventory_path = metadata / "inventory.json"
    inventory = (
        read_json(inventory_path, {})
        if inventory_path.exists()
        else collect_inventory(repo)
    )
    report = triage_repository(repo, inventory)
    print(format_triage_report(report))
    return report


def export_project(
    repo: Path,
    dest: Path,
    *,
    files: list[str] | None = None,
    include_pending: bool = False,
    dry_run: bool = False,
) -> dict:
    repo, metadata = project_root(repo)
    _require_initialized(metadata)
    config = load_config(repo, metadata)
    output_root = resolve_target_dir(repo, metadata, config)
    state = load_state(metadata)

    dest_root = dest.resolve() if dest.is_absolute() else (repo / dest).resolve()
    if dest_root == repo:
        raise RuntimeError(
            "Destino de exportacao nao pode ser a raiz do repositorio original. "
            "Informe uma subpasta de localizacao (ex.: i18n/pt-BR) ou pasta separada."
        )

    candidates = (
        [_normalize_relpath(repo, item) for item in files]
        if files
        else sorted(state.get("processed", {}).keys())
    )
    pending = state.get("pending", [])
    exported: list[str] = []
    skipped: list[tuple[str, str]] = []

    for relative in candidates:
        translated_path = output_root / relative
        source_path = repo / relative
        if not translated_path.exists():
            skipped.append((relative, "saida traduzida ausente"))
            continue
        if not source_path.exists():
            skipped.append((relative, "arquivo de origem ausente"))
            continue

        source = _read_text_exact(source_path)
        translated = _read_text_exact(translated_path)
        val_errors = validate_document(source_path.suffix, source, translated)
        if val_errors:
            skipped.append((relative, f"falha de validacao: {val_errors[0]}"))
            continue

        file_items = [item for item in pending if item.get("file") == relative]
        unapproved = [item for item in file_items if item.get("status") != "approved"]
        if unapproved and not include_pending:
            skipped.append((relative, f"{len(unapproved)} trecho(s) ainda nao aprovado(s)"))
            continue

        target_dest = dest_root / relative
        if not dry_run:
            _write_text_exact(target_dest, translated)
        exported.append(relative)

    prefix = "[DRY-RUN] " if dry_run else ""
    print(f"{prefix}{len(exported)} arquivo(s) exportado(s) para {dest_root}, {len(skipped)} ignorado(s).")
    for rel in exported:
        print(f"  OK {rel}")
    for rel, reason in skipped:
        print(f"  PULADO {rel}: {reason}")
    return {"dest": str(dest_root), "exported": exported, "skipped": skipped}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="localizador",
        description="Linha de producao para traducao humana de documentacao tecnica.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser("init")
    init.add_argument("repo", type=Path)
    init.add_argument("--force", action="store_true", help="Sobrescreve configuracao e estado existentes.")

    triage = sub.add_parser("triage")
    triage.add_argument("repo", type=Path)

    glossary_parser = sub.add_parser("glossary")
    glossary_parser.add_argument("repo", type=Path)
    glossary_parser.add_argument("--extract", action="store_true", help="Extrai termos recorrentes da documentacao.")
    glossary_parser.add_argument("--learn", action="store_true", help="Aprende termos, memoria e estilo de traducoes pt-BR existentes.")
    glossary_parser.add_argument("--learn-from", type=Path, default=None, help="Pasta com traducoes pt-BR existentes para aprendizado.")
    glossary_parser.add_argument("--approve", action="store_true", help="Marca o glossario atual como aprovado.")
    glossary_parser.add_argument("--add", dest="add_terms", action="append", help="Adiciona termo no formato ORIGEM=DESTINO.")
    glossary_parser.add_argument("--min-count", type=int, default=2, help="Frequencia minima na extracao.")
    glossary_parser.add_argument("--max-terms", type=int, default=30, help="Limite de novos termos extraidos.")

    translate = sub.add_parser("translate")
    translate.add_argument("repo", type=Path)
    translate.add_argument("--provider", choices=["ollama", "api", "demo"], default="ollama")
    translate.add_argument("--model", default=None)
    translate.add_argument("--file", dest="files", action="append", help="Traduz apenas os arquivos indicados.")
    translate.add_argument("--dry-run", action="store_true", help="Estima trechos, tokens e custo sem chamar provedor.")
    translate.add_argument(
        "--require-approved-glossary",
        action="store_true",
        help="Bloqueia a traducao se o glossario ainda nao estiver aprovado.",
    )

    audit = sub.add_parser("audit")
    audit.add_argument("repo", type=Path)
    audit.add_argument("--provider", choices=["ollama", "api", "demo"], default="ollama")
    audit.add_argument("--model", default=None, help="Modelo revisor (pode ser diferente do tradutor).")
    audit.add_argument("--file", dest="files", action="append", help="Audita apenas os arquivos indicados.")
    audit.add_argument("--status", choices=["pending", "approved", "rejected", "all"], default="pending")
    audit.add_argument("--backtranslate", action="store_true", help="Executa retraducao para ingles nos trechos selecionados.")
    audit.add_argument("--style", action="store_true", help="Executa passada de estilo pt-BR.")
    audit.add_argument("--apply", action="store_true", help="Aplica sugestoes validadas nos arquivos de saida.")

    review_parser = sub.add_parser("review")
    review_parser.add_argument("repo", type=Path)
    review_action = review_parser.add_mutually_exclusive_group()
    review_action.add_argument("--approve")
    review_action.add_argument("--reject")
    review_action.add_argument("--edit", dest="edit_id")
    review_action.add_argument("--retranslate", action="store_true")
    review_parser.add_argument("--text", dest="edit_text", help="Novo texto em pt-BR para --edit.")
    review_parser.add_argument("--provider", choices=["ollama", "api", "demo"], default="ollama")
    review_parser.add_argument("--model", default=None)
    review_parser.add_argument("--status", choices=["pending", "approved", "rejected"])
    review_parser.add_argument("--file")

    check = sub.add_parser("check")
    check.add_argument("repo", type=Path)
    check.add_argument("--strict-glossary", action="store_true", help="Falha se houver termos do glossario ausentes.")
    check.add_argument("--build", dest="with_build", action="store_true", help="Executa build_command configurado.")

    build_cmd = sub.add_parser("build")
    build_cmd.add_argument("repo", type=Path)
    build_cmd.add_argument(
        "--command",
        dest="build_command",
        default=None,
        help="Comando de build opcional (sobrescreve config.json).",
    )

    pr_parser = sub.add_parser("pr")
    pr_parser.add_argument("repo", type=Path)
    pr_parser.add_argument("--file", dest="files", action="append", help="Inclui apenas os arquivos indicados no PR.")
    pr_parser.add_argument("--output", type=Path, default=None, help="Salva a descricao do PR em arquivo Markdown.")

    export_parser = sub.add_parser("export")
    export_parser.add_argument("repo", type=Path)
    export_parser.add_argument("--dest", type=Path, required=True, help="Pasta destino (ex.: i18n/pt-BR).")
    export_parser.add_argument("--file", dest="files", action="append", help="Exporta apenas os arquivos indicados.")
    export_parser.add_argument("--include-pending", action="store_true", help="Permite exportar arquivos com trechos ainda pendentes.")
    export_parser.add_argument("--dry-run", action="store_true", help="Simula a exportacao sem gravar arquivos.")

    status_parser = sub.add_parser("status")
    status_parser.add_argument("repo", type=Path)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            init_project(args.repo, force=args.force)
        elif args.command == "triage":
            triage_project(args.repo)
        elif args.command == "glossary":
            glossary(
                args.repo,
                extract=args.extract,
                approve=args.approve,
                add_terms=args.add_terms,
                min_count=args.min_count,
                max_terms=args.max_terms,
                learn=args.learn,
                learn_from=args.learn_from,
            )
        elif args.command == "translate":
            translate_project(
                args.repo,
                args.provider,
                args.model,
                files=args.files,
                dry_run=args.dry_run,
                require_approved_glossary=args.require_approved_glossary,
            )
        elif args.command == "audit":
            audit_project(
                args.repo,
                provider=args.provider,
                model=args.model,
                files=args.files,
                status_filter=args.status,
                backtranslate=args.backtranslate,
                style=args.style,
                apply=args.apply,
            )
        elif args.command == "review":
            review(
                args.repo,
                args.approve,
                args.reject,
                status_filter=args.status,
                file_filter=args.file,
                edit_id=args.edit_id,
                edit_text=args.edit_text,
                retranslate=args.retranslate,
                provider=args.provider,
                model=args.model,
            )
        elif args.command == "check":
            check_project(
                args.repo,
                strict_glossary=args.strict_glossary,
                with_build=args.with_build,
            )
        elif args.command == "build":
            run_build(args.repo, command=args.build_command)
        elif args.command == "pr":
            pr_project(args.repo, files=args.files, output=args.output)
        elif args.command == "export":
            export_project(
                args.repo,
                args.dest,
                files=args.files,
                include_pending=args.include_pending,
                dry_run=args.dry_run,
            )
        elif args.command == "status":
            status_project(args.repo)
        return 0
    except (RuntimeError, OSError, json.JSONDecodeError) as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 1
