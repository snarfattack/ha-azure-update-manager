"""Restart buttons: available while a machine needs a restart."""
from __future__ import annotations

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import AzureUpdateConfigEntry, AzureUpdateCoordinator
from .entity import AzureMachineEntity, add_machine_entities, async_require_admin

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant, entry: AzureUpdateConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    entry.async_on_unload(
        add_machine_entities(
            coordinator, async_add_entities, lambda c, s: [AzureMachineRestart(c, s)]
        )
    )


class AzureMachineRestart(AzureMachineEntity, ButtonEntity):
    """Restart the machine to finish installing updates."""

    _attr_translation_key = "restart"
    _attr_device_class = ButtonDeviceClass.RESTART

    def __init__(self, coordinator: AzureUpdateCoordinator, slug: str) -> None:
        super().__init__(coordinator, slug, "restart")

    @property
    def available(self) -> bool:
        # Only while Azure reports that a restart is needed (and none is underway)
        return super().available and bool(self.view and self.view.restart_needed)

    async def async_press(self) -> None:
        who = await async_require_admin(
            self.hass, self.coordinator.config_entry, self._context, "Restart"
        )
        await self.coordinator.async_restart(self.slug, who)
