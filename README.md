# Edit Tracking Tools — QGIS Plugin

**Version:** 2.3.0  
**Developer:** Renju A J  
**License:** MIT  
**Minimum QGIS Version:** 3.40  
**Target Compatibility:** QGIS 3.x and 4.x

## Overview

Edit Tracking Tools is a QGIS plugin designed to improve vector data editing, production monitoring, topology quality control, and geospatial data validation.

The plugin provides an integrated workspace for monitoring editing progress, identifying geometry errors, comparing reference and edited datasets, and creating automatic backups.

Version 2.3.0 introduces an attribute-based tracking architecture that eliminates the need for an external tracking database.

## Key Features

- Attribute-based edit tracking.
- Persistent original feature count.
- Real-time production monitoring dashboard.
- Start, Resume, and Stop tracking controls.
- Automatic processed and not-processed classification.
- Customizable feature symbology.
- Date and time-based production filtering.
- Attribute health validation.
- Independent topology quality checks.
- Interactive topology error inspection.
- Reference and edited feature comparison.
- Automatic rotating vector data backups.
- Google Earth Pro integration.
- Customizable QGIS keyboard shortcuts.

## Attribute-Based Tracking

Tracking information is stored directly within the vector dataset using the following attribute fields:

| Field     | Description                                         |
| --------- | --------------------------------------------------- |
| ET_RAW    | Original feature count of the dataset               |
| ET_STATUS | Processing status: 0 = Not Processed, 1 = Processed |
| ET_STAMP  | Last recorded processing timestamp                  |

After saving edits in QGIS, tracking information remains associated with the dataset and can be transferred between computers.

No separate SQLite tracking database is required.

## Production Dashboard

The production dashboard provides the following statistics:

- Original Raw Features.
- Current Features.
- Not Processed Features.
- Total Processed Features.
- Total Processed (Raw).
- Production Progress Percentage.
- Last Worked information.

Raw-based production progress is calculated using the original feature count and the current number of unprocessed features.

## Production Symbology

| Processing Status         | Default Appearance             |
| ------------------------- | ------------------------------ |
| Not Processed             | Red outline (#FF0000)          |
| Processed                 | Bright green outline (#00FF00) |
| Polygon Fill              | Transparent                    |
| Default Outline Thickness | 0.6 mm                         |

Colours and outline thickness can be customized through the plugin settings.

## Topology Quality Control

The plugin includes eight independent topology validation tools:

1. Overlap Detection.
2. Gap Detection.
3. Hole Detection.
4. Duplicate Geometry Detection.
5. Null Geometry Detection.
6. Invalid Geometry Detection.
7. Sliver Detection.
8. Multipart Geometry Detection.

Topology tools provide independent execution, result inspection, clearing, and export options.

Detected errors can be inspected using the topology result table and corrected using native QGIS editing tools.

## Feature Comparison

The Feature Comparison tool allows users to compare reference and edited vector datasets.

Comparison results help identify:

- Matched reference features.
- Matched edited features.
- Missing reference features.
- Extra edited features.

Missing reference polygons are highlighted using a bright red 1.2 mm outline and a partially transparent red fill for improved visibility.

## Automatic Backup

The integrated backup system creates periodic snapshots of vector data during active tracking.

Features include:

- User-configurable backup location.
- Configurable backup interval.
- Default backup interval of 10 minutes.
- Two rotating backup snapshots per dataset.
- Support for current vector editing states.

Automatic backups are intended to provide additional data protection and do not replace regular project backups.

## Google Earth Pro Integration

The Google Earth Pro tool allows users to inspect selected map locations using KML-based navigation.

The default camera range is 150 metres and can be customized through the plugin settings.

Google Earth Pro must be installed separately.

## Keyboard Shortcuts

The plugin supports customizable shortcuts through the native QGIS Keyboard Shortcuts settings.

Suggested default shortcuts:

| Action                | Shortcut       |
| --------------------- | -------------- |
| Mark as Processed     | Ctrl + Alt + P |
| Mark as Not Processed | Ctrl + Alt + N |

Users can modify these shortcuts to avoid conflicts with existing QGIS tools.

## Installation

### From the QGIS Plugin Repository

1. Open QGIS.
2. Navigate to Plugins > Manage and Install Plugins.
3. Search for Edit Tracking Tools.
4. Select the plugin and click Install Plugin.

### Manual Installation

1. Download the plugin ZIP file.
2. Open QGIS.
3. Navigate to Plugins > Manage and Install Plugins.
4. Select Install from ZIP.
5. Browse to the downloaded ZIP file.
6. Click Install Plugin.
7. Enable the plugin if required.

## Security and Code Validation

The version 2.3.0 release candidate was subjected to the following development checks:

| Validation                    | Result                                             |
| ----------------------------- | -------------------------------------------------- |
| Python Syntax Validation      | Passed                                             |
| Bandit Security Scan          | No issues identified                               |
| Secret Key Scanning           | No potential secrets detected                      |
| Ruff Critical Code Validation | Passed                                             |
| Pip Audit                     | No known vulnerabilities in the tested environment |
| External SQLite Code Search   | No matching tracking database code detected        |

These results represent development-time checks and do not constitute a comprehensive security certification.

## Known Limitations

- Tracking information must be saved with the dataset to remain persistent.
- Removing tracking fields may result in the loss of production tracking information.
- Deleting every feature may result in the loss of the original raw count.
- Raw-based production statistics do not represent exact original feature lineage after splitting, merging, or deleting features.
- Gap detection depends on geometry configuration, coordinate reference system, and configured thresholds.
- Optional open-gap detection may identify legitimate spaces between features.
- Topology results should be reviewed before making geometry corrections.
- Topology scans should be repeated after editing.
- Performance depends on dataset size, geometry complexity, and system resources.

Testing on a copy of important production data is recommended before deployment.

## Documentation

- [User Guide](USER_GUIDE.md)
- [Changelog](CHANGELOG.md)
- [License](LICENSE)

## Developer

Renju A J

Developed to support efficient GIS production workflows, vector data quality assurance, and geospatial editing.

## License

This project is distributed under the MIT License.

See the LICENSE file for details.

## Disclaimer

Edit Tracking Tools is provided without warranty. Users are responsible for validating results and maintaining appropriate backups of their production datasets.
