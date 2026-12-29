# Edit Tracking Tools — User Guide

**Version:** 2.3.0  
**Developer:** Renju A J

## 1. Introduction

Edit Tracking Tools is designed to assist GIS professionals with vector data editing, production monitoring, topology validation, feature comparison, and automatic data backups within QGIS.

This guide explains the main features and recommended workflows of the plugin.

## 2. Installation

1. Open QGIS.
2. Navigate to Plugins > Manage and Install Plugins.
3. Select Install from ZIP for manual installation.
4. Select the Edit Tracking Tools ZIP file.
5. Click Install Plugin.
6. Open the plugin from the QGIS toolbar or Plugins menu.

## 3. Getting Started

Load the required vector dataset into QGIS and select the layer to be tracked.

Ensure that the dataset supports attribute editing and that you have the necessary write permissions.

It is recommended to create a backup before initializing tracking on important production data.

## 4. Tracking Controls

### Start

Use Start when working with a new dataset that has not been initialized for edit tracking.

The plugin initializes the required tracking attributes and records the original feature count.

### Resume

Use Resume when continuing work on a previously initialized dataset.

Existing tracking information is read from the dataset attributes.

If the original raw count is missing, the plugin may request the verified original feature count.

Enter the actual original count rather than the current feature count.

### Stop

Use Stop to discontinue active tracking.

Existing tracking attributes remain associated with the dataset.

Use Resume to continue tracking later.

Always save required edits using the native QGIS Save Edits functionality.

## 5. Tracking Attributes

| Field     | Purpose                           |
| --------- | --------------------------------- |
| ET_RAW    | Stores the original feature count |
| ET_STATUS | Stores the processing status      |
| ET_STAMP  | Stores the processing timestamp   |

Processing status values:

- 0: Not Processed.
- 1: Processed.

Do not manually remove or modify these fields unless you understand the consequences.

Tracking attributes are stored within the dataset rather than in a separate tracking database.

## 6. Production Dashboard

### Original Raw

Displays the original feature count recorded during initialization.

### Current Features

Displays the current number of features in the dataset.

### Not Processed

Displays the number of features classified as not processed.

### Total Processed

Displays the number of current features classified as processed.

### Total Processed (Raw)

Calculated as:

    Original Raw - Not Processed

### Production Progress

Calculated as:

    (Total Processed Raw / Original Raw) × 100

### Example

| Statistic             | Value |
| --------------------- | ----: |
| Original Raw          | 2,000 |
| Current Features      | 2,053 |
| Not Processed         | 1,200 |
| Total Processed       |   853 |
| Total Processed (Raw) |   800 |
| Production Progress   |   40% |

Raw-based progress is a production monitoring metric and does not represent exact original feature lineage.

## 7. Processing Status

### Automatic Tracking

During active tracking, supported editing operations update feature processing information.

Review the resulting status after geometry editing, splitting, merging, undo, or redo operations.

### Mark as Processed

Select the required features and use the Mark as Processed action.

The selected features are assigned processed status.

### Mark as Not Processed

Select the required features and use the Mark as Not Processed action.

The selected features are returned to the not-processed classification.

## 8. Symbology Settings

The default polygon symbology uses transparent fills and coloured outlines.

