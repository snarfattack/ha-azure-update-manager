"""Config flow tests."""
from __future__ import annotations

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.azure_update_manager.api import AzureAuthError
from custom_components.azure_update_manager.const import DOMAIN

INPUT = {
    "tenant_id": "11111111-1111-1111-1111-111111111111",
    "client_id": "22222222-2222-2222-2222-222222222222",
    "client_secret": "secret",
    "subscriptions": "f1f9066e-047a-4b41-bd74-d6cb55ff6f96",
}


async def test_user_flow(hass: HomeAssistant, client) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(result["flow_id"], INPUT)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["subscriptions"] == ["f1f9066e-047a-4b41-bd74-d6cb55ff6f96"]


async def test_bad_guid(hass: HomeAssistant, client) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**INPUT, "tenant_id": "<tenant>"}
    )
    assert result["errors"] == {"tenant_id": "invalid_guid"}


async def test_invalid_auth(hass: HomeAssistant, client) -> None:
    client.assessments.side_effect = AzureAuthError(401, "bad secret")
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], INPUT)
    assert result["errors"] == {"base": "invalid_auth"}


async def test_options_flow(hass: HomeAssistant, client, entry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"never_reboot": ["T420"], "ignore_classifications": ["Definition"]},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["ignore_classifications"] == ["Definition"]


async def test_reauth(hass: HomeAssistant, client, entry) -> None:
    from custom_components.azure_update_manager.api import AzureAuthError

    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Secret expired: the next poll starts a reauth flow
    client.assessments.side_effect = AzureAuthError(401, "expired")
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flows and flows[0]["context"]["source"] == "reauth"

    client.assessments.side_effect = None
    client.assessments.return_value = []
    result = await hass.config_entries.flow.async_configure(
        flows[0]["flow_id"], {"client_secret": "new-secret"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data["client_secret"] == "new-secret"
