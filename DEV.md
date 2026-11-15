# Technical notes

`src/parts_app` replaces the old skill and scripts. The original mapping behavior is retained in
`tme.py`; it owns OAuth, bounded paginated searches, exact lookup and product normalization.
`agents.py` owns typed structured JSON calls and prompts. `procedures.py` owns row search,
independent validation, and pre-request spending reservations. `store.py` owns SQLite transactions,
CSV import/export, stable IDs and optimistic revisions. `worker.py` owns explicit job dispatch,
pause/cancel/resume and publication. `web.py` exposes those operations to the plain-JS browser UI.

The SQLite database is portable and contains rows, machine verdicts, human review states, jobs,
run limits, reservations and evidence events. It contains no credentials. Original BOM columns are
stored as JSON and exported alongside current selections and validation fields. Never use reference
strings or visible positions as row identities: grouped/duplicate references are valid.

Worker results publish only against their frozen revision. Human edits increment it. Separate human
review and machine verdict columns prevent a validator from granting human approval. Successful
searches in combined runs are persisted before validation; phase/revision data permit resumption.
The current dispatch lock serializes runs; this deliberately prioritizes controlled TME access over
throughput. The executor is bounded and does not spawn an agent orchestrator.

No model gets arbitrary URLs, filesystem access, credentials, shell tools or purchasing tools.
Python executes the finite search plan and supplies actual TME results. Prompt contents are data;
explicit schemas and deterministic checks guard publication. Confidence is kept even when checklist
coverage fails. Complete checklists and real source paths are required for validated_match; existence
of a cited field is not a mathematical proof that the model interpreted it correctly.

Pydantic AI's OpenRouter native structured output was exercised live. Qwen's endpoint rejected
forced tool output, and native output did not validate in the smoke test, so the shipping default
is Gemini 2.5 Flash Lite. SDK retries and automatic provider fallback are disabled. Failed calls keep
reservations if billing cannot be established. Model calls reserve an upper bound using UTF-8 byte
counts plus schema/instruction margin, capped output and provider price ceilings. OpenRouter's cost
metadata reconciles completed calls. The SDK incorrectly types fractional max_price fields as int;
a narrowly documented type suppression preserves the actual fractional API values.

Supplier reads use a bounded 15-minute cache. Model requests have bounded rate-limit retries
and one schema repair; uncertain charges remain reserved. Browsing a CSV does not establish
stock freshness. Manual count changes fetch current pricing before publication. Basket export
requires explicit approval. Manufacturer PDF/pinout analysis and global mapping editing remain
outside the app's current scope.

Tests mock model/network boundaries. Historical BOMs, live evaluation costs and compatibility
limitations are documented in the evaluation report. Exact human-symbol agreement alone does
not establish correctness, and accepted substitutions may rely on unstated project context.

Real-data evaluation and fixes are documented in docs/evaluation/README.md. Parameters sent to
models are keyed by their actual names; raw API records remain unchanged. Candidate IDs prevent
part-number transcription errors. Original manual provenance is persisted in evidence and the
Selection Origin export column. Schema repair and 429 retries are bounded and cost-accounted.

## Supplier boundary

`suppliers.py` defines the search/detail protocol. `sourcing.py` owns category selection, real
facet value resolution, requirement enforcement, recovery, and eligible-candidate groups for
both suppliers. Adapters encode supplier-specific filters; shared code never emits TME parameter
IDs or JLCPCB request fields. `procedures.py` shares model selection, validation, evidence audits,
and spend accounting. `jlcpcb.py` owns public HTTP transport, explicit stock/Economic PCBA
requests, checked response contracts, original technical attributes plus named aliases, and USD
commercial normalization. TME footprint mapping files stay scoped to TME.

Each `(project, position, supplier)` has its own row ID, revision, fields, review, and evidence.
The same project/position identifies the shared BOM row, including duplicate reference strings.
Shared requirement edits update the peer and invalidate its revision in the same transaction;
supplier output/count changes remain local. Runs persist supplier identity and reject mixed-supplier
row lists. Row IDs bind worker publication and HTTP edits to a supplier independently of UI state.
Caches include supplier identity. Browser responses and run previews are guarded against a select
change while a request is pending. CSV serialization lives in `csv_state.py`; normal exports read
both suppliers in one snapshot and allocate Extended loading fees once per distinct C-number.

JLCPCB category discovery uses `searchType=1`, while product lists use `searchType=2`.
Discovery includes the BOM quantity and real `componentSpecificationList` chip-package filter;
package words in the website keyword are insufficient and otherwise expose unrelated categories.
Category attribute discovery uses `filterType=null`; `filterType=1` suppresses technical facets.
A zero-total product page can legitimately contain `list=null`. Category discovery similarly
returns `sortAndCountVoList=null` when the total is zero; that is an empty search, not an interface
failure, and shared search recovery continues. Missing lists with positive or unknown totals are
unexpected responses and report the query context. The adapter never falls back to preorder/consignment endpoints.
`componentPrices` are assembly prices; `buyComponentPrices` are private-library purchase prices.
`canPresaleNumber` is the public page's available order quantity despite its misleading name.
`assemblyComponentFlag` is not used as a general eligibility flag. Economic eligibility is constrained
by the website's `pcbAType=1` request. Raw attrition hints are retained as evidence, not reinterpreted
as a documented calculator. No live supplier reads change stored approvals or validation.

Checks include `uv run pytest -q`, `uv run ruff check src tests`,
`uv run ruff format --check src tests`, `uv run ty check src`,
`oxlint --import-plugin --deny-warnings src/parts_app/static/app.js`, and
`oxfmt --check src/parts_app/static/app.js src/parts_app/static/app.css
src/parts_app/templates/index.html`.

Explicit category mounting is exposed to the shared planner as a category-derived constraint;
it is not sent as a sparse JLCPCB product-attribute filter. Category words and standalone “ohm”
are removed from JLCPCB product-search phrases after choosing the category, while contiguous
MPN tokens and all technical filters are preserved. This prevents redundant prose from hiding
available Basic parts. Original attribute mounting evidence takes precedence over category inference.

For simple numeric R/C/L values, JLCPCB discovery, facets, and product searches use the actual
BOM value and derived chip package instead of model-planned keywords. This prevents invented
voltage or dielectric keywords from excluding Basic parts. Compound values and MPN searches
retain planned phrases; separate explicit BOM properties still constrain facets and candidates.
Rows with only scalar R/C/L values and a derived chip package use deterministic facet resolution,
checking up to three discovered categories rather than asking a model to guess category or filters.
All checked categories exhaust Basic/preferred groups before any ordinary Extended search.
Additional nonempty technical BOM properties retain adaptive planning. Query history records the
strategy, actual categories, literal filters, rejected conflicts, and bounded coverage.
Whitespace and decimal commas in simple values are normalized for website keywords.

Evidence auditing recovers explicit `path: value` citations misplaced in a model's explanation
only when they match the validation snapshot. Technical passes still need a nonempty BOM
requirement and supplier evidence. Descriptions can cite a literal fragment; parameter and
commercial quotes must match their actual values. Unavailable structured references are recorded
in citation notes; independently verified footprint and nominal-value checks can supply missing
citations. Zero-valued fields (including a zero loading fee) are present evidence.
The original model assessment stays in `model_evaluation`; reaudits can use stored snapshots
without new supplier/model calls and must preserve human review and selection state.
