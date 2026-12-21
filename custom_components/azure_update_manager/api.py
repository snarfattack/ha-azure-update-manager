"""Minimal async client for the Azure APIs used by Azure Update Manager."""
from __future__ import annotations

import time
from typing import Any

import aiohttp

from .const import (
    API_ARM,
    API_LOGIN,
    API_VERSION_ARC,
    API_VERSION_ARC_RUN,
    API_VERSION_ARG,
    API_VERSION_VM,
)

# Patch results stay in Resource Graph for a while after a machine is deleted, so only
# machines that still exist are shown.
MACHINES_QUERY = """
resources
| where type in~ ('microsoft.compute/virtualmachines', 'microsoft.hybridcompute/machines')
| project machineId = id
"""

ASSESS_QUERY = """
patchassessmentresources
| where type in~ ('microsoft.compute/virtualmachines/patchassessmentresults',
                  'microsoft.hybridcompute/machines/patchassessmentresults')
| extend machineId = substring(id, 0, indexof(tolower(id), '/patchassessmentresults'))
| project machineId,
          osType        = tostring(properties.osType),
          runStatus     = tostring(properties.status),
          assessedAt    = tostring(properties.lastModifiedDateTime),
          rebootPending = tobool(properties.rebootPending),
          counts        = properties.availablePatchCountByClassification
"""

PATCHES_QUERY = """
patchassessmentresources
| where type in~ ('microsoft.compute/virtualmachines/patchassessmentresults/softwarepatches',
                  'microsoft.hybridcompute/machines/patchassessmentresults/softwarepatches')
| extend machineId = substring(id, 0, indexof(tolower(id), '/patchassessmentresults'))
| project machineId,
          patchName       = tostring(properties.patchName),
          kbId            = tostring(properties.kbId),
          version         = tostring(properties.version),
          classifications = properties.classifications
"""

RUNS_QUERY = """
patchinstallationresources
| where type in~ ('microsoft.compute/virtualmachines/patchinstallationresults',
                  'microsoft.hybridcompute/machines/patchinstallationresults')
| extend machineId = substring(id, 0, indexof(tolower(id), '/patchinstallationresults'))
| extend modified = todatetime(properties.lastModifiedDateTime)
| extend machineKey = tolower(machineId)
| summarize arg_max(modified, *) by machineKey
| project machineId,
          runId      = name,
          runStatus  = tostring(properties.status),
          startedAt  = tostring(properties.startDateTime),
          modifiedAt = tostring(properties.lastModifiedDateTime),
          installed  = toint(properties.installedPatchCount),
          failed     = toint(properties.failedPatchCount),
          pending    = toint(properties.pendingPatchCount),
          startedBy  = tostring(properties.startedBy),
          reboot     = tostring(properties.rebootStatus),
          errors     = properties.errorDetails
"""


