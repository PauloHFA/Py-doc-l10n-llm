from pathlib import Path
import re


I18N_INDICATORS = [
    ("i18n", "Pasta i18n/ encontrada"),
    ("locales", "Pasta locales/ encontrada"),
    ("locale", "Pasta locale/ encontrada"),
    ("crowdin.yml", "Configuracao Crowdin (crowdin.yml)"),
    ("crowdin.yaml", "Configuracao Crowdin (crowdin.yaml)"),
    (".weblate", "Configuracao Weblate (.weblate)"),
    ("docusaurus.config.js", "Projeto Docusaurus"),
    ("docusaurus.config.ts", "Projeto Docusaurus"),
    ("mkdocs.yml", "Projeto MkDocs"),
    ("docs/conf.py", "Projeto Sphinx (docs/conf.py)"),
    ("conf.py", "Projeto Sphinx (conf.py)"),
]

LICENSE_PATTERNS = [
    ("MIT", re.compile(r"\bMIT License\b|Permission is hereby granted, free of charge", re.IGNORECASE)),
    ("Apache-2.0", re.compile(r"\bApache License\b.*2\.0", re.IGNORECASE | re.DOTALL)),
    ("BSD", re.compile(r"\bBSD\b|\bRedistribution and use in source and binary forms\b", re.IGNORECASE)),
    ("CC-BY", re.compile(r"\bCreative Commons Attribution\b|\bCC-BY\b", re.IGNORECASE)),
    ("GPL", re.compile(r"\bGNU GENERAL PUBLIC LICENSE\b", re.IGNORECASE)),
]

AI_POLICY_RE = re.compile(
    r"\b(?:ai[- ]generated|artificial intelligence|llm|chatgpt|copilot|machine translation|automated pr|generative ai)\b",
    re.IGNORECASE,
)


def triage_repository(repo: Path, inventory: dict[str, list[str]]) -> dict:
    repo = repo.resolve()

    i18n_signals: list[str] = []
    for rel, label in I18N_INDICATORS:
        if (repo / rel).exists():
            i18n_signals.append(label)

    license_file: str | None = None
    license_detected: str | None = None
    for candidate in ("LICENSE", "LICENSE.md", "LICENSE.txt", "COPYING"):
        path = repo / candidate
        if path.exists() and path.is_file():
            license_file = candidate
            content = path.read_text(encoding="utf-8", errors="ignore")[:4000]
            for name, pattern in LICENSE_PATTERNS:
                if pattern.search(content):
                    license_detected = name
                    break
            break

    ai_policy_mentions: list[str] = []
    for candidate in ("CONTRIBUTING.md", ".github/CONTRIBUTING.md", "README.md", "AGENTS.md"):
        path = repo / candidate
        if not path.exists() or not path.is_file():
            continue
        for line_no, line in enumerate(
            path.read_text(encoding="utf-8", errors="ignore").splitlines(), start=1
        ):
            if AI_POLICY_RE.search(line):
                ai_policy_mentions.append(f"{candidate}:{line_no}: {line.strip()[:140]}")

    inventory_counts = {label: len(items) for label, items in inventory.items() if items}
    recommended_first: str | None = None
    doc_candidates = inventory.get("Markdown", []) + inventory.get("MDX", [])
    if doc_candidates:
        existing_sizes: list[tuple[int, str]] = []
        for rel in doc_candidates:
            path = repo / rel
            if path.exists():
                existing_sizes.append((path.stat().st_size, rel))
        if existing_sizes:
            existing_sizes.sort()
            recommended_first = existing_sizes[0][1]

    return {
        "repo": str(repo),
        "i18n_signals": i18n_signals,
        "license_file": license_file,
        "license_detected": license_detected,
        "ai_policy_mentions": ai_policy_mentions,
        "inventory_counts": inventory_counts,
        "total_docs": sum(inventory_counts.values()),
        "recommended_first_file": recommended_first,
    }


