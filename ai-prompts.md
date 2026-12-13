# How This Project Was Built with AI

This file shows how an experienced AI engineer drives a coding assistant, here Claude Code, from a brief to a finished system. It is not a transcript. Our real session ran long and untidy, so what follows keeps only the prompts that mattered.

Each prompt appears the way we would hand it to an AI today. Next to it sit the questions a good assistant should ask back, together with the answers that shaped this build.

One pattern sits under every prompt. State the outcome and the reason for it, and give the constraints the model cannot guess. Make it ask before it builds. Never accept a claim that lacks a test or a number.

## 1. Frame the Job Before Any Code

The first prompt hands over the brief and asks for understanding rather than a solution.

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

A good assistant comes back with things the brief only hints at. In this project there were three.

- A 1000 page PDF almost always holds many invoices. Splitting documents is therefore a real component with its own error rate.
- Cross verification of PDF against PDF and PDF against Excel appears in the scenario. It appears in none of the numbered tasks.
- Reporting actual accuracy needs a labeled dataset. The brief supplies none.

Then the assistant asks the question that shapes the most. Here it concerned where documents may go. The options were a cloud model, a local model or both. Our answer follows.

```text
Switchable: a cloud provider and a fully local "private mode" behind one interface.
Every test and the evaluation run on local models on my GPU (RTX 4090, 24 GB).
No paid API calls without asking me first. Make the remaining design calls yourself
and state each one with its reason so I can overrule it.
```

The last sentence matters most. The assistant can move without stalling, and every decision stays visible and reversible.

## 2. Research Before Choosing Models

Model and library choices go stale within months. We therefore ask for research with sources rather than trusting the memory of the model.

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

The results changed real decisions. A popular object store had archived its community edition, so the design switched to SeaweedFS. A licence change in Redis moved background work into Postgres. Training data tends to get facts like these wrong.

## 3. Write the Design Down and Argue with It

```text
Write the design as a spec a senior engineer could build from without asking me
anything. Include: goals, non-goals, the pipeline stage by stage, data model,
API, security and privacy, the evaluation method, and a "caveats" section listing
every limitation you already know about.

For each technology choice: what it is, why, what was rejected and why.
Mark every number that is an estimate as an estimate.
```

We read the result as we would read a design document from a colleague. After the first draft, the next prompt is always a version of the following.

```text
Read your spec as a hostile reviewer. Where would this system invent a value?
Where would it lose a document silently? What happens with a 1000-page file, a
scanned page at an angle, a spreadsheet with an odd header, an encrypted PDF,
two copies of the same invoice? Add each answer to the spec or to the caveats.
```

That review produced the most important idea in this design. Each answer must cite the page lines behind it. A deterministic check then refuses any value absent from those lines, so grounding replaces the word of the model with evidence from the page.

## 4. Turn the Design into Small Testable Tasks

```text
Turn the spec into an implementation plan of tasks, each small enough for one
agent to finish and one reviewer to check. For every task give: the files, the
interfaces it consumes and produces (exact names and types), the failing test to
write first, and the command that proves it passes. Put cross-task contracts
(API shapes, error codes, money format) in one shared contracts file that every
task must follow.
```

The contracts file earned its place. Several agents built in parallel, and the bugs that survive sit mostly at the seams between their work.

## 5. Build with One Implementer and One Reviewer per Task

Each task goes to a fresh agent with a brief like this one.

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

A different agent then reviews the work. That reviewer never sees our opinion of it.

```text
Review Task N. You get the brief, the implementer's report and the diff.
Give two verdicts: does it meet the spec, and is it good code?

Do not trust the report. Probe the risky paths yourself: concurrency, failure
mid-step, malformed input, anything touching money, dates or privacy.
Classify each finding Critical / Important / Minor with file:line, a concrete
failing scenario, and the fix.
```

Every critical or important finding returns to the same implementer as a written fix list. A short review of the fix alone follows. Nearly every task in this project needed at least one round. The reviews caught real bugs. One let a duplicate invoice be approved twice. Another made a worker restart forever after a version change. A third merged an invoice into the credit note that followed it.

