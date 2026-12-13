# Version 2.2.2 compatibility maintenance

Base: exact v2.2.1 release ZIP. Updated four reported enum references: QgsVertexMarker.IconType.ICON_CIRCLE, QgsVectorFileWriter.WriterError.NoError (two locations), and Qgis.WkbType.GeometryCollection (canonical QGIS enum). Renamed five ambiguous Python variable bindings without changing their roles. No scanner suppressions added.

Python compilation passed. AST check found no ambiguous l/I/O variable bindings in plugin Python modules. Regression suite recovered from Beta17.3 (not included in release ZIP): 135 tests, 133 passed, 2 skipped. Existing ResourceWarning in test code. Live QGIS, Bandit, detect-secrets, Flake8 and official Qt6 checker not available in build environment; rerun before submission. Previous v2.2.1 official security result does not certify this new build.