def format_triage_report(report: dict) -> str:
    lines = [
        f"Triagem do repositorio: {report['repo']}",
        f"Documentos detectados: {report['total_docs']}",
    ]
    for label, count in report["inventory_counts"].items():
        lines.append(f"  - {label}: {count}")

    if report["i18n_signals"]:
        lines.append("Sinais de infraestrutura i18n/docs:")
        for sig in report["i18n_signals"]:
            lines.append(f"  - {sig}")
    else:
        lines.append("Sinais de infraestrutura i18n/docs: nenhum detectado (pergunte aos mantenedores via issue antes de abrir PR).")

    if report["license_file"]:
        detected = report["license_detected"] or "nao identificada automaticamente"
        lines.append(f"Licenca: {report['license_file']} ({detected})")
    else:
        lines.append("Licenca: arquivo LICENSE nao encontrado (confirme permissao para traducao).")

    if report["ai_policy_mentions"]:
        lines.append("AVISO - Mencoes a politica de IA encontradas:")
        for mention in report["ai_policy_mentions"][:10]:
            lines.append(f"  - {mention}")
    else:
        lines.append("Politica de IA: nenhuma restricao explicita encontrada em CONTRIBUTING/README.")

    if report["recommended_first_file"]:
        lines.append(
            f"Sugestao para primeiro PR pequeno: {report['recommended_first_file']}"
        )
    return "\n".join(lines)


def generate_pr_description(
    repo: Path,
    state: dict,
    glossary_map: dict[str, str],
    *,
    files: list[str] | None = None,
) -> str:
    processed = state.get("processed", {})
    processed_providers = state.get("processed_providers", {})
    pending = state.get("pending", [])
    errors = state.get("errors", [])
    metrics = state.get("metrics", {})
    last_build = state.get("last_build")

    selected_files = sorted(files) if files else sorted(processed.keys())
    selected_set = set(selected_files)
    selected_items = [item for item in pending if item.get("file") in selected_set]
    selected_errors = [err for err in errors if err.get("file") in selected_set]

    approved = sum(1 for item in selected_items if item.get("status") == "approved")
    pending_count = sum(1 for item in selected_items if item.get("status") == "pending")
    rejected = sum(1 for item in selected_items if item.get("status") == "rejected")
    glossary_warns = sum(len(item.get("glossary_warnings", [])) for item in selected_items)
    audited = sum(1 for item in selected_items if "audit" in item)
    providers_used = sorted(
        {processed_providers.get(rel, "desconhecido") for rel in selected_files}
        | {item.get("provider", "") for item in selected_items if item.get("provider")}
    )
    providers_used = [p for p in providers_used if p]

    lines = [
        f"## Localizacao para pt-BR — {repo.name}",
        "",
        "### Resumo",
        f"- **Arquivos incluidos ({len(selected_files)}):**",
    ]
    for rel in selected_files:
        lines.append(f"  - `{rel}`")
    if not selected_files:
        lines.append("  - *(nenhum arquivo processado encontrado)*")

    lines.extend([
        "",
        "### Transparencia e Processo de Revisao",
        "Esta contribuicao foi produzida com apoio de IA (pipeline `localizador`) "
        "**e revisada por um ser humano** antes da abertura deste Pull Request, "
        "seguindo um glossario terminologico consistente e verificacoes automaticas "
        "para garantir que blocos de codigo, links, ancoras e metadados permanecam intactos.",
        "",
        f"- **Provedor(es) / origem:** {', '.join(providers_used) if providers_used else 'n/a'}",
        f"- **Trechos:** {len(selected_items)} total ({approved} aprovados, {pending_count} pendentes, {rejected} rejeitados)",
        f"- **Auditoria em camadas (IA):** {audited} trecho(s) auditado(s)",
        f"- **Erros deterministicos nos arquivos selecionados:** {len(selected_errors)}",
        f"- **Avisos de glossario:** {glossary_warns}",
        f"- **Consumo acumulado registrado:** {metrics.get('total_tokens', 0)} tokens",
    ])

    if last_build:
        build_status = "OK" if last_build.get("ok") else f"FALHA (rc={last_build.get('returncode')})"
        lines.append(f"- **Build do projeto (`{last_build.get('command')}`):** {build_status}")

    if glossary_map:
        lines.extend([
            "",
            "### Glossario aplicado (principais termos)",
            "| Original (EN) | pt-BR |",
            "|---|---|",
        ])
        for src, dst in list(glossary_map.items())[:25]:
            lines.append(f"| `{src}` | `{dst}` |")

    lines.extend([
        "",
        "### Checklist antes do merge",
        f"- [{'x' if len(selected_errors) == 0 else ' '}] Verificacao deterministica de estrutura/codigo/links (`localizador check`) sem erros",
        f"- [{'x' if pending_count == 0 and rejected == 0 and len(selected_items) > 0 else ' '}] Todos os trechos revisados e aprovados por humano",
        f"- [{'x' if bool(last_build and last_build.get('ok')) else ' '}] Build local da documentacao validado (`localizador build`)",
        "- [ ] Confirmacao de estilo e terminologia com os mantenedores",
    ])
    return "\n".join(lines) + "\n"
