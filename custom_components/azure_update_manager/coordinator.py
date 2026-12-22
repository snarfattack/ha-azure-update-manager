"""Coordinator: polls Azure, keeps install/restart requests, sends notifications."""
from __future__ import annotations

import logging
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import AzureAuthError, AzureClient, AzureError
from .const import (
    DOMAIN,
    LATEST_REBOOT,
    LINUX_INSTALL_CLASSIFICATIONS,
    MAX_INSTALL_DURATION,
    OPT_EXCLUDE,
    OPT_IGNORE_CLASSIFICATIONS,
    OPT_NEVER_REBOOT,
    OPT_NOTIFY_SERVICES,
    OPT_NOTIFY_SUCCESS,
    OPT_PERSISTENT_NOTIFICATIONS,
    REQUEST_TIMEOUT,
    RESTART_ASSESS_AFTER,
    RESTART_DELAY_SECONDS,
    RESTART_TIMEOUT,
    RUNNING_OPERATION_STATES,
    SCAN_INTERVAL,
    STORAGE_VERSION,
    WINDOWS_INSTALL_CLASSIFICATIONS,
)
from .logic import (
    MachineView,
    assessment_is_newer,
    build_view,
    is_failed_run,
    newest_per_machine,
    parse_time,
    patches_per_machine,
    reboot_needed,
    run_is_finished,
    run_started_after,
    slugify_machine,
)

_LOGGER = logging.getLogger(__name__)

type AzureUpdateConfigEntry = ConfigEntry["AzureUpdateCoordinator"]


def error_messages(err: Any) -> list[str]:
    """Collect 'message' fields from Azure's nested error object, de-duplicated."""
    msgs: list[str] = []
    stack = [err]
    while stack:
        e = stack.pop(0)
        if isinstance(e, list):
            stack.extend(e)
        elif isinstance(e, dict):
            m = e.get("message")
            if m and m not in msgs:
                msgs.append(m)
            stack.extend(e.get("details") or [])
    return msgs


