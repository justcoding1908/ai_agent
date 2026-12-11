# Process on one page: from project closure to published proof

**Goal:** a case study the buyer believes and the client's finance and legal teams sign, in about 30 minutes of vendor effort per project, without anyone chasing for permission by WhatsApp.

| Step | Who | What happens | Record kept |
|---|---|---|---|
| 1. Trigger | Delivery manager | Opens a *case request* in the tracker when a milestone is accepted (acceptance certificate signed, or a QBR with an accepted result). The request names the project folder and the client's approvers from the contract. | Tracker ticket, date opened |
| 2. Run the engine | Marketing ops | `python -m engine.orchestrator --run-id <project>`. The contract is read first (rules.json), then facts, conflicts, timeline, results, exposure. The run stops by itself at **H1**. | `run_log.jsonl`, `llm_log.jsonl` (model, prompt version, key slot), `calc_log.json`, `refusal_log.json` |
| 3. **H1** (about 1 day) | Delivery lead | Reads the story spine, results sheet and exposure report in the Streamlit screen (conflicts, refused claims, anything marked NEEDS REVIEW). Approves, or rejects with notes and the stage re-runs. | `approvals.jsonl`: gate, named person, notes, hash of every file approved |
| 4. Write and check | Engine | Three reader versions, champion note, three or more media assets, approval message and sheet. The claim verifier deletes every sentence that lacks a citation, repeats a refused claim, shows a number its sources do not contain, or carries an identifying string. | `verified.json`, `claims.json`, removed sentences in `refusal_log.json` |
| 5. **H2** | Account owner (vendor-side Legal spot-checks) | Approves the exact pack. Any edit after approval cancels the approval (hash lock). | `approvals.jsonl` |
| 6. Send | Account owner | Export copies the pack to `outbox/`. Sent to the client's **Corporate Communications, Legal in copy** (never the plant head alone, never WhatsApp): exact text, every image, a numbers table, a change log, options (anonymised / named / internal only), reply date = 10 business days after a complete pack. | Export manifest with file hashes; sent date logged |

**On a "yes":** publish only the approved version. The export is hash-locked; consent expiry is recorded.
**On a "no":** park the pack as *internal sales use only*; offer one narrower version (for example anonymised, or wait for a milestone the client names); log the reason. No further chasing.
**On edits from the client:** apply them, re-run the claim verifier on the edited text, re-approve at H2, resend.
**On a later change of mind:** the client may withdraw by written notice at any time; the vendor stops new use within 30 days. A *withdrawal register* lists every live asset, its approval and its expiry; a quarterly check unpublishes anything withdrawn or expired.

**At 50 projects a year:** one engine, one config per project (contract and requirements come from that project's own files; only wording for the media assets is project config). Case requests queue in the tracker; marketing ops runs a monthly batch; H1/H2 owners get a weekly digest. Success is measured by time to approval, approval rate, and the share of runs where the verifier removed nothing at H2. Each run's records (run id, inputs hash, models, prompt versions, approvals, approved file hashes) make any published claim traceable to a library file.

**Confidentiality:** the library never leaves the machine except through the chosen LLM API; there is no public upload; nothing reaches `outbox/` without two named approvals.