| Category      | Default Colour         |
| ------------- | ---------------------- |
| Not Processed | Red (#FF0000)          |
| Processed     | Bright Green (#00FF00) |

Default outline thickness: 0.6 mm.

Open the Colours settings to customize processing colours and outline thickness.

Use the reset option to restore the default settings.

## 9. Attribute Health Validation

The Attribute Health indicators help identify tracking attribute inconsistencies.

The indicators include:

- ET_RAW validation.
- ET_STATUS validation.
- ET_STAMP validation.
- Session untracked indicator.

Click an available health count to inspect or select affected features.

A missing timestamp is not necessarily an error for a feature that has not been processed.

Attribute validation does not automatically delete affected features.

The untracked indicator is advisory and session-based. It is not a persistent edit history.

## 10. Date and Time Filtering

Use the available date and time filtering controls to inspect recorded production activity for a selected period.

Filtering is based on stored processing timestamps.

The timestamp represents the recorded processing time rather than a complete history of every editing operation.

## 11. Topology Quality Control

Open the Topology tab to access the independent geometry validation tools.

### Overlap Detection

Identifies overlapping polygon geometries.

Review detected overlaps and correct unintended overlapping areas using QGIS editing tools.

### Gap Detection

Identifies enclosed gaps between polygon geometries.

Gap detection uses configurable thresholds.

Optional open-gap detection can identify additional narrow gap candidates and requires careful manual verification.

A suitable projected coordinate reference system is recommended for distance and area-based checks.

### Hole Detection

Identifies interior holes within polygon geometries.

Some holes may be legitimate and should not be removed without verification.

### Duplicate Geometry Detection

Identifies features with duplicate geometries.

Review attribute information before deleting duplicate features.

### Null Geometry Detection

Identifies features without valid spatial geometry.

The dedicated null geometry removal action should be used only after reviewing affected features and confirming the operation.

### Invalid Geometry Detection

Identifies geometries that fail geometry validity checks.

Use appropriate QGIS geometry correction tools after reviewing the reported errors.

### Sliver Detection

Identifies small polygon features based on configured area thresholds.

Adjust thresholds according to the dataset scale and production specifications.

### Multipart Geometry Detection

Identifies features containing more than one actual geometry part.

A single-part feature stored using a multipart geometry type is not automatically treated as a multipart error.

## 12. Topology Result Management

Individual topology tools provide controls for running checks, viewing results, clearing results, and exporting results.

Use Run All to execute the available topology checks.

Use the result inspector to:

- Select affected source features.
- Select all applicable results.
- Zoom to detected errors.

Topology results represent the dataset state at the time of scanning.

After correcting geometry errors, clear outdated results and run the relevant checks again.

## 13. Geometry Correction

Geometry corrections should be performed using native QGIS editing tools.

The plugin does not provide an automatic click-to-fill gap correction tool.

Recommended workflow:

1. Run the required topology check.
2. Inspect the detected errors.
3. Select or zoom to affected features.
4. Correct the geometry using QGIS editing tools.
5. Save the required edits.
6. Run the topology check again.
7. Verify the corrected results.

## 14. Feature Comparison

The Feature Comparison tool helps identify differences between reference and edited vector datasets.

### Workflow

1. Open Feature Comparison.
2. Select the Reference layer.
3. Select the Edited layer.
4. Choose the appropriate comparison mode.
5. Run the comparison.
6. Review the generated result layers.

Available comparison modes include Feature Match and Geometry Difference.

### Comparison Results

| Result            | Description                                          |
| ----------------- | ---------------------------------------------------- |
| Matched Reference | Reference features identified as matched             |
| Matched Edited    | Edited features identified as matched                |
| Missing Reference | Reference features without the required match        |
| Extra Edited      | Edited features without the required reference match |

Missing reference polygons use a bright red outline with a thickness of 1.2 mm and approximately 25% red fill opacity.

Comparison results should be manually verified before making production corrections.

## 15. Automatic Backup

The automatic backup system provides additional protection during active tracking.

### Configuration

1. Open the backup settings.
2. Select the required backup folder.
3. Configure the backup interval.
4. Start or resume tracking.
5. Verify that backup snapshots are created in the selected location.

Default backup interval: 10 minutes.

The backup system maintains two rotating snapshots per dataset.

Ensure that sufficient disk space and write permissions are available.

Automatic backups do not replace regular dataset and project backups.

## 16. Google Earth Pro Integration

Google Earth Pro must be installed on the computer.

### Workflow

1. Activate the Google Earth Pro tool.
2. Click the required location on the QGIS map.
3. Allow the generated KML location to open in Google Earth Pro.
4. Inspect the corresponding location.

The default camera range is 150 metres.

Use the Google Earth settings button to customize the camera range.

The tool requests a top-view camera orientation and returns QGIS to the Pan tool after location selection.

## 17. Keyboard Shortcuts

Suggested default shortcuts:

| Action                | Shortcut       |
| --------------------- | -------------- |
| Mark as Processed     | Ctrl + Alt + P |
| Mark as Not Processed | Ctrl + Alt + N |

To customize shortcuts:

1. Open QGIS Settings.
2. Select Keyboard Shortcuts.
3. Search for the relevant plugin action.
4. Assign the preferred shortcut.
5. Check for conflicts with existing shortcuts.

## 18. Continuing Work on Another Computer

1. Save all required dataset edits in QGIS.
2. Transfer the complete vector dataset to the destination computer.
3. Install Edit Tracking Tools.
4. Load the transferred dataset.
5. Select the dataset and click Resume.
6. Verify the original raw count and processing statistics.

For Shapefiles, transfer all associated dataset files together.

A separate tracking history database is not required.

## 19. Recommended Production Workflow

1. Create an initial dataset backup.
2. Load the production dataset.
3. Start or resume tracking.
4. Configure production symbology.
5. Configure automatic backups.
6. Perform vector editing.
7. Review processing statistics.
8. Run topology validation.
9. Correct identified geometry errors.
10. Perform feature comparison when required.
11. Save all required edits.
12. Verify the final dataset.
13. Stop tracking when work is completed.

## 20. Troubleshooting

### Resume Is Unavailable

Check whether the selected layer contains initialized tracking attributes and whether the layer is suitable for editing.

### Original Raw Count Is Missing

Enter the verified original feature count when requested.

Do not substitute the current feature count unless it is the actual original count.

### Gap Detection Returns No Results

Review the coordinate reference system, geometry configuration, and gap detection thresholds.

Not every open space is an enclosed topology gap.

### Backup Is Not Created

Check the backup folder, write permissions, available disk space, backup interval, and active tracking status.

### Processing Colours Are Not Displayed

Verify the selected layer, tracking status, processing attributes, and colour settings.

### Google Earth Pro Does Not Open

Verify that Google Earth Pro is installed and that KML files can be opened on the computer.

## 21. Important Limitations

- Save edits to preserve tracking information.
- Tracking fields must remain associated with the dataset.
- Deleting all features may result in the loss of the original raw count.
- Raw-based progress is not an exact feature lineage calculation.
- The plugin does not maintain a persistent external deletion history.
- Topology results may become outdated after editing.
- Gap and sliver detection depend on appropriate thresholds and coordinate reference systems.
- Large and complex datasets may require additional processing time.
- Automatic backups should not be treated as the only recovery mechanism.

Always validate the plugin on representative datasets before using it in critical production workflows.

## 22. Developer and License

Developer: Renju A J

License: MIT

For release information, refer to CHANGELOG.md.
