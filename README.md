# Case Study Engine

A human-in-the-loop, multi-agent pipeline that reads a messy project folder (emails, meeting transcripts, a contract,
requirements, change requests, data exports, images) and produces a case study that is **true, traceable, anonymised and
approvable**.

The hard part is not the writing. It is working out what was really promised, what was delivered, which numbers are true,
and what caused the results.

## What one run produces
1. **Story spine:** a dated timeline from first contact to today. Every row cites file, line and exact quote.
2. **Results sheet:** for every result, the definition, baseline, window, method, target and met / not met, with the calculation shown, contributors other than the vendor, and conflicting sources (which one was used and why).
3. **Exposure report:** every identifying detail, alone or in combination with public information, with the contract clause behind it and a safe replacement.
4. **Case study:** one fact base told three ways (gatekeeper, user, buyer), plus a note the champion can forward.
5. **Media pack:** at least 3 assets drawn only from verified numbers, re-scanned for identifying details, with illustrations labelled.
6. **Approval request:** a message plus a one-page sheet addressed along the contract's route, with options, a change log and the reply date.

## How it works
```
library/ -> A0 Ingest -> A1 Rulebook (contract first) -> A2 Fact extractor -> A3 Reconciler
         -> A4 Timeline -> A5 Metrics (+ calc.py) -> A6 Exposure -> [H1: a person approves]
         -> A7 Writer -> A8 Media -> A9 Approval -> A10 Claim verifier -> [H2: a person approves] -> outbox/
```
- **Contract first:** the rulebook agent runs before any other agent, and the run fails if the log shows otherwise.
- **No untraceable claims:** every sentence cites a ledger fact (file + line + quote) or a calculation. The verifier deletes anything else and logs it to `refusal_log.json`.
- **No arithmetic by the model:** the model only picks a function and its inputs. `engine/calc.py` computes on the raw data and logs the function, inputs, filter, rows used and result to `calc_log.json`.
- **Two human gates:** each approval names a person and records a hash of the exact files. Any later edit cancels it, and H2 must build on a still-valid H1. Export fails closed.
- **Portable:** nothing project-specific lives in `engine/` or `prompts/`. File types are classified from content, KPIs come from whatever requirements document exists, and rules from whatever contract exists.

Each AI agent's instructions are in `prompts/<agent>.md`, and every prompt change is logged in `prompts/CHANGELOG.md`.

## Run it
```bash
python -m venv .venv && .venv/Scripts/pip install -r requirements.txt     # Python 3.11+
# put your model API key(s) in .env (see engine/llm.py)
.venv/Scripts/streamlit run ui/app.py
```
In the app, open **Start a new project** in the sidebar, then give a run id and either a project folder or a .zip.
The chain runs until H1. Review and approve, and it continues to H2. After H2, export.

Command line: `python -m engine.orchestrator --run-id my_run --library path/to/project_folder`

## Tests
`python -m pytest -q`. They run offline: the model is replaced by stubs, and a synthetic library in `tests/fixtures/` is used for
the end-to-end portability test. Tests that need a real analysed run are skipped when none is present.

## Confidentiality
This repository contains the engine only. The project library it was built on is confidential and is **not** included,
nor is any run output. Identifying values that appeared in test data were replaced with made-up ones.