At each phase boundary a stronger model reviews the whole phase rather than one task.

```text
You are the milestone reviewer for <phase>. Find what is still wrong or fragile
before the next phase builds on it. Run probes: kill the worker mid-file, stop the
database for 45 seconds, upload twelve copies of the same file at once.
End with: sound / sound after a must-fix list / not sound.
```

## 6. Keep the Evaluation Honest

AI assisted projects most often fool their authors at this stage. The prompts here mostly say what the assistant must not do.

```text
Build the evaluation harness. Rules:
- Synthetic data is split into dev (for tuning) and test (held out).
- The test sets run exactly once, after the pipeline is frozen. No tuning after.
- Every number in the report comes from a result file and shows its denominator
  and a 95% interval. Failed documents stay in every denominator.
- Report hallucinations separately: a value where the truth is empty.
- Never pool datasets. Never round in a way that flatters.
```

Our first run looked bad. Fixing things and rerunning the test set was tempting, but it would have turned held-out data into tuning data. A better prompt asked for a diagnosis first.

```text
Do not change anything yet. For each suspected bug, trace three documents value by
value: page text, model output, grounding decision, stored value, truth. Tell me
where each error is born and what fixing it would change on the dev set. Rank the
fixes by how many documents they move out of manual review.
```

Most errors came from the pipeline rather than the model. Table columns reached it badly laid out. Grounding looked for the currency code in the wrong place. The model read US dates with the day first. A visible column separator alone took fully correct line items from 18% to 100%. That probe covered 12 development invoices and 720 rows. A larger model would not have fixed this.

Two more evaluation prompts kept wrong numbers out of the report.

```text
Before the final runs, check the harness itself: hand-compute precision and recall
on a three-row example and compare. Check that a failed document cannot vanish
from a denominator.
```

```text
Every headline in SUMMARY.md: show me the result file and the line it comes from.
If a number looks too good or too bad, explain it before it is published.
```

The second prompt exposed a reconciliation score of 0 out of 24 as a harness bug. The client had read the wrong field. It also showed that three duplicates in a public dataset were identical images inside the dataset itself.

## 7. Questions a Good Assistant Should Ask

A good assistant raises the following points. Written replies outlast the session, so each one is answered in text.

- **Data Location:** Documents may go to the cloud or stay local. The answer was both, switchable, with tests local only.
- **Hardware:** Tests and the evaluation ran on one RTX 4090. Two more machines later ran evaluation sets in parallel.
- **Scope:** Multi tenant isolation, single sign on, antivirus scanning and redaction were out of scope.
- **Brief Versus Practice:** Good practice wins and the README documents each departure. Postgres replaced Redis and a separate vector database.
- **Uncertain Values:** The field stays empty and goes to review. The model never guesses.
- **Calibration:** Confidence coefficients stay hand set until a fit passes sign checks. No fit passed, and the report says so.
- **Milestone Evidence:** Each milestone shows test results, the verdict of a reviewer and the open risks.

## 8. What to Check by Hand

AI writes most of the code and documents in a project like this. Engineering work then moves toward deciding, reviewing and verifying what the assistant produced, which takes less typing and more judgment. Four areas need it.

- **Decisions:** Each ruling the assistant made is logged with its reason and its cost if wrong. That log makes the review quick.
- **Running System:** Open the application in a real browser at desktop and phone sizes.
- **Headline Numbers:** Trace each published number back to its result file.
- **Silent Failure Paths:** Inspect every place a value could be invented or a document lost. Grounding, review routing and the failure tests live there.

## Reusable Prompt Patterns

These patterns proved useful enough to become our defaults for every new project.

- **Ask Before Building:** End the first prompt with a request for the single most important question.
- **State the Call and the Reason:** The assistant moves fast while every decision stays reviewable.
- **Failing Test First:** This is the cheapest guard against confident wrong code.
- **Hostile Review with Probes:** Reviews that only read code miss most real bugs.
- **Trace Value by Value:** A trace before any fix stops work on the wrong problem.
- **File Behind Every Number:** This is the only reliable cure for flattering metrics.
