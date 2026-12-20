"""Constants for the Azure Update Manager integration."""
from __future__ import annotations

from datetime import timedelta

DOMAIN = "azure_update_manager"

CONF_TENANT_ID = "tenant_id"
CONF_CLIENT_ID = "client_id"
CONF_CLIENT_SECRET = "client_secret"
CONF_SUBSCRIPTIONS = "subscriptions"

OPT_NEVER_REBOOT = "never_reboot"
OPT_EXCLUDE = "exclude"
OPT_IGNORE_CLASSIFICATIONS = "ignore_classifications"
OPT_NOTIFY_SERVICES = "notify_services"
OPT_NOTIFY_SUCCESS = "notify_success"
OPT_PERSISTENT_NOTIFICATIONS = "persistent_notifications"
OPT_ALLOW_AUTOMATIONS = "allow_automations"

CLASSIFICATIONS = [
    "Critical",
    "Security",
    "UpdateRollup",
    "FeaturePack",
    "ServicePack",
    "Definition",
    "Tools",
    "Updates",
    "Other",
]

WINDOWS_INSTALL_CLASSIFICATIONS = [
    "Critical",
    "Security",
    "UpdateRollUp",
    "FeaturePack",
    "ServicePack",
    "Definition",
    "Tools",
    "Updates",
]
LINUX_INSTALL_CLASSIFICATIONS = ["Critical", "Security", "Other"]

SCAN_INTERVAL = timedelta(minutes=2)
REQUEST_TIMEOUT = timedelta(minutes=30)        # Azure never started the install run
RESTART_DELAY_SECONDS = 60                     # between the command and the restart
RESTART_ASSESS_AFTER = timedelta(minutes=6)    # re-assess once the machine should be back
RESTART_TIMEOUT = timedelta(minutes=60)
MAX_INSTALL_DURATION = "PT2H"

API_ARM = "https://management.azure.com"
API_LOGIN = "https://login.microsoftonline.com"
API_VERSION_ARG = "2022-10-01"
API_VERSION_VM = "2024-03-01"         # Microsoft.Compute/virtualMachines
API_VERSION_ARC = "2022-12-27"        # Microsoft.HybridCompute/machines
API_VERSION_ARC_RUN = "2025-01-13"    # Microsoft.HybridCompute/machines/runCommands

RUNNING_OPERATION_STATES = (
    "", "InProgress", "NotStarted", "Running", "Accepted", "Creating", "Updating",
)

LATEST_CURRENT = "current"
LATEST_REBOOT = "Reboot required"

STORAGE_VERSION = 1
