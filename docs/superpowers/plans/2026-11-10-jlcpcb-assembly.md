# JLCPCB assembly implementation

Approved for implementation in the conversation on 2026-11-10. Work is isolated on
`feat/jlcpcb-assembly` in `/home/ubuntu/.codex/worktrees/ecbc/parts-skill`.

- [x] Verify anonymous public search, category/technical filters, stock classes, and pricing.
- [x] Add a supplier protocol and move remote filter encoding behind each adapter.
- [x] Share category planning, literal filter validation, technical eligibility, model selection,
  validation, budgets, jobs, review, and UI operations.
- [x] Keep independent supplier row IDs/revisions, counts, approvals, evidence, history, and costs.
- [x] Preserve existing TME databases; create empty JLCPCB states without borrowing TME choices.
- [x] Export/reimport both suppliers using separate CSV column names; retain original TME names.
- [x] Request in-stock Economic PCBA only and require sufficient stock/orderable inventory.
- [x] Search Basic/preferred Extended before falling back to ordinary Extended; use a $3.07 fee
  per distinct ordinary Extended C-number in USD totals, deduplicated in CSV.
- [x] Add the large supplier select, supplier-specific evidence/currency, and stale-response guards.
- [x] Test supplier isolation, fallback, fees, roundtrips, upgrades, and availability errors.
- [x] Browser-check independent reviews, live replacements/approval, and mobile layout.
- [x] Finish live model search/validation and final verification.

Baseline: 113 tests passed. Architecture and current usage are documented in DEV.md and README.md.
No dependencies were added. No write operations are sent to JLCPCB; website POSTs only query data.

Final verification: 150 tests pass; ruff lint/format, ty, oxlint, oxfmt, JavaScript syntax,
function length, and complexity checks pass. Targeted mutations of the stock-only request and
Extended fee are rejected by their regression tests. Live search/validation selected stocked
Basic C25804 with no loading fee (inference cost $0.0013358). A live detail read confirmed
preferred Extended C1034 has no loading fee. Browser checks covered separate supplier reviews,
replacement/approval, mobile layout, delayed state responses, and stale run previews.

The JLCPCB website endpoints remain undocumented. Final counts include the existing spare-count
policy; placement/shipping/tax and a final assembly attrition quote remain outside the line estimate.
