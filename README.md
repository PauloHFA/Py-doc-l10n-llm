# Py-doc-l10n-llm — Localizador de Documentacao Tecnica

Pipeline de linha de comando em Python (sem dependencias externas) para traduzir
documentacao tecnica do ingles para pt-BR com revisao humana, glossario,
memoria de traducao, controle de orcamento de tokens e protecao automatica de
estrutura Markdown.

## Instalacao

```powershell
python -m pip install -e .
```

## Fluxo de uso

```powershell
# 1. Inicializar projeto e inventariar documentacao
localizador init .\meu-repositorio

# 2. Extrair termos recorrentes, ajustar e aprovar o glossario
localizador glossary .\meu-repositorio --extract
localizador glossary .\meu-repositorio --add "webhook=webhook"
localizador glossary .\meu-repositorio --approve

# 3. Simular estimativa de trechos, tokens e custo sem chamar provedor
localizador translate .\meu-repositorio --dry-run

# 4. Traduzir (todo o inventario ou arquivos especificos)
localizador translate .\meu-repositorio --file docs/guide.md

# 5. Revisar trechos pendentes (aprovar, rejeitar, editar ou retraduzir)
localizador review .\meu-repositorio --status pending
localizador review .\meu-repositorio --approve <ID>
localizador review .\meu-repositorio --edit <ID> --text "Texto revisado em pt-BR."
localizador review .\meu-repositorio --reject <ID>
localizador review .\meu-repositorio --retranslate --provider ollama

# 6. Validar integridade, glossario e build do projeto
localizador check .\meu-repositorio --strict-glossary --build
localizador build .\meu-repositorio

# 7. Consultar painel de status, metricas e consumo diario
localizador status .\meu-repositorio
```

## Provedores

Por padrao, a traducao usa o **Ollama local** com o modelo `gemma4:12b`:

```powershell
ollama pull gemma4:12b
ollama list
localizador translate .\meu-repositorio
```

Nenhum texto do repositorio e enviado a um servico externo nesse modo. Para
escolher outro modelo ou host, use `--model nome-do-modelo` ou a variavel
`OLLAMA_HOST`.

Modo demonstrativo (apenas para validar o pipeline sem chamar IA nem gravar na
memoria de traducao):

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

Os arquivos ficam em `.localizador/` (os arquivos originais nunca sao alterados):

- `.localizador/config.json` — pasta de saida (`target`), `ignored_dirs`, `build_command`, `daily_token_budget`, `cost_per_1k_input_tokens`, `cost_per_1k_output_tokens` e `require_approved_glossary`.
- `.localizador/glossary.json` — glossario editavel do projeto.
- `.localizador/translation_memory.json` — memoria contendo apenas traducoes aprovadas.
- `.localizador/state.json` — progresso incremental (retomada apos falhas), pendencias de revisao, erros estruturados e consumo diario de tokens.
- `.localizador/output/` — documentacao traduzida.

## Testes

```powershell
pytest -v
```
