"""Streamlit front end: run the engine, see how it works, review and approve at H1 / H2, trace any claim, export, and inspect the audit trail.

Start with:  .venv\\Scripts\\streamlit run ui/app.py
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pandas as pd
import streamlit as st
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine import gates  # noqa: E402
from engine.runio import visible_runs  # noqa: E402
from ui import helpers as H  # noqa: E402

RUNS = Path(os.environ.get("CASE_ENGINE_RUNS_DIR", ROOT / "runs"))   # overridable so tests can point the app at a temporary folder
OUTBOX = Path(os.environ.get("CASE_ENGINE_OUTBOX_DIR", ROOT / "outbox"))

st.set_page_config(page_title="Case Study Engine", layout="wide")
st.title("Case Study Engine")
st.caption("Reads a project's messy files and produces a case study that is true, traceable, anonymised and approvable. "
           "Every number comes from a logged calculation, every sentence from a quoted fact, and nothing leaves without two named approvals.")

# ------------------------------------------------------------------ sidebar: run selection and live run
UI_CFG = yaml.safe_load((ROOT / "config" / "project.yaml").read_text(encoding="utf-8")).get("ui", {})
run_ids, default_idx = visible_runs([p.name for p in RUNS.iterdir() if p.is_dir()] if RUNS.exists() else [], UI_CFG)
run_ids_all = set(run_ids)
run_id = st.sidebar.selectbox("Run", run_ids, index=default_idx) if run_ids else None
if st.sidebar.button("Resume selected run", help="Runs the chain until the next human gate, on the folder this run started with. Finished stages are skipped.",
                     disabled=not run_id):
    H.run_engine_live(ROOT, ["--run-id", run_id], st.sidebar)
    st.rerun()

with st.sidebar.expander("Start a new project", expanded=not run_ids):
    st.caption("Point the engine at any project folder (emails, contracts, requirements, data exports, images). "
               "Everything stays on this computer; only the AI model API sees the text. A new run makes live model calls (about 10-15 min).")
    new_id = st.text_input("New run id", value="", placeholder="e.g. run_newclient")
    default_lib = UI_CFG.get("default_library") or yaml.safe_load((ROOT / "config" / "project.yaml").read_text(encoding="utf-8")).get("library_path", "library")
    folder = st.text_input("Project folder on this computer", value=str(default_lib))
    upload = st.file_uploader("...or upload the project as a .zip", type=["zip"])
    if st.button("Start new run", disabled=not new_id.strip()):
        rid = new_id.strip()
        problem = None if H.valid_run_id(rid) else "run id: letters, digits, - and _ only"
        if not problem and rid in run_ids_all:
            problem = f"run '{rid}' already exists; pick a new id or resume it"
        lib = None
        if not problem and upload is not None:
            try:
                lib = H.extract_project_zip(upload.getvalue(), ROOT / "uploads" / rid)
            except Exception as e:      # bad zip, unsafe path, too large: show it, never crash the app
                problem = f"upload refused: {e}"
        elif not problem:
            lib = Path(folder) if Path(folder).is_absolute() else ROOT / folder
            problem = H.check_project_folder(lib)
        if problem:
            st.error(problem)
        else:
            same = lib.resolve() == (ROOT / str(default_lib)).resolve()
            media = [] if same else ["--media-config", str(ROOT / "config" / "industry_media_generic.yaml")]   # neutral wording for another project
            H.run_engine_live(ROOT, ["--run-id", rid, "--library", str(lib), *media], st.sidebar)
            st.rerun()
if not run_id:
    st.info("No runs yet. Enter a run id and press 'Run / resume analysis'.")
    st.stop()

run_dir = RUNS / run_id
state = gates.status(run_dir)
h1_ok, h2_ok = gates.is_approved(run_dir, "H1"), gates.is_approved(run_dir, "H2")
exported = (OUTBOX / run_id / "export_manifest.json").exists()
st.sidebar.markdown(f"**State:** {H.stage_label(state)}")
st.sidebar.caption("Nothing reaches outbox/ without an H1 and an H2 approval by a named person.")

refusals = H.read_json(run_dir, "refusal_log.json", [])
ledger = {f["fact_id"]: f for f in H.read_jsonl(run_dir, "ledger.jsonl")}


def show(rel: str) -> None:
    p = run_dir / rel
    st.markdown(H.cite_tags(p.read_text(encoding="utf-8")) if p.exists() else f"_{rel} has not been produced yet._", unsafe_allow_html=False)


def last_approval(gate: str) -> dict | None:
    return next((r for r in reversed(gates.normalised_records(run_dir)) if r["gate"] == gate and r["decision"] == "approve"), None)


def decision_form(gate: str, who: str) -> None:
    rec = last_approval(gate)
    if gates.is_approved(run_dir, gate):
        st.success(f"{gate} approved by **{rec['approver']}** on {rec['ts'][:10]}.")
        if rec.get("notes"):
            st.caption(f"Notes: {rec['notes']}")
        form_box = st.expander("Record a new decision (approve again or reject)")
    else:
        form_box = st.container()
    with form_box:
        with st.form(f"form_{gate}"):
            approver = st.text_input(f"Your name ({who})")
            notes = st.text_area("Notes / what you changed or want changed")
            c1, c2 = st.columns(2)
            ok, no = c1.form_submit_button("Approve", type="primary"), c2.form_submit_button("Reject (send back)")
    if ok or no:
        try:
            gates.record_decision(run_dir, gate, "approve" if ok else "reject", approver, notes)
            st.success(f"{gate} {'approved' if ok else 'rejected'} by {approver}.")
            st.rerun()
        except gates.ApprovalRequired as e:
            st.error(str(e))


def card_evidence(card: dict) -> str:
    ids = (card.get("definition_fact_ids") or []) + (card.get("status_fact_ids") or []) + (card.get("target_fact_ids") or [])
    f = next((ledger[i] for i in ids if i in ledger), None)
    return f"{f['file']}, {f['loc']}: “{f['quote'][:220]}”" if f else ""


tabs = st.tabs(["Overview", "H1: results + exposure", "H2: pack + export", "Outputs", "Trace a claim", "Refused + conflicts", "Audit trail"])
tab_over, tab_h1, tab_h2, tab_out, tab_trace, tab_ref, tab_audit = tabs

# ------------------------------------------------------------------ Overview
with tab_over:
    st.subheader("How this engine works")
    st.markdown(
        "A chain of ten agents reads the whole project library, **starting with the contract**, and builds one traceable story. "
        "Two people must approve before anything is exported. The engine refuses any claim it cannot trace to a file, and shows its working for every number.")
    c1, c2, c3, c4 = st.columns(4)
    recs = H.latest_stage_records(run_dir)
    c1.metric("Contract rules found", recs.get("rulebook", {}).get("n_rules", "-"))
    c2.metric("Facts in the ledger", len(ledger) or "-")
    c3.metric("Logged calculations", len(H.read_json(run_dir, "calc_log.json", [])) or "-")
    c4.metric("Sentences / claims refused", len(refusals))
    if recs:
        st.markdown("**Contract first:** " + ("yes, the rulebook agent ran before every other analysis agent." if H.contract_first(run_dir)
                                              else "NOT confirmed for this run."))
    st.markdown("##### The chain, in running order")
    notes = {}
    for g in ("H1", "H2"):
        r = last_approval(g)
        notes[g] = f"{r['approver']}, {r['ts'][:10]}" if r and gates.is_approved(run_dir, g) else ""
    st.dataframe(pd.DataFrame(H.pipeline_rows(run_dir, h1_ok, h2_ok, exported, notes)), hide_index=True, width="stretch")
    st.markdown("##### The six outputs the brief asks for")
    st.dataframe(pd.DataFrame(H.output_rows(run_dir, h1_ok)), hide_index=True, width="stretch")
    st.markdown("##### Reading guide")
    st.markdown(
        "- **H1 / H2** are the two human gates. H1 (delivery lead) checks the facts before any writing. H2 (account owner) checks the finished pack before export.\n"
        "- **Trace a claim** shows, for any sentence, the exact file, line and quote behind it, or the calculation (inputs, rows used) behind a number.\n"
        "- **Refused + conflicts** shows what the engine would not say, and which source won when two disagreed.\n"
        "- **Audit trail** is the full record: approvals, calculations, model calls.")
    rules = H.read_json(run_dir, "rules.json", {}).get("rules", [])
    if rules:
        with st.expander(f"The contract rules every check comes from ({len(rules)})"):
            st.dataframe(pd.DataFrame([{"Clause": r["clause"], "Rule": r["text"], "How it is tested": r["test"]} for r in rules]), hide_index=True, width="stretch")

# ------------------------------------------------------------------ H1
with tab_h1:
    st.subheader("Gate H1 - delivery lead")
    st.caption("Approve the story spine, results sheet and exposure report before any writing starts.")
    conflicts_doc = H.read_json(run_dir, "conflicts.json", {"conflicts": []})
    conflicts, auto = conflicts_doc["conflicts"], conflicts_doc.get("auto_conflicts", [])
    review = [c["conflict_id"] for c in conflicts if c.get("needs_human_review")]
    c1, c2, c3 = st.columns(3)
    c1.metric("Conflicts resolved", len(conflicts) + len(auto), help=f"{len(auto)} found by code (method switches, overlapping groups)")
    c2.metric("Need your review", len(review))
    c3.metric("Items removed/refused so far", len(refusals))
    for name, rel in (("Story spine", "outputs/story_spine.md"), ("Results sheet", "outputs/results_sheet.md"),
                      ("Exposure report", "outputs/exposure_report.md")):
        with st.expander(name, expanded=False):
            show(rel)
    decision_form("H1", "delivery lead")

# ------------------------------------------------------------------ H2
with tab_h2:
    st.subheader("Gate H2 - account owner")
    if not h1_ok:
        st.info("Locked until H1 is approved")
    else:
        st.caption("Approve the case study, media and approval pack. Export unlocks only after H1 and H2 are both approved.")
        for rel in ("outputs/case_study.md", "outputs/approval_message.md", "outputs/approval_sheet.md"):
            with st.expander(rel.split("/")[-1], expanded=False):
                show(rel)
        media = sorted((run_dir / "outputs" / "media").glob("*")) if (run_dir / "outputs" / "media").exists() else []
        st.markdown(f"**Media assets:** {', '.join(p.name for p in media) or 'none yet'}")
        removed = [r for r in refusals if str(r.get("stage", "")).startswith("verifier")]
        st.markdown(f"**Sentences the claim verifier removed:** {len(removed)} (see the Refused + conflicts tab)")
        decision_form("H2", "account owner")
        if st.button("Export to outbox/", disabled=state != "approved"):
            try:
                dest = gates.export(run_dir, OUTBOX)
                st.success(f"Exported to {dest}")
                st.rerun()
            except gates.ApprovalRequired as e:
                st.error(f"Export blocked: {e}")
        if exported:
            st.success(f"Already exported to {OUTBOX / run_id}.")
        elif state != "approved":
            st.caption("Export is disabled until both H1 and H2 are approved and no reviewed file has changed since.")

# ------------------------------------------------------------------ Outputs
with tab_out:
    h1_files = set(gates.gate_config()["h1_files"])
    if not h1_ok:
        st.caption("Writing outputs are locked until H1 is approved; only the H1 review files are listed.")
    readers = yaml.safe_load((ROOT / "config" / "writer.yaml").read_text(encoding="utf-8")).get("readers", {})
    case_path = run_dir / "outputs" / "case_study.md"
    if h1_ok and case_path.exists():
        st.markdown("#### The case study: one true story, three versions")
        parts = H.split_case_study(case_path.read_text(encoding="utf-8"), list(readers))
        if parts:
            for tab, key in zip(st.tabs([k.capitalize() for k in parts]), parts):
                with tab:
                    r = readers[key]
                    st.info(f"**Reader:** {r['who']}  \n**Silent question:** {r['silent_question']}  \n**Fear:** {r['fear']}  \n**Format:** {r['format']}")
                    st.markdown(H.cite_tags(parts[key]))
        else:
            show("outputs/case_study.md")
        if (run_dir / "outputs" / "champion_note.md").exists():
            with st.expander("Champion note (forwardable to the champion's boss)"):
                ch = readers.get("champion")
                if ch:
                    st.info(f"**Reader:** {ch['who']}  \n**Silent question:** {ch['silent_question']}  \n**Fear:** {ch['fear']}")
                show("outputs/champion_note.md")
    if h1_ok and (run_dir / "outputs" / "media").exists():
        st.markdown("#### Media pack")
        manifest = H.read_json(run_dir / "outputs" / "media", "media_manifest.json", [])
        for m in manifest:
            path = run_dir / "outputs" / "media" / m["file"]
            with st.expander(f"{m['title']}  ·  {m['label']}", expanded=path.suffix == ".html"):
                st.caption(f"For the {m['reader']} reader · {m['file']}")
                if path.suffix == ".html":
                    st.iframe(path, height=720)   # our own generated calculator: self-contained, built from verified numbers
                elif path.suffix.lower() in (".png", ".jpg", ".jpeg", ".svg"):
                    st.image(str(path))
    st.markdown("#### All files")
    shown_in_detail = {"outputs/case_study.md", "outputs/champion_note.md"}
    for rel in sorted(p.relative_to(run_dir).as_posix() for p in (run_dir / "outputs").rglob("*") if p.is_file() and (h1_ok or p.relative_to(run_dir).as_posix() in h1_files)) if (run_dir / "outputs").exists() else []:
        if rel.startswith("outputs/media/") or rel in (shown_in_detail if h1_ok else ()):
            continue
        with st.expander(rel):
            if rel.endswith(".md"):
                show(rel)
            else:
                st.caption("Open this file from the run folder.")

# ------------------------------------------------------------------ Trace a claim
with tab_trace:
    st.subheader("Trace a claim to its source")
    st.caption("Every sentence in the case study carries hidden ids. Pick a sentence to see the file, line and quote behind it, or the calculation behind a number.")

    def render_ref(ident: str) -> None:
        rec = H.lookup(run_dir, ident)
        if not rec:
            st.warning(f"{ident}: not found in this run's ledger or calculation log.")
        elif rec["kind"] == "fact":
            st.markdown(f"**{rec['fact_id']}** · `{rec['file']}`, {rec['loc']} · source type: {rec['source_type']} (rank {rec['source_rank']}) · status: {rec['status']}"
                        f"{' · ASSUMED' if rec.get('assumption') else ''}")
            st.markdown(f"> {rec['quote']}")
            st.caption(f"What the engine took from it: {rec['claim']}")
        else:
            st.markdown(f"**{rec['calc_id']}** · function `{rec['fn']}` · result **{rec['display']}** · {rec.get('rows_used', 0)} rows used")
            if rec.get("derivation"):
                st.code(rec["derivation"], language=None)
            with st.expander("Exact inputs"):
                st.json({k: rec[k] for k in ("args", "filter") if k in rec})

    if h1_ok:
        options = H.claim_options(run_dir)
        if options:
            doc = st.selectbox("Document", list(options))
            claim = st.selectbox("Sentence", options[doc], format_func=H.claim_label)
            st.markdown(f"**Claim:** {claim['text'] if not claim['text'].startswith('|') else claim['text'].strip('| ').replace(' | ', ': ')}")
            if claim.get("assumption"):
                st.warning("This sentence is labelled ASSUMED (an estimate).")
            for ident in claim["cites"]:
                render_ref(ident)
                st.divider()
        else:
            st.info("No verified claims yet for this run.")
    else:
        st.info("Sentences are listed after H1 is approved. You can still look up any fact or calculation below.")
    st.markdown("##### Look up any id")
    ident = st.text_input("Fact id (F-0123) or calculation id (C-...)", placeholder="e.g. F-0044")
    if ident.strip():
        render_ref(ident)

# ------------------------------------------------------------------ Refused + conflicts
with tab_ref:
    st.subheader("What the engine refused, and which source won")
    refused, context_only = H.refused_cards(run_dir)
    st.markdown("##### Claims refused")
    if refused:
        st.dataframe(pd.DataFrame([{"Claim": c["title"].removeprefix("Refused: ").strip(), "Why refused": c.get("refusal_reason") or "",
                                    "Evidence": card_evidence(c)} for c in refused]), hide_index=True, width="stretch")
    else:
        st.caption("None recorded for this run yet.")
    if context_only:
        st.markdown("##### Kept as background only (not presented as a result)")
        st.dataframe(pd.DataFrame([{"Item": c["title"], "Why": c.get("caveat") or ""} for c in context_only]), hide_index=True, width="stretch")
    st.markdown("##### When sources disagreed")
    cdoc = H.read_json(run_dir, "conflicts.json", {})
    if cdoc.get("ranking"):
        st.caption(f"Ranking used: {cdoc['ranking']}")
    rows = []
    for c in cdoc.get("conflicts", []):
        w = c.get("winner_detail") or {}
        rows.append({"Topic": c["topic"], "Used": f"{w.get('file', '')} (rank {w.get('source_rank', '?')}): {str(w.get('quote', ''))[:160]}",
                     "Set aside": "; ".join(sorted({d["file"] for d in c.get("losers_detail", [])})), "Why": c["reason"]})
    for a in cdoc.get("auto_conflicts", []):
        rows.append({"Topic": a["topic"], "Used": "found by code, not by a model", "Set aside": "", "Why": a["reason"]})
    if rows:
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
    else:
        st.caption("No conflicts recorded yet.")
    st.markdown("##### Sentences the claim verifier deleted from the written pack")
    if h1_ok:
        removed = [r for r in refusals if str(r.get("stage", "")).startswith("verifier")]
        if removed:
            st.dataframe(pd.DataFrame([{"Document": r["stage"].split(":")[-1], "Deleted sentence": r["sentence"][:200], "Reason": r["reason"]} for r in removed]),
                         hide_index=True, width="stretch")
        else:
            st.caption("None removed.")
    else:
        st.info("Locked until H1 is approved (nothing has been written yet).")

# ------------------------------------------------------------------ Audit trail
with tab_audit:
    st.markdown("**Approvals (approvals.jsonl)**")
    recs_a = gates.normalised_records(run_dir)
    st.dataframe(pd.DataFrame([{k: v for k, v in r.items() if k != "files"} for r in recs_a]) if recs_a else pd.DataFrame(), width="stretch")
    st.markdown("**Stage log (run_log.jsonl)**: the order the agents ran in")
    log_rows = H.read_jsonl(run_dir, "run_log.jsonl")
    st.dataframe(pd.DataFrame([{k: v for k, v in r.items() if k not in ("run_id", "files")} for r in log_rows]) if log_rows else pd.DataFrame(), width="stretch")
    st.markdown("**Removed / refused items (refusal_log.json)**")
    visible = [r for r in refusals if h1_ok or not str(r.get("stage", "")).startswith("verifier")]
    st.dataframe(pd.DataFrame(visible) if visible else pd.DataFrame(), width="stretch")
    st.markdown("**Calculation log (calc_log.json)**")
    calc = H.read_json(run_dir, "calc_log.json", [])
    st.dataframe(pd.DataFrame([{k: c.get(k) for k in ("calc_id", "fn", "display", "rows_used", "derivation")} for c in calc]) if calc else pd.DataFrame(), width="stretch")
    st.markdown("**Model calls (llm_log.jsonl)**")
    llm_rows = H.read_jsonl(run_dir, "llm_log.jsonl")
    if llm_rows:
        st.dataframe(pd.DataFrame(llm_rows), width="stretch")
