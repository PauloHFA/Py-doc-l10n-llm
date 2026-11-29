# Py-doc-l10n-llm — Localizador de Documentação Técnica

[![CI](https://github.com/PauloHFA/Py-doc-l10n-llm/actions/workflows/ci.yml/badge.svg)](https://github.com/PauloHFA/Py-doc-l10n-llm/actions/workflows/ci.yml)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)
![Zero Dependencies](https://img.shields.io/badge/dependencies-stdlib%20only-brightgreen.svg)

**Py-doc-l10n-llm** (`localizador`) é uma ferramenta de linha de comando em **Python 3.10+ (sem dependências externas)** para traduzir e manter documentação técnica open source do inglês para **português brasileiro (pt-BR)** com qualidade editorial, segurança estrutural e revisão humana rastreável.

---

## Por que este projeto existe?

Pull requests gigantes gerados por tradução automática sem revisão costumam ser recusados em projetos open source — além de quebrarem blocos de código, links, âncoras, front matter e terminologia.

Em vez de um "tradutor em massa", o `localizador` funciona como uma **linha de produção assistida por IA sob responsabilidade humana**:

- **A IA faz o trabalho pesado:** rascunho contextualizado, auditoria de qualidade, retradução (*back-translation*) e passada de estilo.
- **Proteções determinísticas garantem integridade:** código, URLs, tags HTML/JSX, diretivas e placeholders nunca ficam expostos ao modelo.
- **Você controla a qualidade:** aprova o glossário, revisa/edita os trechos, valida o build do projeto e abre PRs pequenos com transparência sobre o uso de IA.
- **Os arquivos originais nunca são sobrescritos:** toda saída é gerada separadamente em `.localizador/output/` e só vai para a pasta de tradução quando você executar `export`.

---

## Visão geral do pipeline

```text
triage  ──▶  init  ──▶  glossary (--extract / --learn / --approve)
                            │
                            ▼
             translate (--dry-run / ollama / api / demo)
                            │
                            ▼
             audit (--backtranslate / --style / --apply)
                            │
                            ▼
             review (--approve / --edit / --reject / --retranslate)
                            │
                            ▼
             check (--strict-glossary / --build)  ──▶  export  ──▶  pr
```

---

## Formatos suportados

| Formato | Extensão | O que é protegido automaticamente | Validação determinística (`check`) |
|---|---|---|---|
| **Markdown** | `.md` | Front matter YAML (LF/CRLF), cercas `` ``` `` e `~~~`, inline code, links/URLs, autolinks, âncoras `{#id}`, comentários e tags HTML | Multiconjunto (`Counter`) de itens protegidos, vazamento de `__LOC_####__`, contagem de cercas |
| **MDX** | `.mdx` | Tudo do Markdown + `import`/`export`, comentários `{/* ... */}`, tags com ponto (`<Tabs.Item>`) e expressões JSX `{...}` | Mesmas garantias do Markdown incluindo imports, exports e JSX |
| **Docusaurus / i18n JSON** | `.json` | Chaves, metadados `"description"`, placeholders `{var}`, `{{var}}`, `%s`, tags HTML e URLs (traduz somente `"message"` ou folhas textuais) | JSON válido, estrutura de chaves e `"description"` intactos, placeholders preservados |
| **Gettext PO** | `.po` | Cabeçalho (`msgid ""`), comentários, `msgctxt`, escapes `\"`/`\n`, especificadores `%s`/`%(nome)s` e `{var}` | Lista de `msgid` intacta e placeholders preservados em `msgstr` |
| **reStructuredText** | `.rst` | `.. code-block::`, diretivas, opções `:op:`, literais `` ``...`` ``, `:roles:`, substituições `\|var\|` e URLs; expande sublinhados de títulos automaticamente | Itens protegidos intactos e sublinhados de título com comprimento válido |

> **Nota sobre inventário:** o `init` ignora automaticamente pastas não documentais (`.git`, `node_modules`, `.venv`, `dist`, `build`, `*.egg-info`, etc.) e filtra `.json` apenas para arquivos de localização (`i18n/`, `locales/`, `code.json`, `current.json`), evitando tocar em `package.json` ou `tsconfig.json`.

---

## Instalação e pré-requisitos

- **Python 3.10 ou superior** (Windows PowerShell, Linux ou macOS)
- **Para tradução 100% local (padrão):** [Ollama](https://ollama.com/) instalado e em execução com o modelo `gemma4:12b`:
  ```powershell
  ollama pull gemma4:12b
  ollama list
  ```
- **Ou um provedor OpenAI-compatible** (opcional, via variáveis de ambiente)

### Instalando o pacote em modo editável

```powershell
git clone https://github.com/PauloHFA/Py-doc-l10n-llm.git
cd Py-doc-l10n-llm
python -m pip install -e .
localizador --help
```

---

## Guia passo a passo

### 0. Triagem do repositório alvo (antes de começar)
Verifica se o projeto já possui infraestrutura de i18n, qual licença utiliza, se há restrições ou regras sobre IA em `CONTRIBUTING.md`/`README.md` e sugere o menor documento para um primeiro PR:

```powershell
localizador triage .\repositorio-alvo
```

### 1. Inicializar o projeto
Cria `.localizador/` e gera o inventário de documentação (reexecutar `init` atualiza o inventário sem sobrescrever glossário, memória ou progresso — use `--force` apenas se quiser resetar):

```powershell
localizador init .\repositorio-alvo
```

### 2. Preparar e aprovar o glossário
Extraia termos recorrentes da documentação original, aprenda termos/memória/estilo de traduções pt-BR já existentes (quando houver), ajuste manualmente e aprove:

```powershell
localizador glossary .\repositorio-alvo --extract
localizador glossary .\repositorio-alvo --learn
localizador glossary .\repositorio-alvo --add "webhook=webhook"
# Edite .localizador/glossary.json conforme necessário e depois aprove:
localizador glossary .\repositorio-alvo --approve
```

### 3. Estimar tokens e custo antes de traduzir (`--dry-run`)
Calcula quantos arquivos/trechos serão processados, quantos vêm da memória de tradução, tokens estimados e se cabe no `daily_token_budget`:

```powershell
localizador translate .\repositorio-alvo --dry-run
```

### 4. Traduzir (todo o inventário ou arquivos específicos)
Cada trecho é enviado com o título real da página, os trechos vizinhos (anterior e posterior) e o glossário. O progresso é salvo incrementalmente a cada trecho (`in_progress`) para retomada segura em caso de falha ou limite diário:

```powershell
# Traduzir uma única página (recomendado para PRs pequenos)
localizador translate .\repositorio-alvo --file docs/quickstart.md --require-approved-glossary

# Traduzir todo o inventário usando outro modelo local do Ollama
localizador translate .\repositorio-alvo --model qwen3.6:latest
```

### 5. Revisão em camadas com IA (`audit`)
Executa auditoria estruturada (pode usar um modelo diferente do tradutor), retradução de volta para inglês (`--backtranslate`), checagem e polimento de estilo pt-BR (`--style`, evitando uso de "tu" ou preâmbulos de IA) e aplicação segura das sugestões (`--apply`):

```powershell
localizador audit .\repositorio-alvo --backtranslate --style --file docs/quickstart.md
localizador audit .\repositorio-alvo --model outro-modelo --style --apply
```

### 6. Revisão humana (`review`)
Somente trechos **aprovados** ou **editados manualmente** entram na `translation_memory.json`. Editar ou retraduzir reconstrói automaticamente o arquivo de saída preservando a formatação exata:

```powershell
localizador review .\repositorio-alvo --status pending
localizador review .\repositorio-alvo --approve <ID>
localizador review .\repositorio-alvo --edit <ID> --text "Texto corrigido em pt-BR."
localizador review .\repositorio-alvo --reject <ID>
localizador review .\repositorio-alvo --retranslate --provider ollama
```

### 7. Validação determinística e build do projeto (`check` e `build`)
Valida integridade estrutural, aderência ao glossário e, se configurado em `config.json`, executa o build real da documentação (`docusaurus build`, `mkdocs build`, `sphinx-build`, etc.):

```powershell
localizador check .\repositorio-alvo --strict-glossary --build
localizador build .\repositorio-alvo
```

### 8. Exportar arquivos aprovados, ver status e gerar descrição do PR
Por padrão, `export` copia **somente arquivos 100% aprovados e sem erros** e bloqueia sobrescrita da raiz do repositório:

```powershell
localizador export .\repositorio-alvo --dest i18n/pt-BR --dry-run
localizador export .\repositorio-alvo --dest i18n/pt-BR --file docs/quickstart.md
localizador status .\repositorio-alvo
localizador pr .\repositorio-alvo --file docs/quickstart.md --output PR_DESCRIPTION.md
```

---

## Referência rápida de comandos

| Comando | Finalidade | Principais flags |
|---|---|---|
| `triage <repo>` | Analisa viabilidade de localização (i18n, licença, política de IA) | — |
| `init <repo>` | Inicializa `.localizador/` e inventaria documentos | `--force` |
| `glossary <repo>` | Lista, extrai, aprende de pt-BR existente, edita e aprova glossário | `--extract`, `--learn`, `--learn-from`, `--add`, `--approve` |
| `translate <repo>` | Traduz documentos com proteção estrutural e retomada incremental | `--provider`, `--model`, `--file`, `--dry-run`, `--require-approved-glossary` |
| `audit <repo>` | Revisão em camadas por IA (auditoria, retradução, estilo pt-BR) | `--provider`, `--model`, `--file`, `--status`, `--backtranslate`, `--style`, `--apply` |
| `review <repo>` | Revisão humana de trechos e gestão da memória de tradução | `--approve`, `--reject`, `--edit`, `--text`, `--retranslate`, `--status`, `--file` |
| `check <repo>` | Checagem determinística de estrutura, placeholders e glossário | `--strict-glossary`, `--build` |
| `build <repo>` | Executa o comando de build da documentação | `--command` |
| `export <repo>` | Exporta arquivos aprovados para a pasta destino (ex.: `i18n/pt-BR`) | `--dest`, `--file`, `--include-pending`, `--dry-run` |
| `pr <repo>` | Gera descrição pronta de PR em Markdown com transparência de IA | `--file`, `--output` |
| `status <repo>` | Painel consolidado de progresso, erros, tokens, custo e build | — |

---

## Provedores e variáveis de ambiente

### 1. Ollama local (padrão — privacidade total)
Nenhum dado sai da sua máquina.

| Variável | Padrão | Descrição |
|---|---|---|
| `OLLAMA_HOST` | `http://127.0.0.1:11434` | Endereço da instância Ollama |
| `OLLAMA_NUM_CTX` | `4096` | Tamanho da janela de contexto (evita alocação excessiva em CPU/RAM) |

### 2. API OpenAI-compatible (`--provider api`)

```powershell
$env:LOCALIZADOR_API_BASE = "https://api.exemplo.com/v1"
$env:LOCALIZADOR_API_KEY  = "sua-chave"
$env:LOCALIZADOR_MODEL    = "nome-do-modelo"
localizador translate .\repositorio-alvo --provider api
```

### 3. Modo demonstrativo (`--provider demo`)
Não chama nenhum modelo nem grava na memória de tradução; útil para validar o pipeline e testar proteção de arquivos:

```powershell
localizador translate .\repositorio-alvo --provider demo
```

---

## Configuração (`.localizador/config.json`)

Todos os metadados ficam isolados dentro de `.localizador/`:

- `config.json` — parâmetros do projeto
- `inventory.json` — arquivos inventariados por formato
- `glossary.json` — glossário editável do projeto
- `translation_memory.json` — apenas trechos aprovados por revisão humana ou aprendidos de pt-BR existente
- `state.json` — hashes, checkpoints (`in_progress`), fila de revisão, auditorias, erros estruturados e consumo diário de tokens
- `output/` — arquivos traduzidos

Exemplo de `config.json`:

```json
{
  "source": "C:\\projetos\\meu-repo",
  "target": "C:\\projetos\\meu-repo\\.localizador\\output",
  "supported_extensions": [".md", ".mdx", ".rst", ".po", ".json"],
  "ignored_dirs": [".git", ".localizador", ".venv", "build", "dist", "node_modules"],
  "build_command": "mkdocs build --strict",
  "daily_token_budget": 250000,
  "cost_per_1k_input_tokens": 0.0,
  "cost_per_1k_output_tokens": 0.0,
  "require_approved_glossary": true
}
```

---

## Estrutura do repositório

```text
src/localizador_doc/
├── cli.py        # Comandos da CLI, orquestração, orçamento e retomada incremental
├── formats.py    # Adaptadores multi-formato (.md, .mdx, .json, .po, .rst)
├── markdown.py   # Proteção/restauração de placeholders e segmentação Markdown
├── glossary.py   # Extração de termos, aprendizado pt-BR e checagem de glossário
├── provider.py   # Clientes Ollama local, API OpenAI-compatible, demo e retry
├── reviewer.py   # Auditoria por IA, retradução e checagem/polimento de estilo pt-BR
├── pr.py         # Triagem de repositórios e gerador de descrição de PR
└── storage.py    # Leitura e escrita atômica de JSON

tests/            # 52 testes unitários (~90% de cobertura)
docs/             # Requisitos (requirements.md) e plano de implementação
PENDENCIAS.md     # Roadmap futuro e itens ainda não implementados
```

---

## Testes

```powershell
pytest -v
pytest --cov=localizador_doc --cov-report=term-missing
```

Os testes também rodam automaticamente via **GitHub Actions** (`.github/workflows/ci.yml`) em **Ubuntu e Windows** para Python 3.10, 3.11 e 3.12.

---

## Boas práticas para contribuir em projetos Open Source

1. Rode `localizador triage` e verifique `CONTRIBUTING.md` antes de traduzir.
2. Abra uma *issue* perguntando aos mantenedores se aceitam traduções assistidas por IA com revisão humana.
3. Comece pequeno (glossário ou 1 página via `--file`), revise os trechos e valide o build.
4. Use `localizador pr` para incluir declaração transparente do fluxo utilizado.

Para ver ideias e evoluções futuras ainda não implementadas, consulte [PENDENCIAS.md](PENDENCIAS.md).