class AzureUpdateCoordinator(DataUpdateCoordinator[dict[str, MachineView]]):
    """Polls Azure Resource Graph every 2 minutes."""

    config_entry: AzureUpdateConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: AzureUpdateConfigEntry, client: AzureClient
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=SCAN_INTERVAL,
        )
        self.client = client
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}"
        )
        # pending: slug -> {"t", "op"}; restarts: slug -> {"t", "cmd", "assessed"}
        # seen: slug -> run id notified; reassessed: slug -> run id re-assessed
        self.stored: dict[str, Any] = {
            "pending": {}, "restarts": {}, "seen": {}, "reassessed": {}, "initialized": False,
        }

    # ---------- options ----------

    def _opt(self, key: str, default: Any) -> Any:
        return self.config_entry.options.get(key, default)

    @property
    def excluded(self) -> list[str]:
        return [slugify_machine(n) for n in self._opt(OPT_EXCLUDE, [])]

    @property
    def never_reboot(self) -> list[str]:
        return [slugify_machine(n) for n in self._opt(OPT_NEVER_REBOOT, [])]

    # ---------- storage ----------

    async def async_load(self) -> None:
        data = await self._store.async_load()
        if data:
            self.stored.update(data)

    def _save(self) -> None:
        self._store.async_delay_save(lambda: self.stored, 1)

    # ---------- polling ----------

    async def _async_update_data(self) -> dict[str, MachineView]:
        try:
            existing = {
                slugify_machine(m["machineId"].split("/")[-1])
                for m in await self.client.machines()
                if m.get("machineId")
            }
            assessments = newest_per_machine(await self.client.assessments(), "assessedAt")
            runs = newest_per_machine(await self.client.runs(), "modifiedAt")
        except AzureAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except AzureError as err:
            raise UpdateFailed(f"Azure query failed: {err}") from err
        try:  # only for the list in the update dialog: never fail the poll over it
            patches = patches_per_machine(await self.client.patches())
        except AzureError as err:
            _LOGGER.debug("Could not read the pending patch list: %s", err)
            patches = {}

        result: dict[str, MachineView] = {}
        excluded = self.excluded
        first_run = not self.stored.get("initialized")

        for slug in sorted(set(assessments) | set(runs)):
            if slug in excluded or slug not in existing:
                continue
            a = assessments.get(slug)
            r = runs.get(slug)
            machine_id = (a or r or {}).get("machineId") or ""
            note = None

            request = self.stored["pending"].get(slug)
            if request:
                request, note = await self._check_request(slug, request, r)

            restart = self.stored["restarts"].get(slug)
            if restart:
                restart = await self._restart_followup(slug, machine_id, restart, a)

            view = build_view(
                slug,
                machine_id,
                a,
                r,
                request=request,
                restart=restart,
                ignore_classifications=self._opt(OPT_IGNORE_CLASSIFICATIONS, []),
                patches=patches.get(slug),
                now=dt_util.utcnow(),
                may_restart=slug not in self.never_reboot,
                to_local=dt_util.as_local,
            )
            if note:
                view.last_result = note
            result[slug] = view

            if run_is_finished(r) and r.get("runId"):
                if is_failed_run(r) and not assessment_is_newer(a, r):
                    await self._reassess_once(slug, machine_id, r["runId"])
                if self.stored["seen"].get(slug) != r["runId"]:
                    self.stored["seen"][slug] = r["runId"]
                    self._save()
                    if not first_run:
                        self._notify_run(view, r)

        if first_run:
            self.stored["initialized"] = True
            self._save()
        return result

    async def _check_request(
        self, slug: str, request: dict[str, Any], run: dict[str, Any] | None
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Has Azure started the run for an Install press? Returns (request or None, note)."""
        requested = parse_time(request.get("t"))
        if run_started_after(run, requested):
            self.stored["pending"].pop(slug, None)
            self._save()
            return None, None
        failure = None
        if requested and dt_util.utcnow() - requested > REQUEST_TIMEOUT:
            failure = "Install request timed out: Azure never started the run"
        elif request.get("op"):
            try:
                status = await self.client.operation_status(request["op"])
                state = status.get("status", "")
                if state not in RUNNING_OPERATION_STATES and state != "Succeeded":
                    msgs = error_messages(
                        status.get("error") or (status.get("properties") or {}).get("error")
                    )
                    failure = f"Install {state}" + (": " + "; ".join(msgs) if msgs else "")
            except AzureError as err:
                _LOGGER.debug("Could not read install operation for %s: %s", slug, err)
        if failure:
            self.stored["pending"].pop(slug, None)
            self._save()
            name = (run or {}).get("machineId", slug).split("/")[-1]
            self._notify(f"❌ Azure updates: {name}", f"**{name}**: {failure}", slug)
            return None, f"{self._now_local()} {failure}"
        return request, None

    async def _reassess_once(self, slug: str, machine_id: str, run_id: str) -> None:
        if self.stored["reassessed"].get(slug) == run_id:
            return
        self.stored["reassessed"][slug] = run_id
        self._save()
        try:
            await self.client.assess_patches(machine_id)
            _LOGGER.info("Re-assessing %s after run %s", slug, run_id)
        except AzureError as err:
            _LOGGER.warning("Re-assessment of %s not started: %s", slug, err)

    async def _restart_followup(
        self, slug: str, machine_id: str, restart: dict[str, Any], assessment: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        requested = parse_time(restart.get("t"))
        assessed = parse_time((assessment or {}).get("assessedAt"))
        now = dt_util.utcnow()
        finished = assessed is not None and requested is not None and assessed > requested
        timed_out = requested is not None and now - requested > RESTART_TIMEOUT
        if finished or timed_out:
            self.stored["restarts"].pop(slug, None)
            self._save()
            if restart.get("cmd"):
                try:
                    await self.client.arc_delete_run_command(machine_id, restart["cmd"])
                except AzureError as err:
                    _LOGGER.debug("Could not delete run command on %s: %s", slug, err)
            if timed_out and not finished:
                name = machine_id.split("/")[-1]
                self._notify(
                    f"⚠️ Azure updates: {name}",
                    f"**{name}**: restart was sent, but no fresh assessment arrived within an hour.",
                    slug,
                )
            return None
        if not restart.get("assessed") and requested and now - requested > RESTART_ASSESS_AFTER:
            try:
                await self.client.assess_patches(machine_id)
                restart["assessed"] = True
                self._save()
            except AzureError as err:  # not back yet, or busy: next round
                _LOGGER.debug("Re-assessment after restart of %s not started yet: %s", slug, err)
        return restart

    # ---------- actions ----------

    async def async_install(self, slug: str, who: str) -> None:
        view = self.data.get(slug) if self.data else None
        if view is None:
            raise HomeAssistantError(f"Unknown machine {slug}")
        if view.latest_version == LATEST_REBOOT:   # nothing left to install, only a restart
            await self.async_restart(slug, who)
            return

        reboot = "Never" if slug in self.never_reboot else "IfRequired"
        body: dict[str, Any] = {"maximumDuration": MAX_INSTALL_DURATION, "rebootSetting": reboot}
        if view.os_type.lower() == "linux":
            body["linuxParameters"] = {"classificationsToInclude": LINUX_INSTALL_CLASSIFICATIONS}
        else:
            body["windowsParameters"] = {"classificationsToInclude": WINDOWS_INSTALL_CLASSIFICATIONS}

        try:
            op = await self.client.install_patches(view.machine_id, body)
        except AzureError as err:
            if err.is_conflict:
                raise HomeAssistantError(
                    f"{view.name} is busy: another Azure update or assessment is running"
                ) from err
            raise HomeAssistantError(f"Install on {view.name} failed to start: {err}") from err

        _LOGGER.info("Install on %s requested by %s", slug, who)
        self.stored["pending"][slug] = {"t": dt_util.utcnow().isoformat(), "op": op or ""}
        self._save()
        await self.async_request_refresh()

    async def async_restart(self, slug: str, who: str) -> None:
        view = self.data.get(slug) if self.data else None
        if view is None:
            raise HomeAssistantError(f"Unknown machine {slug}")
        if slug in self.stored["restarts"]:
            raise HomeAssistantError(f"{view.name} is already restarting")

        now = dt_util.utcnow()
        info: dict[str, Any] = {"t": now.isoformat()}
        try:
            if view.is_arc:
                location = await self.client.arc_location(view.machine_id)
                name = "ha-restart-" + now.strftime("%Y%m%d%H%M%S")
                if view.os_type.lower() == "linux":
                    script = (f"shutdown -r +{max(1, RESTART_DELAY_SECONDS // 60)} "
                              '"Restart requested from Home Assistant"')
                else:
                    script = (f"shutdown.exe /r /t {RESTART_DELAY_SECONDS} "
                              '/c "Restart requested from Home Assistant"')
                await self.client.arc_run_command(view.machine_id, name, location, script)
                info["cmd"] = name
            else:
                await self.client.restart_vm(view.machine_id)
        except AzureError as err:
            raise HomeAssistantError(f"Restart of {view.name} failed: {err}") from err

        _LOGGER.info("Restart of %s requested by %s", slug, who)
        self.stored["restarts"][slug] = info
        self._save()
        self._notify(
            f"🔄 Azure updates: restarting {view.name}",
            f"**{view.name}**: restart requested by {who} (in about {RESTART_DELAY_SECONDS} seconds).",
            slug,
        )
        await self.async_request_refresh()

    # ---------- notifications ----------

    @staticmethod
    def _now_local() -> str:
        return dt_util.now().strftime("%m/%d %H:%M")

    def _notify(self, title: str, message: str, tag: str) -> None:
        if self._opt(OPT_PERSISTENT_NOTIFICATIONS, True):
            persistent_notification.async_create(
                self.hass, message[:2000], title, f"{DOMAIN}_{tag}"
            )
        for target in self._opt(OPT_NOTIFY_SERVICES, []):
            domain, _, service = target.partition(".")
            if not service or not self.hass.services.has_service(domain, service):
                _LOGGER.warning("Notify action %s not found", target)
                continue
            self.hass.async_create_task(
                self.hass.services.async_call(
                    domain, service, {"title": title, "message": message[:2000]}
                ),
                f"{DOMAIN} notify",
            )

    def _notify_run(self, view: MachineView, run: dict[str, Any]) -> None:
        status = run.get("runStatus") or "Unknown"
        installed = run.get("installed") or 0
        failed = run.get("failed") or 0
        pending = run.get("pending") or 0
        total = installed + failed + pending
        rb = run.get("reboot") or ""
        reboot = reboot_needed(rb)
        failed_run = is_failed_run(run)
        if not failed_run and not reboot and not self._opt(OPT_NOTIFY_SUCCESS, True):
            return

        def local(iso: str | None) -> str:
            t = parse_time(iso)
            return dt_util.as_local(t).strftime("%m/%d %H:%M") if t else "unknown"

        who = run.get("startedBy") or ""
        msg = (
            f"**{view.name}**: {status}\n\n"
            f"Installed {installed} of {total}"
            + (f", {failed} failed" if failed else "")
            + (f", {pending} not installed" if pending else "")
            + f"\n\nStarted {local(run.get('startedAt'))}, finished {local(run.get('modifiedAt'))}"
            + (f" ({who})" if who else "")
        )
        if reboot:
            msg += "\n\n🔄 **Reboot required** to finish installing."
        elif rb and rb not in ("NotNeeded", "Completed"):
            msg += f"\n\nReboot status: {rb}"
        if failed_run:
            msg += "\n\nRe-assessing to get the current list of updates."
        errors = error_messages(run.get("errors"))
        if errors:
            msg += "\n\n" + "\n".join(f"- {e}" for e in errors[:5])
        if failed_run:
            icon = "⚠️" if installed else "❌"
        else:
            icon = "🔄" if reboot else "✅"
        self._notify(f"{icon} Azure updates: {view.name} {status}", msg, view.slug)
