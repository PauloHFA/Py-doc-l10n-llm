# Py-doc-l10n-llm — Localizador de Documentacao Tecnica

Pipeline de linha de comando em Python 3.10+ (sem dependencias externas) para
localizar documentacao tecnica open source do ingles para pt-BR com revisao
humana, glossario, memoria de traducao, revisao em camadas por IA, controle de
orcamento de tokens e protecao automatica de estrutura.

## Formatos suportados

- **Markdown (`.md`)** — front matter, blocos de codigo, inline code, links, ancoras e tags HTML
- **MDX (`.mdx`)** — tudo do Markdown + `import`/`export`, comentarios `{/* ... */}` e expressoes JSX
- **JSON do Docusaurus / i18n (`.json`)** — traduz apenas `"message"` (preserva `"description"`, chaves e placeholders `{var}`/`%s`)
- **Gettext PO (`.po`)** — preserva cabecalhos, comentarios, `msgctxt`, escapes e especificadores `%s`/`%(nome)s`
- **reStructuredText (`.rst`)** — protege `.. code-block::`, diretivas, `:roles:`, literais e ajusta automaticamente o comprimento dos sublinhados de titulos

## Instalacao

```powershell
python -m pip install -e .
```

## Fluxo de uso

```powershell
# 0. Triagem do repositorio (i18n, licenca, politica de IA e sugestao de 1o PR)
localizador triage .\meu-repositorio

# 1. Inicializar projeto e inventariar documentacao
localizador init .\meu-repositorio

# 2. Extrair termos recorrentes, aprender de traducoes pt-BR existentes e aprovar glossario
localizador glossary .\meu-repositorio --extract
localizador glossary .\meu-repositorio --learn
localizador glossary .\meu-repositorio --add "webhook=webhook"
localizador glossary .\meu-repositorio --approve

# 3. Simular estimativa de trechos, tokens e custo sem chamar provedor
localizador translate .\meu-repositorio --dry-run

# 4. Traduzir (todo o inventario ou arquivos especificos)
localizador translate .\meu-repositorio --file docs/guide.md

# 5. Revisao em camadas por IA (auditoria, retraducao e estilo pt-BR)
localizador audit .\meu-repositorio --backtranslate --style
localizador audit .\meu-repositorio --model outro-modelo --style --apply

# 6. Revisao humana (aprovar, rejeitar, editar ou retraduzir)
localizador review .\meu-repositorio --status pending
localizador review .\meu-repositorio --approve <ID>
localizador review .\meu-repositorio --edit <ID> --text "Texto revisado em pt-BR."
localizador review .\meu-repositorio --reject <ID>
localizador review .\meu-repositorio --retranslate --provider ollama

# 7. Validar integridade, glossario e build do projeto
localizador check .\meu-repositorio --strict-glossary --build
localizador build .\meu-repositorio

# 8. Exportar arquivos aprovados para a pasta i18n alvo, consultar status e gerar PR
localizador export .\meu-repositorio --dest i18n/pt-BR --dry-run
localizador export .\meu-repositorio --dest i18n/pt-BR --file docs/guide.md
localizador status .\meu-repositorio
localizador pr .\meu-repositorio --output PR_DESCRIPTION.md
```

## Provedores

Por padrao, a traducao e a auditoria usam o **Ollama local** com `gemma4:12b`:

```powershell
ollama pull gemma4:12b
ollama list
localizador translate .\meu-repositorio
```

Nenhum texto do repositorio e enviado a um servico externo nesse modo. Para
escolher outro modelo, host ou janela de contexto, use `--model nome-do-modelo`,
`OLLAMA_HOST` ou `OLLAMA_NUM_CTX` (padrao `4096`).

Modo demonstrativo (para testar o pipeline sem chamar IA nem gravar na memoria):

```powershell
localizador translate .\meu-repositorio --provider demo
```

Provedor **OpenAI-compatible**:

```powershell
$env:LOCALIZADOR_API_KEY = "..."
$env:LOCALIZADOR_API_BASE = "https://api.exemplo.com/v1"
$env:LOCALIZADOR_MODEL = "modelo"
localizador translate .\meu-repositorio --provider api
```

## Configuracao e estado

Os arquivos ficam em `.localizador/` (os originais nunca sao alterados):

- `.localizador/config.json` — `target`, `ignored_dirs`, `build_command`, `daily_token_budget`, `cost_per_1k_input_tokens`, `cost_per_1k_output_tokens` e `require_approved_glossary`.
- `.localizador/glossary.json` — glossario editavel do projeto.
- `.localizador/translation_memory.json` — memoria contendo apenas traducoes aprovadas.
- `.localizador/state.json` — retomada incremental, pendencias, resultados de auditoria, erros estruturados e consumo diario de tokens.
- `.localizador/output/` — documentacao traduzida.

## Testes

```powershell
pytest -v
```
