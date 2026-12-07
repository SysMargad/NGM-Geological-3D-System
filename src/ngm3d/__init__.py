"""NGM Geological 3D System - live Google Drive pXRF 3D dashboard.

One reusable engine and one standard template (NGM-3D-v1): any authorised Google Drive
folder of drillhole data is read live, processed in memory (discovery -> normalisation ->
QA/QC -> trajectories -> 3D model) and shown in the dashboard. No geological data is stored.
"""

__version__ = "3.0.0"
TEMPLATE_ID = "NGM-3D-v1"
