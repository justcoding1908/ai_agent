"""Audit fixes (11 Dec): event dates on the spine, month-only rows, the 'today' row, the results-sheet baseline cell and weekly spans,
the public-post phrase scan, the code-built combination item, repository paths, and per-group latest points on the chart. Offline."""
import yaml
from pathlib import Path

from engine.agents import exposure, media, metrics, timeline

ROOT = Path(__file__).resolve().parent.parent
CFG = yaml.safe_load((ROOT / "config" / "exposure_patterns.yaml").read_text(encoding="utf-8"))


def fact(fid, claim, date, quote=None):
    return {"fact_id": fid, "claim": claim, "quote": quote or claim, "date": date}


# ------------------------------------------------------------------ story spine
def test_a_row_takes_the_event_day_its_fact_names_not_the_meeting_date():
    f = fact("F-1", "The second unit came online on 18 August.", "2026-09-18")
    assert timeline.event_date(f) == "2026-08-18"


def test_a_future_day_or_two_days_keep_the_document_date():
    assert timeline.event_date(fact("F-1", "The final audit is 14 November.", "2026-09-18")) == "2026-09-18"        # a plan, not an event
    assert timeline.event_date(fact("F-2", "Outage from 9 Jun to 11 Jun.", "2026-06-12")) == "2026-06-12"         # ambiguous: keep


def test_a_monthly_register_row_is_shown_as_a_month_not_an_invented_day():
    f = fact("F-1", "Burn injury in February", "2026-02-01", quote="2026-02,408727,1,burn")
    assert timeline.display_date("2026-02-01", [f]) == "2026-02 (month)"
    assert timeline.display_date("2026-03-01", [fact("F-2", "x", "2026-03-01", quote="effective 2026-03-01")]) == "2026-03-01"


def test_the_spine_ends_with_a_today_row():
    md = timeline.render([], {}, "2026-09-30", today="2026-12-11")
    assert "first contact to today (2026-12-11" in md and md.strip().splitlines()[-1].startswith("| 2026-12-11 | Today:")


# ------------------------------------------------------------------ results sheet
def test_the_summary_baseline_is_the_average_the_change_was_computed_from():
    card = {"measurements": [{"role": "baseline"}, {"role": "baseline"}],
            "derived": [{"calc_id": "C-avg", "fn": "mean_of", "display": "12.1 lakh", "args": {}},
                        {"calc_id": "C-chg", "fn": "difference", "display": "-8.2 lakh", "args": {"a": {"value": 3.9}, "b": "C-avg"}}]}
    assert metrics.baseline_cell(card, card["measurements"][0], lambda m: "11.8") == "12.1 lakh (mean of the baseline values)"


def test_a_weekly_window_shows_the_days_it_really_covers():
    assert metrics.span_text({"cohort": "a", "week_start": {"between": ["2026-05-11", "2026-05-18"]}}) == \
        " (weeks starting 2026-05-11 to 2026-05-18, i.e. 2026-05-11 to 2026-05-24)"
    assert metrics.span_text({"date": {"between": ["2026-08-03", "2026-08-17"]}}) == ""


# ------------------------------------------------------------------ exposure
def test_every_clause_of_a_public_post_is_flagged_and_its_reuse_elsewhere_is_found():
    post = {"chunk_id": "CH-1", "file": "post.md", "kind": "text", "line_start": 1, "source_type": "social_post",
            "text": "> Proud of the shift teams. And grateful to the vendor team, who showed us the hard number first."}
    deck = {"chunk_id": "CH-2", "file": "deck.md", "kind": "text", "line_start": 1, "source_type": "sales_material",
            "text": 'Quote: "who showed us the hard number first" - head of safety'}
    phrases = exposure.public_phrases([post, deck], CFG)
    assert "who showed us the hard number first" in phrases
    assert ("deck.md", "line 1", "who showed us the hard number first") in exposure.public_wording_reused([post, deck], phrases, CFG)


def test_repository_paths_are_caught_by_the_pattern_scan():
    chunk = {"chunk_id": "CH-1", "file": "README.md", "kind": "text", "line_start": 1, "source_type": "code_repo",
             "text": "Private repository: github.com/acme-delivery/client-site-edge"}
    assert "github.com/acme-delivery/client-site-edge" in exposure.scan_patterns([chunk], [], CFG)["repository_path"]


