# Plano de implementacao

## Fase 1 — Fundamentacao

1. Criar CLI e armazenamento JSON.
2. Inventariar formatos suportados.
3. Implementar verificacoes deterministicas basicas.

## Fase 2 — Tradução segura

1. Segmentar Markdown sem alterar codigo, links, ancoras e front matter.
2. Criar placeholders protegidos durante chamadas de IA.
3. Restaurar placeholders e validar a estrutura apos a traducao.

## Fase 3 — Qualidade

1. Aprovar um glossario humano.
2. Reutilizar memoria de traducao.
3. Gerar pendencias de revisao por trecho.
4. Comparar hashes para processar apenas alteracoes.

## Fase 4 — Entrega

1. Configurar comando de build opcional.
2. Gerar metricas por execucao.
3. Documentar fluxo de issue, PR pequeno e declaracao de apoio de IA.

## Tecnologias

- Python 3.10+ e biblioteca padrao.
- CLI `argparse`.
- JSON como formato de configuracao e estado.
- Provedor demo local e API HTTP OpenAI-compatible opcional.
- Git usado pelo usuario para revisar o diff e criar PR.

