import argparse
import hashlib
import json
import sys
from pathlib import Path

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
from .provider import api_translate, demo_translate, ollama_translate
from .storage import read_json, write_json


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
    }


def load_config(repo: Path, metadata: Path) -> dict:
    defaults = default_config(repo, metadata)
    stored = read_json(metadata / "config.json", {})
    if not isinstance(stored, dict):
        return defaults
    merged = {**defaults, **stored}
    return merged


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
        "metrics": {
            "files": 0,
            "segments": 0,
            "memory_hits": 0,
            "review_errors": 0,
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
    metrics = state.setdefault("metrics", {})
    for key, value in base["metrics"].items():
        metrics.setdefault(key, value)
    return state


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


def glossary(repo: Path) -> None:
    repo, metadata = project_root(repo)
    path = metadata / "glossary.json"
    glossary_map = read_json(path, DEFAULT_GLOSSARY)
    write_json(path, glossary_map)
    print("Glossario:")
    for source, target in glossary_map.items():
        print(f"- {source} -> {target}")
    print(f"Edite {path} e aprove os termos antes de traduzir.")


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


def translate_project(
    repo: Path,
    provider: str,
    model: str | None = None,
    files: list[str] | None = None,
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

    if files:
        candidates = [_normalize_relpath(repo, item) for item in files]
        for relative in candidates:
            if not (repo / relative).exists():
                raise RuntimeError(f"Arquivo nao encontrado no repositorio: {relative}")
    else:
        candidates = sum(inventory.values(), [])

    changed_files = 0
    translated_segments = 0
    memory_hits = 0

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
            elif provider == "demo":
                result = demo_translate(chunk, glossary_map)
            elif provider == "api":
                result = api_translate(
                    chunk,
                    glossary_map,
                    title=page_title,
                    model=model,
                    previous_chunk=prev_chunk,
                    next_chunk=next_chunk,
                )
            else:
                result = ollama_translate(
                    chunk,
                    glossary_map,
                    title=page_title,
                    model=model or "gemma4:12b",
                    previous_chunk=prev_chunk,
                    next_chunk=next_chunk,
                )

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
        write_json(metadata / "state.json", state)
        changed_files += 1

    print(
        f"{changed_files} arquivo(s) alterado(s), {translated_segments} trecho(s) "
        f"({memory_hits} da memoria)."
    )
    print(f"Saida: {output_root}")


def review(
    repo: Path,
    approve: str | None,
    reject: str | None,
    status_filter: str | None = None,
    file_filter: str | None = None,
) -> None:
    repo, metadata = project_root(repo)
    _require_initialized(metadata)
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

    normalized_file = _normalize_relpath(repo, file_filter) if file_filter else None
    for item in pending:
        if status_filter and item.get("status") != status_filter:
            continue
        if normalized_file and item.get("file") != normalized_file:
            continue
        print(f"{item['id']} [{item['status']}] {item['file']}")
        print(f"  ORIG: {item['source'][:120]}")
        print(f"  PT-BR: {item['target'][:120]}")


def check_project(repo: Path) -> None:
    repo, metadata = project_root(repo)
    _require_initialized(metadata)
    config = load_config(repo, metadata)
    state = load_state(metadata)
    output_root = resolve_target_dir(repo, metadata, config)
    errors = 0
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
    print(f"Verificacao concluida: {errors} erro(s).")
    if errors:
        raise SystemExit(1)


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

    translate = sub.add_parser("translate")
    translate.add_argument("repo", type=Path)
    translate.add_argument("--provider", choices=["ollama", "api", "demo"], default="ollama")
    translate.add_argument("--model", default=None)
    translate.add_argument("--file", dest="files", action="append", help="Traduz apenas os arquivos indicados.")

    review_parser = sub.add_parser("review")
    review_parser.add_argument("repo", type=Path)
    review_action = review_parser.add_mutually_exclusive_group()
    review_action.add_argument("--approve")
    review_action.add_argument("--reject")
    review_parser.add_argument("--status", choices=["pending", "approved", "rejected"])
    review_parser.add_argument("--file")

    check = sub.add_parser("check")
    check.add_argument("repo", type=Path)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            init_project(args.repo, force=args.force)
        elif args.command == "glossary":
            glossary(args.repo)
        elif args.command == "translate":
            translate_project(args.repo, args.provider, args.model, files=args.files)
        elif args.command == "review":
            review(
                args.repo,
                args.approve,
                args.reject,
                status_filter=args.status,
                file_filter=args.file,
            )
        elif args.command == "check":
            check_project(args.repo)
        return 0
    except (RuntimeError, OSError, json.JSONDecodeError) as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 1
