# Edit Tracking Tools v2.2.2

Production monitoring, spatial quality control and automatic backup for QGIS. Developed by Renju A J.

## Features
- Attribute-based production tracking with ET_STATUS and ET_STAMP, four dashboard counters, progress, review/reset tools, customizable native symbology and date/time filtering with CSV export.
- Count, polygon area and line length metrics; committed physical deletion history and inspection using local SQLite.
- Manual geometry-aware topology scanning, accepted exceptions, error visualization/export and selected repair tools.
- Reference feature comparison with optional touch matching and geometry difference.
- Automatic rotating vector snapshots, including unsaved edits; two successful backups per dataset, readable ETT filenames.
- Tracking history ZIP transfer, NULL geometry cleanup and Google Earth Pro location tool.

## Installation
Install the release ZIP through QGIS Plugins > Manage and Install Plugins > Install from ZIP, or upgrade the existing plugin through the official repository once approved. The plugin folder is `edit_tracking_tools`.

## Compatibility
Declared QGIS range: 3.40–4.99. The author reports successful QGIS 4.0 and 4.0.1 testing. This range is a compatibility target, not a guarantee for every release. Test your provider and workflow on copies first.

## Documentation
See [USER_GUIDE.md](USER_GUIDE.md) and [CHANGELOG.md](CHANGELOG.md). Save GIS edits explicitly; tracking is not a substitute for data backups. Legacy 1.0.1 progress migration is not verified. Back up the data and QGIS profile before upgrading.

## License and support
MIT license, preserved from the previous published package. See [LICENSE](LICENSE). Report issues at https://github.com/renju94aj-cmd/edit-tracking-tools/issues with QGIS version, provider and reproducible steps (no confidential data).
