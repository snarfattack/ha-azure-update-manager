"""Base entity and the admin check shared by Install and Restart."""
from __future__ import annotations

from collections.abc import Callable

from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, OPT_ALLOW_AUTOMATIONS
from .coordinator import AzureUpdateConfigEntry, AzureUpdateCoordinator
from .logic import MachineView


class AzureMachineEntity(CoordinatorEntity[AzureUpdateCoordinator]):
    """An entity that belongs to one Azure machine."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: AzureUpdateCoordinator, slug: str, key: str) -> None:
        super().__init__(coordinator)
        self.slug = slug
        view = coordinator.data[slug]
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{slug}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{coordinator.config_entry.entry_id}_{slug}")},
            name=view.name,
            manufacturer="Microsoft",
            model="Azure Arc-enabled server" if view.is_arc else "Azure virtual machine",
            sw_version=view.os_type or None,
            configuration_url=f"https://portal.azure.com/#@/resource{view.machine_id}/overview",
        )

    @property
    def view(self) -> MachineView | None:
        return (self.coordinator.data or {}).get(self.slug)

    @property
    def available(self) -> bool:
        return super().available and self.view is not None


async def async_require_admin(
    hass: HomeAssistant, entry: AzureUpdateConfigEntry, context: Context | None, what: str
) -> str:
    """Allow only Home Assistant admins (or automations, if enabled). Returns who asked."""
    user_id = context.user_id if context else None
    if user_id is None:
        if entry.options.get(OPT_ALLOW_AUTOMATIONS, False):
            return "an automation"
        raise HomeAssistantError(
            f"{what} refused: automations and scripts aren't allowed "
            "(enable it in the integration's options)"
        )
    user = await hass.auth.async_get_user(user_id)
    if user is None or not user.is_active or not (user.is_owner or user.is_admin):
        name = user.name if user else user_id
        raise HomeAssistantError(f"{what} refused: {name} is not an administrator")
    return user.name or user_id


def add_machine_entities(
    coordinator: AzureUpdateCoordinator,
    async_add_entities: AddEntitiesCallback,
    factory: Callable[[AzureUpdateCoordinator, str], list[Entity]],
) -> Callable[[], None]:
    """Add entities for current machines, and for machines that show up later."""
    known: set[str] = set()

    @callback
    def _add_new() -> None:
        new = [s for s in (coordinator.data or {}) if s not in known]
        if not new:
            return
        entities: list[Entity] = []
        for slug in new:
            known.add(slug)
            entities.extend(factory(coordinator, slug))
        async_add_entities(entities)

    _add_new()
    return coordinator.async_add_listener(_add_new)
