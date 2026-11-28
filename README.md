# Localizador de Documentacao Tecnica

MVP de linha de comando para traduzir documentacao tecnica do ingles para pt-BR
com revisao humana, glossario e protecao automatica de estrutura.

## Uso

```powershell
python -m pip install -e .
localizador init .\meu-repositorio
localizador glossary .\meu-repositorio
localizador translate .\meu-repositorio
localizador review .\meu-repositorio
localizador check .\meu-repositorio
```

Por padrao, a traducao usa o Ollama local com o modelo `gemma4:12b`. Instale e
inicie o Ollama, baixe o modelo com `ollama pull gemma4:12b` e confirme com
`ollama list`. Nenhum texto do repositorio e enviado a um servico externo nesse
modo. Para escolher outro modelo ja instalado, use `--model nome-do-modelo`.

O modo demonstrativo nao traduz; ele serve apenas para testar o pipeline:

```powershell
localizador translate .\meu-repositorio --provider demo
```

Para usar um provedor OpenAI-compatible:

```powershell
$env:LOCALIZADOR_API_KEY = "..."
$env:LOCALIZADOR_API_BASE = "https://api.exemplo.com/v1"
$env:LOCALIZADOR_MODEL = "modelo"
localizador translate .\meu-repositorio --provider api
```

O arquivo `.localizador/config.json` guarda os parametros do projeto. O glossario
fica em `.localizador/glossary.json`, a memoria em
`.localizador/translation_memory.json` e o estado em `.localizador/state.json`.

