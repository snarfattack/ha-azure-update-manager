"""Update entities: one per Azure machine."""
from __future__ import annotations

from typing import Any

from homeassistant.components.update import UpdateEntity, UpdateEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import LATEST_CURRENT
from .coordinator import AzureUpdateConfigEntry, AzureUpdateCoordinator
from .entity import AzureMachineEntity, add_machine_entities, async_require_admin
from .logic import release_notes

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: AzureUpdateConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    entry.async_on_unload(
        add_machine_entities(
            coordinator, async_add_entities, lambda c, s: [AzureMachineUpdate(c, s)]
        )
    )


class AzureMachineUpdate(AzureMachineEntity, UpdateEntity):
    """Pending updates of one machine, with Install (and restart when that's all that's left)."""

    _attr_name = None  # use the device (machine) name
    _attr_supported_features = (
        UpdateEntityFeature.INSTALL
        | UpdateEntityFeature.PROGRESS
        | UpdateEntityFeature.RELEASE_NOTES
    )

    def __init__(self, coordinator: AzureUpdateCoordinator, slug: str) -> None:
        super().__init__(coordinator, slug, "update")

    @property
    def installed_version(self) -> str | None:
        return LATEST_CURRENT

    @property
    def latest_version(self) -> str | None:
        return self.view.latest_version if self.view else None

    @property
    def in_progress(self) -> bool:
        return bool(self.view and self.view.in_progress)

    @property
    def update_percentage(self) -> int | None:
        return self.view.percentage if self.view else None

    @property
    def title(self) -> str | None:
        if not self.view:
            return None
        return f"{self.view.name} ({self.view.os_type})" if self.view.os_type else self.view.name

    @property
    def release_summary(self) -> str | None:
        return self.view.summary[:255] if self.view else None

    async def async_release_notes(self) -> str | None:
        """The pending updates, listed in the update dialog."""
        return release_notes(self.view) if self.view else None

    async def async_install(self, version: str | None, backup: bool, **kwargs: Any) -> None:
        who = await async_require_admin(
            self.hass, self.coordinator.config_entry, self._context, "Install"
        )
        await self.coordinator.async_install(self.slug, who)
