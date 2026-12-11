"""Pydantic schemas for LLM agent outputs. Every agent returns JSON that must validate against one of these."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

RuleCategory = Literal[
    "location", "capacity_or_size", "headcount", "identity_name_logo", "images_premises_people_signage",
    "commercial_terms", "video_or_data_handling", "approval_route", "review_period", "withdrawal",
    "personal_data_privacy", "other",
]


class ContractRule(BaseModel):
    """One testable rule taken from the contract. `quote` must appear verbatim in the cited chunk."""
    clause: str                       # e.g. "15.2(b)" exactly as numbered in the contract
    text: str                         # the rule in plain words
    test: str                         # how to check a draft against it (concrete, yes/no)
    category: RuleCategory
    kind: Literal["prohibition", "obligation", "permission", "condition"]
    chunk_id: str
    quote: str


class ContractParameters(BaseModel):
    """Values downstream agents need, read from the contract (null when the contract does not say)."""
    permitted_descriptor: str | None      # the wording allowed for describing the client anonymously
    review_business_days: int | None      # review period before first use
    withdrawal_notice_days: int | None    # days to stop new use after approval is withdrawn
    approver_roles: list[str]             # departments/roles that must approve
    copied_roles: list[str]               # departments/roles that must be copied
    plant_level_approval_sufficient: bool | None
    evidence: list[str]                   # chunk_ids supporting these values


class RulebookOutput(BaseModel):
    rules: list[ContractRule]
    parameters: ContractParameters
    refused: list[str]                    # things you could not cite, with reason


# ---------------------------------------------------------------- A2 fact extractor
FactType = Literal[
    "asked", "scoped", "changed", "delivered", "decided", "incident", "result", "claim", "feedback",
    "commercial", "definition", "context", "other",
]


class FactNumber(BaseModel):
    v: float          # the number exactly as written in the quote (no conversion, no rounding)
    unit: str         # unit/label as written, e.g. "%", "min", "units"
    label: str        # what the number measures, in a few words


class FactCandidate(BaseModel):
    chunk_id: str                    # the chunk the quote comes from (as given in the input)
    claim: str                      # one atomic statement, plain words
    quote: str                       # VERBATIM span from the chunk supporting the claim
    type: FactType
    date: str | None                 # ISO date (YYYY-MM-DD) the fact is about / was said, else null
    actor: str | None                # who said, decided or did it (name and organisation/role as in the text)
    entities: list[str]              # topics, e.g. KPI ids, change request ids, systems, document names
    numbers: list[FactNumber]
    assumption: bool                 # true only if the text itself labels the figure an estimate/assumption


class FactsOutput(BaseModel):
    facts: list[FactCandidate]
    refused: list[str]               # anything relevant you could not quote verbatim, with reason


# ---------------------------------------------------------------- image reader
class ImageElement(BaseModel):
    kind: Literal["text", "logo", "signage", "person", "uniform_or_gear_marking", "vehicle", "url", "email",
                  "ip_address", "name", "date_time", "chart", "diagram_box", "other"]
    text_seen: str | None            # exact legible text, else null
    description: str                 # what it is, in plain words
    region: str                      # where in the image (e.g. "top-left banner", "footer")


class ImageReadOutput(BaseModel):
    file: str                        # the image's file name as given in the input
    summary: str                     # one sentence: what kind of image this is
    elements: list[ImageElement]


class ImagesOutput(BaseModel):
    images: list[ImageReadOutput]    # one entry per input image, in the same order


# ---------------------------------------------------------------- A3 reconciler
class ConflictItem(BaseModel):
    topic: str                                   # what the facts disagree about
    kind: Literal["superseded", "different_method", "conflict", "duplicate"]
    fact_ids: list[str]                          # every fact in the group
    winner: str | None                           # fact_id to use (null if none should be used)
    losers: list[str]                            # fact_ids not to use for this topic
    reason: str                                  # why the winner wins, citing the ranking or the later signed version
    claim_to_refuse: bool                        # true if a loser is a published/sales claim that must never be repeated


class ReconcileOutput(BaseModel):
    conflicts: list[ConflictItem]
    refused: list[str]


# ---------------------------------------------------------------- A4 timeline
class SpineRow(BaseModel):
    date: str | None                        # ISO date of the event (must be a date of one of the cited facts)
    event: str                              # what happened, plain words, only what the cited facts support
    type: Literal["asked", "scoped", "changed", "delivered", "decided", "incident", "feedback"]
    who_decided: str | None                 # the person/role who decided, if the facts say
    why: str | None                         # the reason, only if a cited fact states it
    fact_ids: list[str]                     # at least one; the first is the primary source
    superseded_by_fact: str | None          # fact_id of the later fact that replaced this row's content, else null


class TimelineOutput(BaseModel):
    rows: list[SpineRow]
    refused: list[str]


# ---------------------------------------------------------------- A5 metrics analyst
class CalcRequest(BaseModel):
    fn: str                                 # a function name from the catalogue
    calc_id: str                            # unique, e.g. "C-K1-base"
    args_json: str                          # JSON object of the function's arguments


class Measurement(BaseModel):
    role: Literal["baseline", "final", "other"]
    label: str                              # what this number is, e.g. "first group, last 4 weeks"
    window_text: str                        # the window in words (dates come from the table profile or cited facts)
    method_text: str                        # data source and method in words
    calc: CalcRequest | None                # set when the number is computed from a table
    cited_fact_id: str | None               # set when the number is taken from a cited fact (a signed record)
    cited_value: float | None               # the number as stated in that fact (must occur in it); set with cited_fact_id
    cited_unit: str | None                  # its unit as stated, e.g. "min"


class Contributor(BaseModel):
    text: str                               # a non-vendor action or other cause in the same period
    fact_ids: list[str]


class ResultCard(BaseModel):
    kpi_id: str                             # id from the requirements document, or a short id for other results
    title: str
    definition: str                         # as the signed requirements document states it (quote or close paraphrase)
    definition_fact_ids: list[str]          # for a refused claim: the facts that contain the claim
    target_text: str | None
    target_fact_ids: list[str]
    measurements: list[Measurement]
    derived: list[CalcRequest]              # e.g. pct_change between two measurements
    status: Literal["met", "not_met", "n/a"]
    status_fact_ids: list[str]              # the signed certificate/record that states the status
    contributors: list[Contributor]
    conflict_ids: list[str]                 # ids from conflicts.json that concern this result
    claim_status: Literal["usable", "usable_with_caveat", "context_only", "refused"]
    caveat: str | None
    refusal_reason: str | None
    assumption: bool                        # true if any figure is an estimate
    definition_changed: bool                # true if a cited fact says what is counted changed between baseline and final
    definition_change_fact_ids: list[str]   # the fact(s) that state the change (required when definition_changed is true)


class MetricsOutput(BaseModel):
    cards: list[ResultCard]
    refused: list[str]


# ---------------------------------------------------------------- A6 exposure auditor
class ExposureItem(BaseModel):
    item: str                               # the detail, as a short label (e.g. "company name")
    exact_strings: list[str]                # strings exactly as they appear in the library (for find/replace)
    fact_ids: list[str]                     # ledger facts where it is found
    risk_type: Literal["direct", "combination"]
    combined_with: list[str]                # labels of the other items it identifies the client together with
    rule_ids: list[str]                     # rule ids from rules.json
    safe_replacement: str
    action: Literal["replace", "drop", "generalise"]
    reason: str


class ExposureOutput(BaseModel):
    items: list[ExposureItem]
    refused: list[str]


# ---------------------------------------------------------------- A7 writer
class WItem(BaseModel):
    label: str | None                       # row label for tables, else null
    text: str                               # one sentence, only what the cited facts/calculations support
    cites: list[str] = Field(min_length=1)  # fact_ids and calc_ids: at least one, never empty
    quote: str | None                       # a person's words copied VERBATIM from a cited fact, else null
    assumption: bool                        # true if the sentence rests on an estimate (it must say ASSUMED)


class WBlock(BaseModel):
    heading: str | None
    kind: Literal["paragraphs", "bullets", "table"]
    items: list[WItem]


class WView(BaseModel):
    title: str
    silent_question: str                    # the reader's silent question (internal note, not published)
    fear_answered: str                      # the reader's fear and how this view answers it (internal note)
    blocks: list[WBlock]


class WriterOutput(BaseModel):
    gatekeeper: WView
    user: WView
    buyer: WView
    champion: WView
    refused: list[str]


# ---------------------------------------------------------------- A9 approval packager
class AItem(BaseModel):
    text: str
    cites: list[str] = Field(min_length=1)


class ChangeLogItem(BaseModel):
    changed: str                            # what we removed, replaced or generalised
    why: str                                # the reason, credit-first and plain
    cites: list[str] = Field(min_length=1)


class ApprovalTextOutput(BaseModel):
    subject: str
    recipients: list[AItem]                 # "To:" / "Cc:" lines, each citing the fact that gives the role or name
    opening: list[AItem]
    benefits: list[AItem]                   # why saying yes is good for the client, credit to their own actions first
    ask: list[AItem]                        # what we ask them to do and by when (reply date is added by code)
    options: list[AItem]                    # the three choices: anonymised (default), named, internal use only
    withdrawal: list[AItem]                 # withdrawal terms from the contract
    change_log: list[ChangeLogItem]
    refused: list[str]
