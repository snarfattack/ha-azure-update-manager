"""End-to-end tests with a mocked Azure."""
from __future__ import annotations

import pytest
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .conftest import T420, WEB, iso


async def _setup(hass: HomeAssistant, entry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_entities(hass: HomeAssistant, client, entry) -> None:
    await _setup(hass, entry)
    t420 = hass.states.get("update.t420")
    assert t420.state == "on"
    assert t420.attributes["latest_version"] == "2 updates"
    assert hass.states.get("update.web1").state == "off"
    assert hass.states.get("sensor.t420_last_update_run") is not None
    assert hass.states.get("button.t420_restart").state == "unavailable"


async def test_deleted_machine_hidden(hass: HomeAssistant, client, entry, assessments) -> None:
    # Resource Graph still returns patch results of a deleted machine for a while.
    gone = T420.replace("/T420", "/k8sn1")
    assessments.append({"machineId": gone, "osType": "Linux", "runStatus": "Succeeded",
                        "assessedAt": iso(-60), "rebootPending": False, "counts": {}})
    await _setup(hass, entry)
    assert hass.states.get("update.t420") is not None
    assert hass.states.get("update.k8sn1") is None
    assert "k8sn1" not in entry.runtime_data.data


async def test_ignore_definitions(hass: HomeAssistant, client, entry) -> None:
    entry = entry.__class__(
        domain=entry.domain, unique_id="x", data=entry.data,
        options={"ignore_classifications": ["Definition"]},
    )
    await _setup(hass, entry)
    assert hass.states.get("update.t420").attributes["latest_version"] == "1 update"


async def test_install_admin(hass: HomeAssistant, client, entry, hass_admin_user) -> None:
    await _setup(hass, entry)
    await hass.services.async_call(
        "update", "install", {"entity_id": "update.t420"},
        blocking=True, context=Context(user_id=hass_admin_user.id),
    )
    body = client.install_patches.call_args.args[1]
    assert body["rebootSetting"] == "Never"          # T420 is in never_reboot
    assert "windowsParameters" in body
    state = hass.states.get("update.t420")
    assert state.attributes["in_progress"] is True     # "Preparing"
    assert state.attributes["update_percentage"] is None


async def test_install_non_admin_refused(hass: HomeAssistant, client, entry) -> None:
    await _setup(hass, entry)
    await hass.auth.async_create_user("Owner", group_ids=["system-admin"])  # first user = owner
    user = await hass.auth.async_create_user("Bob", group_ids=["system-users"])
    assert not user.is_admin
    # Newer HA (2026.10.4; not 2026.2.3) makes update.install admin-only itself and raises
    # Unauthorized before our entity runs; older HA reaches our own async_require_admin check.
    with pytest.raises(HomeAssistantError, match="Unauthorized|Bob is not an administrator"):
        await hass.services.async_call(
            "update", "install", {"entity_id": "update.t420"},
            blocking=True, context=Context(user_id=user.id),
        )
    client.install_patches.assert_not_called()


async def test_install_automation_refused(hass: HomeAssistant, client, entry) -> None:
    await _setup(hass, entry)
    with pytest.raises(HomeAssistantError, match="automations"):
        await hass.services.async_call(
            "update", "install", {"entity_id": "update.t420"}, blocking=True
        )
    client.install_patches.assert_not_called()


async def test_progress_and_reboot_then_restart(
    hass: HomeAssistant, client, entry, runs, hass_admin_user
) -> None:
    runs.append({"machineId": T420, "runId": "r1", "runStatus": "InProgress",
                 "startedAt": iso(-5), "modifiedAt": iso(-1), "installed": 1,
                 "failed": 0, "pending": 1, "reboot": "NotNeeded", "startedBy": "User"})
    await _setup(hass, entry)
    state = hass.states.get("update.t420")
    assert state.attributes["in_progress"] is True
    assert state.attributes["update_percentage"] == 50

    runs[0].update(runStatus="CompletedWithWarnings", installed=2, pending=0,
                   reboot="Required", modifiedAt=iso(0))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    state = hass.states.get("update.t420")
    assert state.state == "on"
    assert state.attributes["latest_version"] == "Reboot required"
    assert hass.states.get("button.t420_restart").state != "unavailable"

    # Install now means restart (Arc -> Run command)
    await hass.services.async_call(
        "update", "install", {"entity_id": "update.t420"},
        blocking=True, context=Context(user_id=hass_admin_user.id),
    )
    client.install_patches.assert_not_called()
    assert "shutdown.exe /r" in client.arc_run_command.call_args.args[3]
    state = hass.states.get("update.t420")
    assert state.attributes["in_progress"] is True
    assert hass.states.get("button.t420_restart").state == "unavailable"


async def test_success_clears_without_reassess(
    hass: HomeAssistant, client, entry, runs
) -> None:
    runs.append({"machineId": T420, "runId": "r1", "runStatus": "Succeeded",
                 "startedAt": iso(-5), "modifiedAt": iso(-1), "installed": 2,
                 "failed": 0, "pending": 0, "reboot": "NotNeeded"})
    await _setup(hass, entry)
    assert hass.states.get("update.t420").state == "off"
    client.assess_patches.assert_not_called()


async def test_partial_failure_reassesses_once(
    hass: HomeAssistant, client, entry, runs
) -> None:
    runs.append({"machineId": T420, "runId": "r1", "runStatus": "CompletedWithWarnings",
                 "startedAt": iso(-5), "modifiedAt": iso(-1), "installed": 1,
                 "failed": 1, "pending": 0, "reboot": "NotNeeded"})
    await _setup(hass, entry)
    state = hass.states.get("update.t420")
    assert state.attributes["latest_version"] == "1 update"
    assert "1 failed" in state.attributes["release_summary"]
    await entry.runtime_data.async_refresh()
    assert client.assess_patches.call_count == 1


async def _release_notes(hass: HomeAssistant, hass_ws_client, entity_id: str) -> str | None:
    ws = await hass_ws_client(hass)
    await ws.send_json({"id": 1, "type": "update/release_notes", "entity_id": entity_id})
    msg = await ws.receive_json()
    assert msg["success"], msg
    return msg["result"]


async def test_release_notes_list_patches(
    hass: HomeAssistant, client, entry, hass_ws_client
) -> None:
    await _setup(hass, entry)
    notes = await _release_notes(hass, hass_ws_client, "update.t420")
    summary, patch_list = notes.split("\n\n")
    assert summary.startswith("Security: 1, Definition: 1 (assessed ")
    assert patch_list == (
        "- 2026-12 Cumulative Update for Windows Server (KB5050001) · Security\n"
        "- Security Intelligence Update for Microsoft Defender (KB2267602) 1.421.0.0 · Definition"
    )
    web = await _release_notes(hass, hass_ws_client, "update.web1")
    assert web.startswith("No pending updates")
    assert "\n- " not in web


async def test_release_notes_ignore_lingering_patch_rows(
    hass: HomeAssistant, client, entry, patches, hass_ws_client
) -> None:
    # Assessment says nothing is pending, but old patch rows are still in Resource Graph.
    patches.append({"machineId": WEB, "patchName": "openssl", "kbId": "",
                    "version": "3.0.13", "classifications": ["Security"]})
    await _setup(hass, entry)
    assert "openssl" not in await _release_notes(hass, hass_ws_client, "update.web1")


@pytest.mark.parametrize(
    ("entity", "machine", "expected"),
    [
        # web1: Linux, may restart, nothing counted in the assessment
        ("update.web1", WEB, "Installing, running 12 min. Azure reports counts when the run "
                             "finishes; the machine may restart."),
        # T420: in never_reboot
        ("update.t420", T420, "Installing 2 updates, running 12 min. Azure reports counts when "
                              "the run finishes."),
    ],
)
async def test_installing_without_counts(
    hass: HomeAssistant, client, entry, runs, hass_ws_client, entity, machine, expected
) -> None:
    runs.append({"machineId": machine, "runId": "r1", "runStatus": "InProgress",
                 "startedAt": iso(-12.5), "modifiedAt": iso(-1), "installed": 0,
                 "failed": 0, "pending": 0, "reboot": "NotNeeded", "startedBy": "User"})
    await _setup(hass, entry)
    state = hass.states.get(entity)
    assert state.attributes["in_progress"] is True
    assert state.attributes["update_percentage"] == 0
    assert state.attributes["release_summary"] == expected
    notes = await _release_notes(hass, hass_ws_client, entity)
    assert notes.startswith(expected)


async def test_release_notes_skip_ignored_classifications(
    hass: HomeAssistant, client, entry, hass_ws_client
) -> None:
    entry = entry.__class__(
        domain=entry.domain, unique_id="x", data=entry.data,
        options={"ignore_classifications": ["Definition"]},
    )
    await _setup(hass, entry)
    notes = await _release_notes(hass, hass_ws_client, "update.t420")
    assert "KB5050001" in notes
    assert "Defender" not in notes


async def test_release_notes_hidden_after_finished_run(
    hass: HomeAssistant, client, entry, runs, hass_ws_client
) -> None:
    # The run is newer than the assessment, so the patch list is stale: don't show it.
    runs.append({"machineId": T420, "runId": "r1", "runStatus": "CompletedWithWarnings",
                 "startedAt": iso(-5), "modifiedAt": iso(-1), "installed": 1,
                 "failed": 1, "pending": 0, "reboot": "NotNeeded"})
    await _setup(hass, entry)
    notes = await _release_notes(hass, hass_ws_client, "update.t420")
    assert "1 failed" in notes
    assert "KB5050001" not in notes


async def test_patch_list_failure_does_not_fail_poll(
    hass: HomeAssistant, client, entry, hass_ws_client
) -> None:
    from custom_components.azure_update_manager.api import AzureError

    client.patches.side_effect = AzureError(500, "boom")
    await _setup(hass, entry)
    assert hass.states.get("update.t420").attributes["latest_version"] == "2 updates"
    assert "KB" not in await _release_notes(hass, hass_ws_client, "update.t420")


async def test_notification_on_new_run(hass: HomeAssistant, client, entry, runs) -> None:
    await _setup(hass, entry)          # first poll: history only, no notification
    runs.append({"machineId": T420, "runId": "r2", "runStatus": "Succeeded",
                 "startedAt": iso(-3), "modifiedAt": iso(0), "installed": 1,
                 "failed": 0, "pending": 0, "reboot": "NotNeeded"})
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    from homeassistant.components.persistent_notification import _async_get_or_create_notifications
    notes = _async_get_or_create_notifications(hass)
    assert any("Succeeded" in n["title"] for n in notes.values())
