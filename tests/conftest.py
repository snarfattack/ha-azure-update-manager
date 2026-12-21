"""Shared fixtures."""
from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.azure_update_manager.const import (
    CONF_CLIENT_ID,
    CONF_CLIENT_SECRET,
    CONF_SUBSCRIPTIONS,
    CONF_TENANT_ID,
    DOMAIN,
)

SUB = "f1f9066e-047a-4b41-bd74-d6cb55ff6f96"
T420 = f"/subscriptions/{SUB}/resourceGroups/home/providers/Microsoft.HybridCompute/machines/T420"
WEB = f"/subscriptions/{SUB}/resourceGroups/web/providers/Microsoft.Compute/virtualMachines/web1"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


def iso(delta_minutes: float = 0) -> str:
    return (dt_util.utcnow() + timedelta(minutes=delta_minutes)).isoformat()


@pytest.fixture
def assessments():
    return [
        {"machineId": T420, "osType": "Windows", "runStatus": "Succeeded",
         "assessedAt": iso(-120), "rebootPending": False,
         "counts": {"Security": 1, "Definition": 1}},
        {"machineId": WEB, "osType": "Linux", "runStatus": "Succeeded",
         "assessedAt": iso(-120), "rebootPending": False, "counts": {}},
    ]


@pytest.fixture
def runs():
    return []


@pytest.fixture
def machines():
    return [{"machineId": T420}, {"machineId": WEB}]


@pytest.fixture
def patches():
    # Matches the T420 assessment above: 1 Security + 1 Definition.
    return [
        {"machineId": T420, "patchName": "2026-12 Cumulative Update for Windows Server (KB5050001)",
         "kbId": "5050001", "version": "", "classifications": ["Security"]},
        {"machineId": T420, "patchName": "Security Intelligence Update for Microsoft Defender",
         "kbId": "2267602", "version": "1.421.0.0", "classifications": ["Definition"]},
    ]


@pytest.fixture
def client(machines, assessments, runs, patches):
    with patch(
        "custom_components.azure_update_manager.AzureClient", autospec=True
    ) as cls, patch(
        "custom_components.azure_update_manager.config_flow.AzureClient", new=cls
    ):
        inst = cls.return_value
        inst.machines = AsyncMock(side_effect=lambda: machines)
        inst.assessments = AsyncMock(side_effect=lambda: assessments)
        inst.runs = AsyncMock(side_effect=lambda: runs)
        inst.patches = AsyncMock(side_effect=lambda: patches)
        inst.install_patches = AsyncMock(return_value="https://op/1")
        inst.assess_patches = AsyncMock()
        inst.operation_status = AsyncMock(return_value={"status": "InProgress"})
        inst.restart_vm = AsyncMock()
        inst.arc_location = AsyncMock(return_value="centralus")
        inst.arc_run_command = AsyncMock()
        inst.arc_delete_run_command = AsyncMock()
        yield inst


@pytest.fixture
def entry():
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id="tenant_client",
        data={
            CONF_TENANT_ID: "11111111-1111-1111-1111-111111111111",
            CONF_CLIENT_ID: "22222222-2222-2222-2222-222222222222",
            CONF_CLIENT_SECRET: "secret",
            CONF_SUBSCRIPTIONS: [SUB],
        },
        options={"never_reboot": ["T420"]},
    )
