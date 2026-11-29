# Pendências e Evoluções Futuras

Todas as **4 fases** previstas em [docs/implementation-plan.md](docs/implementation-plan.md) e todos os requisitos funcionais e não funcionais (`RF-01` a `RF-12` e `RN-01` a `RN-07`) de [docs/requirements.md](docs/requirements.md) já estão implementados e cobertos por testes (**52 testes passando**, ~90% de cobertura).

Este documento registra com transparência o que **ainda não foi implementado** — limitações conhecidas, melhorias de experiência e evoluções planejadas para versões futuras.

---

## 1. Manutenção contínua e reprocessamento inteligente

- [ ] **Atualização automática de inventário no `translate`:** hoje, quando novos arquivos são adicionados ou removidos do repositório após o `init`, é necessário rodar `localizador init <repo>` novamente (operação segura/idempotente) ou informar `--file`. Falta sincronizar o inventário automaticamente ou oferecer uma flag `--refresh-inventory`.
- [ ] **Comando `sync` / manutenção baseada em `git diff`:** detectar alterações apenas nos trechos modificados entre commits do repositório upstream e gerar automaticamente um relatório ou lote de atualização para traduções existentes.
- [ ] **Busca aproximada (*fuzzy match*) na memória de tradução:** hoje a `translation_memory.json` faz correspondência exata por trecho. Falta sugerir correspondências próximas (ex.: frases com 85%+ de similaridade) como referência no prompt do modelo.

---

## 2. Cobertura avançada de sintaxes de documentação

- [ ] **Formas plurais em Gettext PO (`.po`):** entradas com `msgid_plural` e `msgstr[0]` / `msgstr[1]` são preservadas intactas atualmente, mas ainda não são traduzidas automaticamente.
- [ ] **Blocos literais implícitos em reStructuredText (`.rst`):** blocos de código introduzidos apenas por `::` ao final de um parágrafo (sem diretiva explícita `.. code-block::`) ainda precisam de proteção dedicada para blocos indentados subsequentes.
- [ ] **ICU MessageFormat complexo em JSON do Docusaurus:** expressões aninhadas com chaves múltiplas (ex.: `{count, plural, one {# item} other {# items}}`) precisam de parser específico para traduzir os ramos internos sem quebrar a sintaxe ICU.
- [ ] **Tabelas Markdown complexas e notas de rodapé:** validação determinística dedicada para contagem de colunas de tabelas (`| a | b |`) e referências de notas de rodapé (`[^1]`).

---

## 3. Revisão humana e experiência na CLI (UX)

- [ ] **Modo interativo de revisão (`review --interactive`):** hoje a revisão é feita por subcomandos com ID (`--approve`, `--edit`, `--reject`). Um modo interativo no terminal com navegação por trecho, diff lado a lado e atalhos (`a` aprovar, `e` editar, `r` rejeitar, `p` pular) reduziria bastante o atrito humano.
- [ ] **Barra de progresso em tempo real:** exibir progresso (`[3/20] docs/guide.md — trecho 2/5`) durante lotes grandes de `translate` e `audit` com Ollama ou APIs remotas.
- [ ] **Exportação de relatórios de métricas (JSON/CSV/HTML):** gerar relatório histórico por execução (custo por página, taxa de aprovação em auditoria, erros encontrados) para acompanhamento de portfólio e projetos contínuos.

---

## 4. Provedores, performance e prompts

- [ ] **Processamento concorrente com controle de taxa (*rate limiting*):** tradução e auditoria rodam de forma sequencial hoje. Para APIs remotas, adicionar fila com `--workers N` e limite de requisições por minuto aceleraria projetos grandes.
- [ ] **Exemplos *few-shot* automáticos a partir do aprendizado pt-BR:** hoje `glossary --learn` extrai memória, termos e preferência `você`/`tu`, mas ainda não injeta automaticamente 2–3 exemplos de estilo real do repositório no prompt de tradução.
- [ ] **Provedores nativos adicionais:** suporte direto às APIs nativas de Anthropic e Google Gemini (além de Ollama local e endpoints OpenAI-compatible).

---

## 5. Integração Git / GitHub (entrega)

- [ ] **Clonagem direta por URL:** aceitar URL Git no `triage` e no `init` (clonando automaticamente em uma pasta de trabalho configurável).
- [ ] **Abertura assistida de PR (opcional):** criar branch dedicada, copiar arquivos via `export` e abrir PR em modo rascunho (*draft*) via GitHub CLI (`gh pr create`) usando a saída de `localizador pr`.
- [ ] **Rastreamento de PRs de portfólio:** registrar PRs abertos/mesclados e taxa de aceitação por repositório para compor métricas públicas.
