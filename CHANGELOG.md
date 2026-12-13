# Version 2.2.2

- Updated four QGIS enum references for Qt6 compatibility.
- Clarified five ambiguous variable names.
- Existing production, topology, export and backup workflows retained.

# Version 2.2.1

- Addressed reported silent exception handlers, dynamic SQL and external process launch.
- Existing production workflows retained; live QGIS retesting required.

# Changelog

## 2.2.0 — Major release
- Replace the legacy edit/date workflow with ET_STATUS and ET_STAMP production fields, four live counters and native categorized colors.
- Add Start/Stop/Resume, explicit layer selection, review/reset actions, date/time filtering and count/area/length metrics.
- Improve edit-command and undo/redo integration; retain optional SQLite history and tracking ZIP handover.
- Add committed physical deletion inspection and validation, manual topology scanning, accepted exceptions and reference comparison.
- Add timed and manual vector snapshots, including unsaved edits, optional notification and two-backup rotation per dataset. Use ETT_<layer>_<date>_<time>.zip names and isolate datasets by source identity.
- Hide production dashboard while stopped; backup follows the selected layer independently.
- Declare QGIS 3.40–4.99 compatibility; author reports testing on QGIS 4.0 and 4.0.1.

## 1.0.1 — Previous published package
Legacy automatic edit/date recording, manual Auto Edit toggle, field creation, selection tools, NULL geometry cleanup and live QC statistics (from original metadata).

## Known limitations
Legacy progress migration is unverified. Review reversal is session-dependent. Some edits outside named native commands may not be tracked. Deletion records require a successful commit; a feature created and deleted before its first commit may not be recorded. QC findings require human validation. Backup is not guaranteed during a crash; snapshot export may briefly block the interface. Large-layer performance is not benchmarked.
