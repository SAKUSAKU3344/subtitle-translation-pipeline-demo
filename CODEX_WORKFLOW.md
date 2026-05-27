# Codex Workflow

This workflow shows how Codex can assist with a short-drama subtitle localization pipeline.

## Codex Responsibilities

Codex is used for judgment-heavy work:

- reading project state
- checking subtitle/video context
- helping refine character relationships and glossary terms
- turning Chinese short-drama entities into natural Japanese-localized equivalents
- preparing translation payloads
- reviewing QA output

The deterministic file operations are handled by Python scripts.

## Demo Commands

```powershell
py -3.13 subtitle_pipeline.py --project .\projects\demo_short_drama status
py -3.13 subtitle_pipeline.py --project .\projects\demo_short_drama extract
py -3.13 subtitle_pipeline.py --project .\projects\demo_short_drama merge
py -3.13 subtitle_pipeline.py --project .\projects\demo_short_drama replace
py -3.13 subtitle_pipeline.py --project .\projects\demo_short_drama payload
py -3.13 subtitle_pipeline.py --project .\projects\demo_short_drama split
py -3.13 subtitle_pipeline.py --project .\projects\demo_short_drama check
```

## Localization Principle

The goal is not literal machine translation.

The story should read as if it naturally happens in Japan:

- Chinese names become natural Japanese names
- titles and forms of address follow Japanese relationship logic
- companies, schools, institutions, and events become plausible Japanese equivalents
- money is converted to yen when needed
- hierarchy, pressure, reversal, and short-drama emotional beats are preserved

This is the part where domain experience matters more than simply calling an API.
