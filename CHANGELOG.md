# Changelog

All notable changes to Edit Tracking Tools are documented in this file.

## Version 2.3.0

### Major Architecture Changes

- Replaced external database-based tracking with attribute-based tracking.
- Introduced ET_RAW, ET_STATUS, and ET_STAMP tracking fields.
- Removed the requirement for a separate SQLite tracking database.
- Enabled tracking information to remain associated with the saved vector dataset.
- Improved support for continuing production work across different computers.
- Introduced verified original raw count initialization for legacy datasets without an original count.

### Production Dashboard

- Introduced original raw feature count monitoring.
- Added current feature count monitoring.
- Added processed and not-processed feature statistics.
- Added raw-based processed feature calculation.
- Added raw-based production progress calculation.
- Restored date and time-based production filtering.
- Improved compact dashboard layout.
- Maintained separate Dashboard and Topology tabs.

### Tracking Controls

- Improved Start, Resume, and Stop control behaviour.
- Added state-based button highlighting.
- Improved synchronization between tracking controls and tracking status.
- Enabled Resume after stopping an initialized tracking session.
- Disabled processing actions when tracking is inactive.

### Attribute Health Validation

- Added ET_RAW consistency validation.
- Added ET_STATUS validation.
- Added ET_STAMP validation.
- Added session-based untracked indicators.
- Added clickable health counts for inspecting affected features.
- Avoided silent replacement of existing inconsistent tracking values.

### Production Symbology

- Introduced transparent polygon fills.
- Updated the default not-processed colour to red (#FF0000).
- Updated the default processed colour to bright green (#00FF00).
- Increased default polygon outline thickness to 0.6 mm.
- Added customizable processing colours and outline thickness.
- Added default colour reset functionality.

### Keyboard Shortcuts

- Added native QGIS shortcut registration for processing actions.
- Added Ctrl + Alt + P as the suggested Mark as Processed shortcut.
- Added Ctrl + Alt + N as the suggested Mark as Not Processed shortcut.
- Enabled shortcut customization through QGIS Keyboard Shortcuts settings.

### Topology Quality Control

- Improved independent topology validation workflows.
- Added individual topology settings dialogs.
- Improved topology result inspection.
- Added independent result clearing and export controls.
- Improved source feature selection and zoom functionality.
- Improved multipart detection using actual geometry part counts.
- Improved enclosed gap detection.
- Maintained independent gap and sliver thresholds.
- Added optional open-gap detection.
- Maintained dedicated null geometry removal functionality.

### Geometry Correction

- Removed the automatic click-to-fill gap correction tool.
- Retained gap detection and configurable detection thresholds.
- Simplified topology inspection controls.
- Recommended native QGIS editing tools for geometry corrections.

### Feature Comparison

- Retained reference and edited dataset comparison functionality.
- Retained Feature Match and Geometry Difference modes.
- Improved the visibility of missing reference features.
- Updated missing reference polygons to use a bright red 1.2 mm outline.
- Applied approximately 25% red fill opacity to missing reference polygons.

### Automatic Backup

- Retained integrated automatic vector data backups.
- Maintained user-configurable backup location.
- Maintained configurable backup interval.
- Maintained a default backup interval of 10 minutes.
- Maintained two rotating backup snapshots per dataset.
- Removed dependency on an external tracking history database.

### Google Earth Pro Integration

- Improved KML camera positioning.
- Introduced a default camera range of 150 metres.
- Added configurable camera range settings.
- Requested top-view camera orientation.
- Removed the visible KML placemark label.
- Improved map tool handling by returning QGIS to the Pan tool.

### Security and Code Validation

The version 2.3.0 release candidate completed the following development checks:

- Python syntax validation: Passed.
- Bandit security scan: No issues identified.
- Secret key scanning: No potential secrets detected.
- Ruff critical code validation: Passed.
- Pip Audit: No known vulnerabilities in the tested environment.
- External SQLite code search: No matching tracking database code detected.

These checks do not replace runtime testing or constitute a comprehensive security certification.

### Documentation

- Updated README.md for version 2.3.0.
- Updated USER_GUIDE.md with the current production workflow.
- Consolidated development changes into the version 2.3.0 release notes.
- Documented attribute-based tracking limitations.
- Documented topology validation and backup workflows.

## Version 2.3.0 — Development History

### Beta 6

- Improved missing reference feature visibility.
- Added a bright red 1.2 mm outline.
- Applied approximately 25% red fill opacity.

### Beta 5

- Improved Start, Resume, and Stop button highlighting.
- Improved tracking state synchronization.
- Added configurable Google Earth camera range.
- Set the default camera range to 150 metres.
- Added top-view camera positioning and hidden placemark labels.

### Beta 4

- Increased default production outline thickness to 0.6 mm.
- Introduced bright green processed feature outlines.
- Added customizable processing colours and outline thickness.
- Added native QGIS keyboard shortcuts.
- Removed the automatic gap filling tool.

### Beta 3

- Added independent topology settings.
- Improved enclosed gap detection.
- Introduced attribute health indicators.
- Improved Start and Resume availability.
- Introduced transparent production polygon fills.

### Beta 2

- Restored the compact dashboard layout.
- Restored separate Dashboard and Topology tabs.
- Improved multipart detection.
- Restored date and time filtering.
- Simplified topology result inspection.
- Retained feature comparison and backup functionality.

### Beta 1

- Introduced the attribute-based tracking architecture.
- Removed the external tracking database requirement.
- Introduced persistent original raw feature count tracking.

## Known Limitations

- Original raw count information may be lost if all features are deleted.
- Raw-based production progress does not represent exact original feature lineage.
- Optional open-gap detection requires manual verification.
- Topology results must be refreshed after geometry corrections.
- Performance depends on dataset size and geometry complexity.
- Compatibility should be verified on the intended QGIS installation before production deployment.

## License

MIT License.

## Developer

Renju A J
