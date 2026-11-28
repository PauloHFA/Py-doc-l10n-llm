import argparse
import datetime
import hashlib
import json
import subprocess
import sys
from pathlib import Path

from .glossary import (
    check_glossary_adherence,
    extract_glossary_candidates,
    glossary_hash,
)
from .markdown import (
    ProtectedText,
    TextBlock,
    deterministic_check,
    extract_title,
    find_placeholder_issues,
    join_blocks,
    protect,
    restore,
    split_blocks,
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

TRANSLATABLE_EXTENSIONS = {".md", ".mdx"}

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
    "repository": "repositorio",
    "documentation": "documentacao",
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

    added_count = 0
    if extract:
        inventory = read_json(metadata / "inventory.json", {})
        all_files = sum(inventory.values(), []) if inventory else sum(collect_inventory(repo).values(), [])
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

    write_json(path, glossary_map)

    state = load_state(metadata)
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
    protected = protect(source)
    blocks, separators = split_blocks(protected.text)
    by_index = {
        int(item["segment_index"]): item
        for item in file_pending
        if item.get("segment_index") is not None
    }

    rebuilt_blocks: list[TextBlock] = list(blocks)
    file_errors: list[dict] = []
    for idx, block in enumerate(blocks):
        item = by_index.get(idx)
        if not item:
            continue
        target_text = item["target"]
        for issue in find_placeholder_issues(block.text, target_text):
            file_errors.append({
                "file": relative,
                "segment_index": idx,
                "segment_id": item["id"],
                "message": issue,
            })
        rebuilt_blocks[idx] = TextBlock(
            prefix=block.prefix,
            text=target_text,
            suffix=block.suffix,
            translatable=True,
        )

    translated = join_blocks(rebuilt_blocks, separators)
    restored = restore(ProtectedText(translated, protected.placeholders))
    for error in deterministic_check(source, restored):
        file_errors.append({
            "file": relative,
            "segment_index": None,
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
        if source_path.suffix.lower() not in TRANSLATABLE_EXTENSIONS:
            continue
        source = _read_text_exact(source_path)
        source_hash = sha256(source)
        previous_provider = state["processed_providers"].get(relative)
        if state["processed"].get(relative) == source_hash and (
            provider == "demo" or previous_provider != "demo"
        ):
            continue

        protected = protect(source)
        blocks, _ = split_blocks(protected.text)
        page_title = extract_title(source, fallback=relative)
        translatable_indices = [idx for idx, block in enumerate(blocks) if block.translatable]
        files_to_process += 1

        for pos, block_idx in enumerate(translatable_indices):
            chunk = blocks[block_idx].text
            total_segments += 1
            if provider != "demo" and chunk in memory:
                memory_hits += 1
                continue
            provider_calls += 1
            if provider != "demo":
                prev_chunk = blocks[translatable_indices[pos - 1]].text if pos > 0 else ""
                next_chunk = (
                    blocks[translatable_indices[pos + 1]].text
                    if pos + 1 < len(translatable_indices)
                    else ""
                )
                prompt = build_translation_prompt(
                    chunk,
                    glossary_map,
                    title=page_title,
                    previous_chunk=prev_chunk,
                    next_chunk=next_chunk,
                    provider=provider,
                )
                est_prompt_tokens += estimate_tokens(prompt)
                est_completion_tokens += max(1, int(estimate_tokens(chunk) * 1.15))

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
        if suffix not in TRANSLATABLE_EXTENSIONS:
            print(f"AVISO {relative}: formato {suffix} ainda nao suportado para traducao; pulando.")
            continue

        source = _read_text_exact(source_path)
        source_hash = sha256(source)
        previous_provider = state["processed_providers"].get(relative)
        if state["processed"].get(relative) == source_hash and (
            provider == "demo" or previous_provider != "demo"
        ):
            continue

        protected = protect(source)
        blocks, separators = split_blocks(protected.text)
        page_title = extract_title(source, fallback=relative)
        translatable_indices = [idx for idx, block in enumerate(blocks) if block.translatable]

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

        translated_blocks: list[TextBlock] = list(blocks)
        file_pending: list[dict] = []
        file_errors: list[dict] = []

        for pos, block_idx in enumerate(translatable_indices):
            block = blocks[block_idx]
            chunk = block.text
            seg_id = sha256(f"{relative}:{block_idx}:{chunk}")[:12]
            prev_chunk = blocks[translatable_indices[pos - 1]].text if pos > 0 else ""
            next_chunk = (
                blocks[translatable_indices[pos + 1]].text
                if pos + 1 < len(translatable_indices)
                else ""
            )

            key = str(block_idx)
            from_memory = False
            if key in saved_chunks:
                result = saved_chunks[key]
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
                    title=page_title,
                    model=model,
                    previous_chunk=prev_chunk,
                    next_chunk=next_chunk,
                )
                result = translated_result.text
                if provider != "demo":
                    _record_usage(state, translated_result, config)
                    run_tokens += translated_result.total_tokens

            saved_chunks[key] = result
            state["in_progress"][relative]["chunks"] = saved_chunks
            if provider != "demo" and not from_memory:
                write_json(metadata / "state.json", state)

            for issue in find_placeholder_issues(chunk, result):
                file_errors.append({
                    "file": relative,
                    "segment_index": block_idx,
                    "segment_id": seg_id,
                    "message": issue,
                })

            seg_warnings = check_glossary_adherence(chunk, result, glossary_map)
            glossary_warning_count += len(seg_warnings)

            translated_blocks[block_idx] = TextBlock(
                prefix=block.prefix,
                text=result,
                suffix=block.suffix,
                translatable=True,
            )
            file_pending.append({
                "id": seg_id,
                "file": relative,
                "segment_index": block_idx,
                "source": chunk,
                "target": result,
                "status": "approved" if from_memory else "pending",
                "provider": "memory" if from_memory else provider,
                "glossary_warnings": seg_warnings,
            })
            translated_segments += 1

        translated = join_blocks(translated_blocks, separators)
        restored = restore(ProtectedText(translated, protected.placeholders))
        for error in deterministic_check(source, restored):
            file_errors.append({
                "file": relative,
                "segment_index": None,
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
            page_title = extract_title(_read_text_exact(source_path), fallback=relative) if source_path.exists() else relative
            file_items = sorted(
                [p for p in pending if p.get("file") == relative],
                key=lambda p: p.get("segment_index") or 0,
            )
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
        file_errors = deterministic_check(source, target)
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="localizador",
        description="Linha de producao para traducao humana de documentacao tecnica.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser("init")
    init.add_argument("repo", type=Path)
    init.add_argument("--force", action="store_true", help="Sobrescreve configuracao e estado existentes.")

    glossary_parser = sub.add_parser("glossary")
    glossary_parser.add_argument("repo", type=Path)
    glossary_parser.add_argument("--extract", action="store_true", help="Extrai termos recorrentes da documentacao.")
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

    status_parser = sub.add_parser("status")
    status_parser.add_argument("repo", type=Path)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            init_project(args.repo, force=args.force)
        elif args.command == "glossary":
            glossary(
                args.repo,
                extract=args.extract,
                approve=args.approve,
                add_terms=args.add_terms,
                min_count=args.min_count,
                max_terms=args.max_terms,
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
        elif args.command == "status":
            status_project(args.repo)
        return 0
    except (RuntimeError, OSError, json.JSONDecodeError) as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 1
