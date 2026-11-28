# Requisitos

## Objetivo

Criar uma linha de producao assistida por IA para traducao humana e segura de
documentacao tecnica open source para pt-BR, com revisoes pequenas e rastreaveis.

## Requisitos funcionais

| ID | Requisito |
|---|---|
| RF-01 | Inicializar um projeto a partir de um repositorio local. |
| RF-02 | Detectar Markdown, MDX, reStructuredText, `.po` e JSON do Docusaurus. |
| RF-03 | Segmentar documentos sem alterar blocos de codigo, links, ancoras e front matter. |
| RF-04 | Permitir aprovacao humana de um glossario pt-BR. |
| RF-05 | Reutilizar traducoes aprovadas por uma memoria de traducao. |
| RF-06 | Traduzir trechos com titulo da pagina, contexto vizinho e glossario. |
| RF-07 | Executar verificacao deterministica de estrutura e protecao de conteudo. |
| RF-08 | Marcar trechos para revisao humana e registrar status aprovado/reprovado. |
| RF-09 | Gerar metricas de arquivos processados, custos e falhas. |
| RF-10 | Executar o build do projeto, quando houver comando configurado. |
| RF-11 | Produzir saida em uma pasta separada, sem substituir o original. |
| RF-12 | Reprocessar somente arquivos alterados em execucoes posteriores. |

## Requisitos nao funcionais

| ID | Requisito |
|---|---|
| RN-01 | Funcionar em Windows PowerShell com Python 3.10+. |
| RN-02 | Nao enviar dados sem configuracao explicita de um provedor. |
| RN-03 | Expirar ou bloquear execucoes quando o limite diario de custos for excedido. |
| RN-04 | Retomar execucoes apos falhas sem perder progresso. |
| RN-05 | Registrar erros com identificacao do arquivo e trecho. |
| RN-06 | Preservar a estrutura Markdown valida da saida. |
| RN-07 | Usar formatos JSON/Markdown simples e auditaveis. |

## Criterios de aceite do MVP

- `init` cria o projeto e inventaria formatos suportados.
- `glossary` gera um glossario inicial editavel.
- `translate --provider demo` gera uma traducao demonstravel sem chamada externa.
- `check` detecta alteracao de conteudo protegido.
- `review` apresenta pendencias e aceita apenas IDs existentes.
- Arquivos originais permanecem intactos.
- Testes unitarios cobrem segmentacao, protecao e memoria.

