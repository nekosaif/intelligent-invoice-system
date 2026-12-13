# Documentation index

Start with the [root README](../README.md) for what the system is, how to run it, the stack and its limits. Each service has its own README next to its code.

## System

| Document | Covers |
|---|---|
| [architecture.md](architecture.md) | Services, networks, the pipeline stage by stage, queues, the failure model, security boundaries |
| [schema.md](schema.md) | The entity-relationship diagram generated from the models by `scripts/erd.py`, and what every table is for |
| [walkthrough-script.md](walkthrough-script.md) | The 6 to 8 minute recording script, on the files `make demo` uploads |

## Features

One page per feature: what it does for you, how it works, its limits, where the code lives and how it is tested. Each page opens with its status, built or planned.

| Page | Covers |
|---|---|
| [upload-and-page-reading.md](features/upload-and-page-reading.md) | Upload, duplicate files, sandboxed inspection, page rendering, OCR, stored lines |
| [document-splitting.md](features/document-splitting.md) | Finding where each invoice starts in a long PDF |
| [ai-extraction.md](features/ai-extraction.md) | The extractor, the Claude and local providers, prompts and schema |
| [grounding-and-confidence.md](features/grounding-and-confidence.md) | Checking each value against the page, the second reader, repair, confidence |
| [validation-and-duplicates.md](features/validation-and-duplicates.md) | Validation rules, duplicate invoices, review routing |
| [spreadsheets.md](features/spreadsheets.md) | Reading registers and line-item sheets without the model touching values |
| [search.md](features/search.md) | Keyword, meaning, hybrid and smart search |
| [cross-verification.md](features/cross-verification.md) | Comparing the invoices of two files |
| [review-and-corrections.md](features/review-and-corrections.md) | The review screen, corrections, approval, concurrent edits, audit |
| [security-and-privacy.md](features/security-and-privacy.md) | What is enforced today, feature by feature; the controls and their tests are in [security.md](security.md) |

## Services and folders

| README | Covers |
|---|---|
| [services/core](../services/core/README.md) | API and worker: modules, pipeline flow, endpoints, roles, configuration, tests |
| [services/parser](../services/parser/README.md) | The sandbox: endpoints, error semantics, limits, hidden-text filter |
| [services/ocr](../services/ocr/README.md) | Page reader engines, rotation recovery, admission limits |
| [web](../web/README.md) | The review app: screens, mock API, checks, API types |
| [eval](../eval/README.md) | Synthetic data, datasets, metrics, running an evaluation |
| [evaluation/REPORT.md](evaluation/REPORT.md) | Measured results (rendered from eval/results/) |
| [evaluation/METHOD.md](evaluation/METHOD.md) | Datasets, metrics, protocol and threats to validity |
| [evaluation/HARDWARE.md](evaluation/HARDWARE.md) | The machine and serving settings the numbers come from |
| [infra](../infra/README.md) | Postgres image, database roles, secrets |

## Reference

| Document | Covers |
|---|---|
| [security.md](security.md) | What leaves the machine, private mode, container lockdown and its exceptions, secrets, image scanning and SBOM, upload limits, the OWASP LLM and API Top 10 tables with the test behind each control, known gaps |
| [stack-verification.md](stack-verification.md) | Every pinned version and licence, and the checks run on Postgres, DBOS, SeaweedFS, the GPU model servers and the CPU reader |
| [design/design-spec.md](design/design-spec.md) | The design: goals, choices and the reasons for them, pipeline, extraction contract, API. It describes the finished system, including parts not built yet |
| [design/contracts.md](design/contracts.md) | Interface contracts between the services and the web app: API shapes, error semantics, concurrency and load rules |
| [design/implementation-plan.md](design/implementation-plan.md) | The implementation plan, step by step |
