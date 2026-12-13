# Test results

Generated 2026-12-13 18:24 UTC by `make test-report` (scripts/test_report.py) from the JUnit XML in this folder. Do not edit by hand.

| Suite | Tests | Passed | Failed | Expected failures | Skipped | Seconds | Status |
|---|---|---|---|---|---|---|---|
| core | 1072 | 1070 | 0 | 0 | 2 | 666.9 | pass |
| parser | 158 | 157 | 0 | 1 | 0 | 42.5 | pass |
| ocr | 39 | 39 | 0 | 0 | 0 | 43.6 | pass |
| web | 182 | 182 | 0 | 0 | 0 | 4.0 | pass |
| e2e-mock | 96 | 96 | 0 | 0 | 0 | 214.9 | pass |
| e2e-stack | 5 | 5 | 0 | 0 | 0 | 37.2 | pass |

Core line coverage (coverage.txt): **92%**.

## Failures

None.

## Expected failures (strict xfail: `scheduled:` a fix is planned, `broken:` none is)

- **parser** `tests.test_hardening::test_tounicode_lie_is_not_a_visible_span`: guaranteed downstream by contracts §7 (core OCR re-check of grounded values)

## Skipped

- **core** `tests.integration.test_hardening::test_security_headers`: DOCINTEL_EDGE_URL unset (no stack to test)
- **core** `tests.integration.test_hardening::test_document_text_never_reaches_logs_or_workflow_tables`: no stack to test

## Slowest tests

- 103.0 s — core `tests.failure.test_failures::test_database_down_45s_mid_run`
- 34.4 s — e2e-stack `e2e/stack/flow.spec.ts::upload → extract → review → correct → approve → search → reconcile`
- 31.9 s — core `tests.failure.test_failures::test_worker_killed_mid_file_resumes_without_rereading_pages`
- 23.9 s — core `tests.integration.test_worker::test_database_outage_mid_run`
- 21.2 s — core `tests.failure.test_failures::test_database_restarted_mid_run`
- 18.3 s — core `tests.failure.test_failures::test_reader_stopped_fails_then_reprocess_completes`
- 15.2 s — e2e-mock `e2e/mock/upload.spec.ts::finished notices stop at the latest 5; the rest collapse into one line with Dismiss all`
- 15.1 s — e2e-mock `e2e/mock/workflow.spec.ts::files: a name filter looks through every file; a finished file is announced`
- 14.8 s — e2e-mock `e2e/mock/upload.spec.ts::dropping several files shows each one's progress, then each reaches Completed`
- 12.5 s — core `tests.failure.test_failures::test_llm_timeout_on_every_attempt`