# ------------------------------------------------------------------ media
def test_every_latest_group_is_plotted_with_its_group_and_a_signed_headline_counts():
    def m(role, label, result=None, group=None, headline=None):
        return {"role": role, "label": label, "calc_id": f"C-{label}", "headline": headline, "cited": None, "signed_mismatch": False,
                "entry": {"result": result, "display": f"{result}%"} if result is not None else None, "filter": {"cohort": group} if group else {}}
    card = {"measurements": [m("baseline", "start", 68.9), m("final", "end", None, headline={"value": 4.9, "display": "4.9 min", "fact_id": "F-9"}),
                             m("other", "latest a", 94.4, "pilot"), m("other", "latest b", 87.2, "scale"),
                             m("other", "latest all groups combined", 89.2), m("other", "Context, not a signed baseline: x", 1.0)]}
    pts = media.stage_points(card, {"baseline": "Start", "final": "End", "latest": "Latest"}, "latest")
    assert [(p["stage"], p["display"], p["group"]) for p in pts] == [("baseline", "68.9%", ""), ("final", "4.9 min", ""),
                                                                      ("latest", "94.4%", "pilot"), ("latest", "87.2%", "scale")]


def test_a_cited_value_that_is_one_end_of_a_stated_range_is_shown_as_the_range():
    assert metrics.range_end("Acknowledgement: 2.2 to 2.5 minutes since the rule.", 2.2) == 2.5
    assert metrics.range_end("Pilot 4.9 min; final week 3.5 min.", 4.9) is None
    assert metrics.cited_display({"value": 2.2, "unit": "minutes", "range_to": 2.5}) == "2.2 to 2.5 minutes"
    assert metrics.cited_display({"value": 9.7, "unit": "%"}) == "9.7%"


def test_a_stated_event_day_beats_an_announcement_date_cited_on_the_same_row():
    from engine.schemas import TimelineOutput
    by_id = {"F-1": {**fact("F-1", "Unit two came on 18 August.", "2026-09-18"), "chunk_id": "c1", "numbers": []},
             "F-2": {**fact("F-2", "Press release: company commissions unit two", "2026-08-12"), "chunk_id": "c2", "numbers": []}}
    out = TimelineOutput.model_validate({"rows": [{"date": "2026-08-12", "event": "Unit two came online", "type": "delivered",
                                                   "who_decided": None, "why": None, "fact_ids": ["F-1", "F-2"], "superseded_by_fact": None}], "refused": []})
    rows, _ = timeline.build_rows(out, by_id)
    assert rows[0]["date"] == "2026-08-18"


# ------------------------------------------------------------------ verifier: ASSUMED only when an estimated figure is used
def test_a_measured_sentence_citing_an_estimate_for_context_is_kept_but_an_estimated_figure_needs_assumed():
    from engine import verify
    led = [{"fact_id": "F-0001", "file": "a.md", "loc": "line 1", "quote": "the weighbridge explains roughly the first 5 to 6 minutes", "claim": "rough split",
            "type": "context", "date": None, "actor": None, "chunk_id": "c", "source_type": "meeting_transcript", "source_rank": 4, "status": "current",
            "superseded_by": None, "numbers": [{"v": 5, "unit": "min", "label": ""}, {"v": 6, "unit": "min", "label": ""}], "entities": [],
            "assumption": True, "verified_by": "quote_match"}]
    calcs = [{"calc_id": "C-a", "fn": "mean_window", "display": "88.5 min", "args": {}}, {"calc_id": "C-b", "fn": "mean_window", "display": "67.6 min", "args": {}}]
    ctx = verify.Context(led, calcs, {"conflicts": []}, [])
    ok, why, _ = verify.check_sentence("Turnaround moved from 88.5 min to 67.6 min [C-a, C-b, F-0001].", ctx)
    assert ok, why
    ok, why, _ = verify.check_sentence("The first change explains 5 to 6 minutes of it [F-0001].", ctx)
    assert not ok and "ASSUMED" in why
