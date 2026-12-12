# User guide — Edit Tracking Tools 2.2.1

## 1. Install and upgrade safely
Back up the GIS dataset (all Shapefile components or GeoPackage) and QGIS profile/history. Save or roll back pending edits before replacing the plugin. Install the ZIP using Plugins > Manage and Install Plugins > Install from ZIP. Enable the plugin and open its dock. Do not assume old 1.0.1 edit flags migrate automatically; retain the original fields and verify counts on a copy.

## 2. Production monitoring
Select a vector layer explicitly in Dashboard, then Start/Resume. Confirm initialization on a new dataset. ET_STATUS is integer (0 not processed, 1 processed); ET_STAMP is local text timestamp YYYY-MM-DD HH:MM:SS. Do not manually modify these fields. Existing compatible fields can resume without resetting. Original Raw is the starting baseline, Current Features is the present feature count, Not Processed and Total Processed describe current features. Edit using native QGIS tools and save explicitly. Stop disconnects monitoring without saving or discarding edits; dashboard hides while stopped. Resume to continue. Test undo/redo and split/merge on copies for your provider.

Select features and use Mark as Reviewed for acceptable existing geometry, Unmark Review to reverse eligible session reviews, or Mark as Not Processed to reset status. Colors changes the native source renderer; preserve any previous style separately. New features created in recognized edit commands are processed; recognized paste commands are raw. Edits outside named commands may not be tracked reliably.

## 3. Shift reports
Choose start and end date/time and Apply Filter. Start is inclusive, end exclusive; counts use current processed features and their stored timestamp, not every historical edit event. Export CSV. Choose count, area or length metrics as appropriate to geometry.

## 4. Deleted features and topology
Save edits to record committed physical deletions. Show Deleted opens the inspector; inspect ghost geometry and validate intentional deletions. Records may remain after replacement geometry is digitized. A feature created and deleted before its first commit may not appear. History can be unavailable if reconciliation fails.

Open Topology, select the layer and applicable geometry rules, and Scan All. Inspect errors before repair; export results if needed. Use accepted exceptions for legitimate holes or other supported findings. Internal footprint gaps require a suitable original baseline. Findings such as road dangles or small polygons are candidates, not necessarily errors. Re-scan after edits. Use native Undo/Save/Rollback as appropriate.

## 5. Reference comparison
Open Feature Comparison, select target and reference layers, choose matching options (including touch or geometry difference where appropriate), then run. Inspect missing/extra/matched results. Outputs are temporary read-only layers; export with QGIS if required. Matching is not proof of positional accuracy.

## 6. Automatic backup
Select the desired layer in Dashboard. Open Automatic Backup, enable it, choose an existing folder and interval (default 10 minutes), optionally enable the five-second notification, and save settings. Backup Now creates a snapshot immediately. No layer selected means no scheduled backup. Changing selection restarts the interval; stopping tracking does not stop backup. In-flight backups may finish for the previous layer.

Example: ETT_Buildings_01_2026-12-12_10-20-00.zip. Same-second collisions may add a suffix. Two successful snapshots per dataset are retained; separate source identities are isolated even with identical names. Shapefile snapshots contain snapshot.shp and sidecars; other vector sources export to snapshot.gpkg. Optional tracking.sqlite may also be present. To restore, extract to a separate folder, load the snapshot in QGIS, verify geometry/attributes and save to the intended destination only after review. Never overwrite live data blindly. Backups include live unsaved edits but do not commit the source. No forced crash backup or backup-on-save is provided; export may briefly block QGIS. Keep independent long-term backups.

## 7. Shift handover and utilities
Save GIS data, then Export ZIP for tracking history. Transfer the GIS dataset separately along with the tracking ZIP. On the receiving machine load the matching dataset and Import ZIP; verify identity and counts before resuming. History ZIP is not a vector data backup. Use Remove NULL Geometry only after reviewing affected features. Google Earth Pro must be installed and working separately.

## 8. Troubleshooting
Check layer editability, provider permissions, valid backup folder, matching history and QGIS message log. Use a separate profile and copies to reproduce problems. Report QGIS version and steps. Review reversal across sessions and legacy 1.0.1 migration are not guaranteed. Test compatibility with your exact QGIS version.
