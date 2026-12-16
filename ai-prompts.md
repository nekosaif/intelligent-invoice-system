# AI Prompts

The prompts used to direct the AI coding assistant (Claude Code) through this project, in order.

## 1. Framing the Brief

```text
Here is a take-home brief for an AI document-intelligence system (pasted below).
Before you design anything:

1. Restate what is being asked in your own words: inputs, outputs, users, deliverables.
2. List what the brief implies but does not say (scale, file sizes, failure cases,
   how "correct" will be judged).
3. List the decisions that would change the architecture, and ask me about the one
   that matters most. Ask one question at a time.

Do not write code or a plan yet.

<brief>
...
</brief>
```

```text
Switchable: a cloud provider and a fully local "private mode" behind one interface.
Every test and the evaluation run on local models on my GPU (RTX 4090, 24 GB).
No paid API calls without asking me first. Make the remaining design calls yourself
and state each one with its reason so I can overrule it.
```

## 2. Research

```text
Research the current best options for each part of this system and cite sources
dated within the last six months. Use separate research agents in parallel:

- Document parsing and OCR for scanned invoices (accuracy on receipts and invoices,
  licence, CPU vs GPU, how it fails).
- LLM structured extraction: which local models fit 24 GB at useful quality, which
  cloud model, and how to get schema-valid JSON reliably.
- Embeddings and hybrid search inside Postgres.
- Public labeled datasets for invoices and receipts, and how others measure
  field-level accuracy.
- Architecture and security for a document pipeline: durable background work,
  object storage, sandboxing untrusted files.

For every recommendation give the runner-up and what would make you switch.
Flag anything you could not verify.
```

## 3. Design

```text
Write the design as a spec a senior engineer could build from without asking me
anything. Include: goals, non-goals, the pipeline stage by stage, data model,
API, security and privacy, the evaluation method, and a "caveats" section listing
every limitation you already know about.

For each technology choice: what it is, why, what was rejected and why.
Mark every number that is an estimate as an estimate.
```

```text
Read your spec as a hostile reviewer. Where would this system invent a value?
Where would it lose a document silently? What happens with a 1000-page file, a
scanned page at an angle, a spreadsheet with an odd header, an encrypted PDF,
two copies of the same invoice? Add each answer to the spec or to the caveats.
```

## 4. Implementation Plan

```text
Turn the spec into an implementation plan of tasks, each small enough for one
agent to finish and one reviewer to check. For every task give: the files, the
interfaces it consumes and produces (exact names and types), the failing test to
write first, and the command that proves it passes. Put cross-task contracts
(API shapes, error codes, money format) in one shared contracts file that every
task must follow.
```

## 5. Implementation and Review

Implementer, one per task:

```text
You are implementing Task N of the plan: <one line on where it fits>.

Read first: the task brief (exact requirements), the contracts file, and the
docstrings of every module you call.

Rules:
- Write the failing test first, then the code. Show RED then GREEN.
- Touch only the files listed. If something outside them blocks you, stop and say
  so with the exact error. Do not work around it.
- Use your own test environment. Never touch the shared dev stack.
- No document text in logs, exceptions or workflow arguments.

Report: what you built, each requirement with file:line and its test, test output,
and every concern you have. Be specific about what you did not verify.
```

Reviewer, one per task:

```text
Review Task N. You get the brief, the implementer's report and the diff.
Give two verdicts: does it meet the spec, and is it good code?

Do not trust the report. Probe the risky paths yourself: concurrency, failure
mid-step, malformed input, anything touching money, dates or privacy.
Classify each finding Critical / Important / Minor with file:line, a concrete
failing scenario, and the fix.
```

Milestone reviewer, at each phase boundary:

```text
You are the milestone reviewer for <phase>. Find what is still wrong or fragile
before the next phase builds on it. Run probes: kill the worker mid-file, stop the
database for 45 seconds, upload twelve copies of the same file at once.
End with: sound / sound after a must-fix list / not sound.
```

## 6. Evaluation

```text
Build the evaluation harness. Rules:
- Synthetic data is split into dev (for tuning) and test (held out).
- The test sets run exactly once, after the pipeline is frozen. No tuning after.
- Every number in the report comes from a result file and shows its denominator
  and a 95% interval. Failed documents stay in every denominator.
- Report hallucinations separately: a value where the truth is empty.
- Never pool datasets. Never round in a way that flatters.
```

```text
Do not change anything yet. For each suspected bug, trace three documents value by
value: page text, model output, grounding decision, stored value, truth. Tell me
where each error is born and what fixing it would change on the dev set. Rank the
fixes by how many documents they move out of manual review.
```

```text
Before the final runs, check the harness itself: hand-compute precision and recall
on a three-row example and compare. Check that a failed document cannot vanish
from a denominator.
```

```text
Every headline in SUMMARY.md: show me the result file and the line it comes from.
If a number looks too good or too bad, explain it before it is published.
```
