"""'Last update run' sensors."""
from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import AzureUpdateConfigEntry, AzureUpdateCoordinator
from .entity import AzureMachineEntity, add_machine_entities

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: AzureUpdateConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    entry.async_on_unload(
        add_machine_entities(
            coordinator, async_add_entities, lambda c, s: [AzureMachineLastRun(c, s)]
        )
    )


class AzureMachineLastRun(AzureMachineEntity, SensorEntity):
    """Text summary of the latest update run (or what's happening right now)."""

    _attr_translation_key = "last_run"

    def __init__(self, coordinator: AzureUpdateCoordinator, slug: str) -> None:
        super().__init__(coordinator, slug, "last_run")

    @property
    def native_value(self) -> str | None:
        if not self.view or not self.view.last_result:
            return None
        return self.view.last_result[:255]

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if not self.view:
            return None
        run = self.view.last_run or {}
        return {
            "pending_updates": self.view.pending_counts,
            "assessed_at": self.view.assessed_at,
            "run_status": run.get("runStatus"),
            "run_started": run.get("startedAt"),
            "run_finished": run.get("modifiedAt"),
            "installed": run.get("installed"),
            "failed": run.get("failed"),
            "not_installed": run.get("pending"),
            "reboot_status": run.get("reboot"),
            "started_by": run.get("startedBy"),
        }
