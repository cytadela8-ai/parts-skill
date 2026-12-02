# Basket CSV Implementation Plan

**Goal:** Export the chosen BOM after confirmation when its needed rows lack approval.
**Architecture:** Keep enriched exports in the store. Read the selected supplier and BOM once
for the basket, using the same entries for JLCPCB validation and CSV serialization.
**Tech stack:** Flask, SQLite, browser JavaScript, and pytest.
**Spec:** The December 2 request for warning override, BOM selection, TME format, and restart.

- [x] Add HTTP regression coverage for two BOMs, confirmation, omitted rows, and exact TME output.
- [x] Use the BOM selector at click time and display the server warning before retrying.
- [x] Verify both supplier formats, the warning and cancel paths, and all project checks.
- [x] Back up the live databases, restart the services, and verify persisted state.
