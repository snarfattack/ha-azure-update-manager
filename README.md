# Azure Update Manager for Home Assistant

[![Validate](https://github.com/snarfattack/ha-azure-update-manager/actions/workflows/validate.yml/badge.svg)](https://github.com/snarfattack/ha-azure-update-manager/actions/workflows/validate.yml)
[![Tests](https://github.com/snarfattack/ha-azure-update-manager/actions/workflows/tests.yml/badge.svg)](https://github.com/snarfattack/ha-azure-update-manager/actions/workflows/tests.yml)
[![hacs](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://hacs.xyz/docs/faq/custom_repositories)

Pending Windows and Linux updates of your **Azure virtual machines** and **Azure Arc-enabled
servers** show up in Home Assistant next to all your other updates (**Settings → Updates**),
with an **Install** button that runs Azure Update Manager, live progress, notifications when a
run finishes, and a **Restart** button for machines that need one.

Works for anything Azure Update Manager manages, including home lab servers connected through
Azure Arc.

## What you get

For every machine Azure Update Manager knows about, a device with:

| Entity | What it shows |
|---|---|
| `update.<machine>` | Pending updates ("2 updates"), "Reboot required" or up to date. **Install** starts an Update Manager run. |
| `button.<machine>_restart` | Restarts the machine. Only available while a restart is needed. |
| `sensor.<machine>_last_update_run` | The latest run: "12/19 14:54 Succeeded: 1 of 1 installed (User)", with details as attributes. |

### How an install plays out

| Situation | Update entity |
|---|---|
| Install pressed, Azure hasn't started the run yet | **Preparing** |
| Run in progress | **Installing NN %** ("1 of 3 done") |
| Succeeded | **Up to date**, the Settings badge clears straight away |
| Succeeded, restart needed | Stays as **Reboot required**; Install (or Restart) restarts the machine |
| Partly or fully failed | Shows what's left ("1 update") and what failed, and asks Azure for a fresh assessment once |

Runs started elsewhere (Azure portal, maintenance schedules) are tracked and reported the same
way. A newer assessment from Azure always wins over a run result.

### Notifications

When a run finishes: ✅ succeeded, 🔄 restart required, ⚠️ some updates failed, ❌ nothing
installed, with Azure's error messages. Shown as Home Assistant notifications and/or sent to
any `notify` actions you choose (for example your phone).

### Only administrators can install or restart

Install and Restart are refused unless a Home Assistant **administrator** pressed them.
Automations and scripts are refused too, unless you allow them in the options.

## Requirements

- Machines onboarded to **Azure Update Manager** (Azure VMs, or servers connected with
  **Azure Arc**). Turn on **periodic assessment** so pending updates are refreshed daily.
- For **Restart** on Arc-enabled servers: Connected Machine agent **1.33 or later** (uses
  Run command).
- Home Assistant **2024.12** or later.
- Note: Azure bills Update Manager for Arc-enabled servers. Check
  current Azure pricing.

## Azure setup

The integration signs in with a service principal (app registration) that can **read**
Resource Graph and run Update Manager **actions**.

With the Azure CLI (replace the subscription ID):

```bash
SUB=00000000-0000-0000-0000-000000000000

# 1. Service principal with Reader on the subscription (prints appId, password, tenant)
az ad sp create-for-rbac --name ha-azure-update-manager --role Reader --scopes /subscriptions/$SUB

# 2. Custom role for installs, assessments and restarts
#    Edit AssignableScopes in azure/role-update-manager-ha.json to your subscription first.
az role definition create --role-definition azure/role-update-manager-ha.json

# 3. Give the service principal that role
az role assignment create --assignee <appId> \
  --role "Home Assistant Update Manager" --scope /subscriptions/$SUB
```

Write down `tenant`, `appId` and `password` (the client secret). Secrets expire (by default
after a year); Home Assistant will ask for a new one when that happens.

Only want to **see** updates? Skip steps 2 and 3: Reader is enough, Install and Restart will
then fail with a permission error.

## Installation

### HACS (custom repository)

1. HACS → ⋮ → **Custom repositories** → add `https://github.com/snarfattack/ha-azure-update-manager`,
   type **Integration**.
2. Search for **Azure Update Manager**, download it, restart Home Assistant.

### Manual

Copy `custom_components/azure_update_manager` (including its `brand` folder) into your `config/custom_components/` folder and
restart Home Assistant.

## Configuration

**Settings → Devices & services → Add integration → Azure Update Manager**, then enter:

- Tenant ID
- Client (application) ID
- Client secret
- Subscription IDs (comma-separated)

### Options

**Settings → Devices & services → Azure Update Manager → Configure**:

| Option | Default | Meaning |
|---|---|---|
| Never restart during updates | none | Updates install with restart set to Never. The machine then shows "Reboot required" and you restart it with Install or Restart, when it suits you (for example a Hyper-V host running Home Assistant itself). |
| Hide machines | none | Machines to leave out. |
| Don't count these classifications | none | For example `Definition`: Microsoft Defender updates those itself, several times a day, so they'd otherwise show up after almost every assessment. |
| Show notifications in Home Assistant | on | Notifications in the sidebar (visible to all users). |
| Also send to these notify actions | none | For example `notify.mobile_app_my_phone`. |
| Notify on successful runs too | on | Off: only failures and restarts are reported. |
| Allow automations and scripts | off | Lets automations install updates and restart machines. |

## Good to know

- Azure Update Manager publishes results to Azure Resource Graph; the integration polls it
  every 2 minutes. Progress counts only appear once a machine actually starts installing
  (searching and downloading shows 0 %).
- Restarting a machine that hosts Home Assistant (for example a Hyper-V host) also restarts
  Home Assistant. That's fine: the restart is remembered and picked up afterwards. Make sure
  your VMs start automatically with the host.
- Installs use the classifications Critical, Security, Update rollups, Feature packs, Service
  packs, Definitions, Tools and Updates on Windows, and Critical, Security and Other on Linux.

## Troubleshooting

Enable debug logging:

```yaml
logger:
  logs:
    custom_components.azure_update_manager: debug
```

- **"forbidden" during setup**: the service principal lacks Reader on the subscription.
- **Install fails with 403**: the custom role from step 2 is missing.
- **Install says the machine is busy**: another Update Manager operation is running on it.

## Disclaimer

Not affiliated with or endorsed by Microsoft. Azure and Azure Arc are trademarks of Microsoft.