class AzureError(Exception):
    """An Azure API call failed."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"{status}: {message}")
        self.status = status

    @property
    def is_conflict(self) -> bool:
        return self.status == 409 or "OperationConflict" in str(self)


class AzureAuthError(AzureError):
    """The service principal could not sign in."""


def is_arc(machine_id: str) -> bool:
    return "/microsoft.hybridcompute/" in machine_id.lower()


def api_version_for(machine_id: str) -> str:
    return API_VERSION_ARC if is_arc(machine_id) else API_VERSION_VM


class AzureClient:
    """Talks to Entra ID (token), Resource Graph and Azure Resource Manager."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        tenant_id: str,
        client_id: str,
        client_secret: str,
        subscriptions: list[str],
    ) -> None:
        self._session = session
        self._tenant_id = tenant_id
        self._client_id = client_id
        self._client_secret = client_secret
        self.subscriptions = subscriptions
        self._token: str | None = None
        self._token_expires = 0.0

    async def _get_token(self) -> str:
        if self._token and time.monotonic() < self._token_expires - 120:
            return self._token
        async with self._session.post(
            f"{API_LOGIN}/{self._tenant_id}/oauth2/v2.0/token",
            data={
                "grant_type": "client_credentials",
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "scope": f"{API_ARM}/.default",
            },
            timeout=aiohttp.ClientTimeout(total=30),
        ) as resp:
            body = await resp.json(content_type=None)
            if resp.status >= 400:
                raise AzureAuthError(
                    resp.status, str(body.get("error_description") or body)[:300]
                )
        self._token = body["access_token"]
        self._token_expires = time.monotonic() + int(body.get("expires_in", 3600))
        return self._token

    async def request(
        self, method: str, url: str, body: dict[str, Any] | None = None
    ) -> tuple[str | None, dict[str, Any]]:
        """Call ARM. Returns (async operation URL or None, JSON body)."""
        if url.startswith("/"):
            url = f"{API_ARM}{url}"
        token = await self._get_token()
        async with self._session.request(
            method,
            url,
            json=body,
            headers={"Authorization": f"Bearer {token}"},
            timeout=aiohttp.ClientTimeout(total=60),
        ) as resp:
            text = await resp.text()
            if resp.status >= 400:
                raise AzureError(resp.status, text[:500])
            op = resp.headers.get("Azure-AsyncOperation") or resp.headers.get("Location")
            data: dict[str, Any] = {}
            if text:
                try:
                    data = await resp.json(content_type=None)
                except (ValueError, aiohttp.ContentTypeError):
                    data = {}
            return op, data

    async def query(self, kql: str) -> list[dict[str, Any]]:
        """Run a Resource Graph query across the configured subscriptions, all pages."""
        result: list[dict[str, Any]] = []
        options: dict[str, Any] = {"$top": 1000}
        for _page in range(20):
            _, res = await self.request(
                "POST",
                f"/providers/Microsoft.ResourceGraph/resources?api-version={API_VERSION_ARG}",
                {"subscriptions": self.subscriptions, "query": kql, "options": options},
            )
            rows = res.get("data", [])
            if isinstance(rows, dict):  # older response shape
                cols = [c["name"] for c in rows.get("columns", [])]
                rows = [dict(zip(cols, r, strict=False)) for r in rows.get("rows", [])]
            result.extend(rows)
            skip = res.get("$skipToken")
            if not skip:
                break
            options = {"$top": 1000, "$skipToken": skip}
        return result

    async def machines(self) -> list[dict[str, Any]]:
        return await self.query(MACHINES_QUERY)

    async def patches(self) -> list[dict[str, Any]]:
        """Pending patches of the latest assessment, one row per patch."""
        return await self.query(PATCHES_QUERY)

    async def assessments(self) -> list[dict[str, Any]]:
        return await self.query(ASSESS_QUERY)

    async def runs(self) -> list[dict[str, Any]]:
        return await self.query(RUNS_QUERY)

    async def install_patches(self, machine_id: str, body: dict[str, Any]) -> str | None:
        op, _ = await self.request(
            "POST", f"{machine_id}/installPatches?api-version={api_version_for(machine_id)}", body
        )
        return op

    async def assess_patches(self, machine_id: str) -> None:
        await self.request(
            "POST", f"{machine_id}/assessPatches?api-version={api_version_for(machine_id)}"
        )

    async def operation_status(self, op_url: str) -> dict[str, Any]:
        _, data = await self.request("GET", op_url)
        return data

    async def restart_vm(self, machine_id: str) -> None:
        await self.request("POST", f"{machine_id}/restart?api-version={API_VERSION_VM}")

    async def arc_location(self, machine_id: str) -> str | None:
        _, data = await self.request("GET", f"{machine_id}?api-version={API_VERSION_ARC}")
        return data.get("location")

    async def arc_run_command(
        self, machine_id: str, name: str, location: str | None, script: str
    ) -> None:
        await self.request(
            "PUT",
            f"{machine_id}/runCommands/{name}?api-version={API_VERSION_ARC_RUN}",
            {
                "location": location,
                "properties": {
                    "source": {"script": script},
                    "asyncExecution": True,
                    "timeoutInSeconds": 300,
                },
            },
        )

    async def arc_delete_run_command(self, machine_id: str, name: str) -> None:
        await self.request(
            "DELETE", f"{machine_id}/runCommands/{name}?api-version={API_VERSION_ARC_RUN}"
        )
