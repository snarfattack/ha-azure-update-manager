"""Turn Azure's assessment and run data into what Home Assistant shows.

Kept free of Home Assistant objects so it can be tested on its own.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from .const import LATEST_CURRENT, LATEST_REBOOT

FAILED_RUN_STATES = ("Failed", "Canceled", "Cancelled")


def slugify_machine(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def n_updates(n: int) -> str:
    return f"{n} update" + ("" if n == 1 else "s")


def reboot_needed(status: str | None) -> bool:
    return bool(status) and (status in ("Required", "NotStarted") or "Required" in status)


def is_failed_run(run: dict[str, Any]) -> bool:
    return bool(
        (run.get("failed") or 0)
        or (run.get("pending") or 0)
        or (run.get("runStatus") or "") in FAILED_RUN_STATES
    )


def run_is_finished(run: dict[str, Any] | None) -> bool:
    return bool(run) and (run.get("runStatus") or "") not in ("InProgress", "NotStarted", "")


def run_started_after(run: dict[str, Any] | None, requested_at: datetime | None) -> bool:
    """True if the run started at/after an install request (5 min clock slack)."""
    started = parse_time((run or {}).get("startedAt"))
    return (
        started is not None
        and requested_at is not None
        and started >= requested_at - timedelta(minutes=5)
    )


def assessment_is_newer(assessment: dict[str, Any] | None, run: dict[str, Any] | None) -> bool:
    assessed = parse_time((assessment or {}).get("assessedAt"))
    modified = parse_time((run or {}).get("modifiedAt"))
    return assessed is not None and modified is not None and assessed >= modified


def newest_per_machine(rows: list[dict[str, Any]], time_field: str) -> dict[str, dict[str, Any]]:
    """Azure can list one machine under differently-cased IDs; keep the newest row."""
    latest: dict[str, tuple[datetime | None, dict[str, Any]]] = {}
    for row in rows:
        mid = row.get("machineId") or ""
        if not mid:
            continue
        slug = slugify_machine(mid.split("/")[-1])
        t = parse_time(row.get(time_field))
        prev = latest.get(slug)
        if prev is None or (t and (prev[0] is None or t > prev[0])):
            latest[slug] = (t, row)
    return {slug: row for slug, (_t, row) in latest.items()}


MAX_LISTED_PATCHES = 100


def patches_per_machine(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Group patch rows by machine slug, dropping duplicates (differently-cased IDs)."""
    result: dict[str, list[dict[str, Any]]] = {}
    seen: set[tuple[str, str, str]] = set()
    for row in rows:
        mid = row.get("machineId") or ""
        name = row.get("patchName") or ""
        if not mid or not name:
            continue
        slug = slugify_machine(mid.split("/")[-1])
        key = (slug, name, row.get("version") or "")
        if key in seen:
            continue
        seen.add(key)
        classes = row.get("classifications") or []
        if isinstance(classes, str):
            classes = [classes]
        result.setdefault(slug, []).append({
            "name": name,
            "kb": row.get("kbId") or "",
            "version": row.get("version") or "",
            "classifications": [str(c) for c in classes],
        })
    return result


def patch_line(patch: dict[str, Any]) -> str:
    name = patch["name"]
    kb = patch.get("kb")
    if kb and kb not in name:
        name += f" (KB{kb})"
    version = patch.get("version")
    if version and version not in name:
        name += f" {version}"
    classes = ", ".join(patch.get("classifications") or [])
    return f"- {name}" + (f" · {classes}" if classes else "")


def release_notes(view: MachineView) -> str | None:
    """Status line plus the pending updates, for the update dialog.

    The dialog shows release notes instead of release_summary, so the summary leads here.
    """
    parts = [view.summary] if view.summary else []
    if view.patches:
        lines = [patch_line(p) for p in view.patches[:MAX_LISTED_PATCHES]]
        more = len(view.patches) - MAX_LISTED_PATCHES
        if more > 0:
            lines.append(f"- … and {more} more")
        parts.append("\n".join(lines))
    return "\n\n".join(parts) or None


@dataclass
class MachineView:
    """Everything the entities need for one machine."""

    slug: str
    machine_id: str
    name: str
    os_type: str
    latest_version: str = LATEST_CURRENT
    in_progress: bool = False
    percentage: int | None = None
    summary: str = ""
    last_result: str | None = None
    restart_needed: bool = False
    restarting: bool = False
    pending_counts: dict[str, int] = field(default_factory=dict)
    assessed_at: str | None = None
    last_run: dict[str, Any] | None = None
    # Pending patches from the assessment; empty while a finished run is newer (stale list).
    patches: list[dict[str, Any]] = field(default_factory=list)

    @property
    def is_arc(self) -> bool:
        return "/microsoft.hybridcompute/" in self.machine_id.lower()


def build_view(
    slug: str,
    machine_id: str,
    assessment: dict[str, Any] | None,
    run: dict[str, Any] | None,
    *,
    request: dict[str, Any] | None = None,
    restart: dict[str, Any] | None = None,
    ignore_classifications: list[str] | None = None,
    patches: list[dict[str, Any]] | None = None,
    now: datetime | None = None,
    may_restart: bool = True,
    to_local=lambda dt: dt,
) -> MachineView:
    """Work out the state of one machine.

    request = pending Install press: {"t": iso, "op": url}
    restart = restart requested from HA: {"t": iso, "assessed": bool}
    """

    def local(iso: str | None) -> str:
        t = parse_time(iso)
        return to_local(t).strftime("%m/%d %H:%M") if t else (iso or "unknown")

    name = machine_id.split("/")[-1]
    a = assessment or {}
    os_type = a.get("osType") or ""
    ignore = [c.lower() for c in (ignore_classifications or [])]
    counts = {
        k: v
        for k, v in (a.get("counts") or {}).items()
        if isinstance(v, int) and k.lower() not in ignore
    }
    total = sum(counts.values())
    detail = ", ".join(f"{k}: {v}" for k, v in counts.items() if v)
    reboot_pending = bool(a.get("rebootPending"))

    view = MachineView(
        slug=slug,
        machine_id=machine_id,
        name=name,
        os_type=os_type,
        pending_counts={k: v for k, v in counts.items() if v},
        assessed_at=a.get("assessedAt"),
        last_run=run,
    )

    def from_assessment() -> None:
        if total:
            view.latest_version = n_updates(total)
        elif reboot_pending:
            view.latest_version = LATEST_REBOOT
        else:
            view.latest_version = LATEST_CURRENT
        text = detail or "No pending updates"
        if reboot_pending:
            text += " · reboot pending"
        view.summary = f"{text} (assessed {local(a.get('assessedAt'))}, {a.get('runStatus') or ''})"
        view.restart_needed = reboot_pending
        # A patch counts unless all of its classifications are ignored (same as the counts).
        # Nothing pending per the counts: list nothing, even if old patch rows linger.
        view.patches = sorted(
            (
                p for p in (patches or [])
                if not p["classifications"]
                or any(c.lower() not in ignore for c in p["classifications"])
            ),
            key=lambda p: p["name"].lower(),
        ) if total else []

    # 0. Restart requested from HA: busy until a fresh assessment arrives
    if restart:
        from_assessment()
        if view.latest_version == LATEST_CURRENT:
            view.latest_version = LATEST_REBOOT
        view.in_progress = True
        view.restarting = True
        view.restart_needed = False
        view.summary = f"Restart requested {local(restart.get('t'))}" + (
            " – re-assessing" if restart.get("assessed") else " – waiting for the machine to come back"
        )
        view.last_result = view.summary
        return view

    # 1. Install pressed, Azure hasn't listed the run yet: "Preparing"
    if request and not run_started_after(run, parse_time(request.get("t"))):
        from_assessment()
        view.in_progress = True
        view.last_result = f"{local(request.get('t'))} Install requested, waiting for Azure to start it"
        return view

    if run is None:
        from_assessment()
        return view

    status = run.get("runStatus") or ""
    installed = run.get("installed") or 0
    failed = run.get("failed") or 0
    pending = run.get("pending") or 0
    run_total = installed + failed + pending
    who = run.get("startedBy") or ""
    by = f" ({who})" if who else ""

    # 2. Run going: "Installing NN %"
    if status in ("InProgress", "NotStarted"):
        from_assessment()
        done = installed + failed
        view.in_progress = True
        view.restart_needed = False
        if run_total:
            view.percentage = int(done * 100 / run_total)
            progress = f"{done} of {run_total} done" + (f", {failed} failed" if failed else "")
            view.summary = f"Installing: {progress}"
            view.last_result = f"{local(run.get('startedAt'))} Installing: {progress}{by}"
            return view
        # No counts yet. Linux runs report none until the run (and its reboot) is over.
        view.percentage = 0
        started = parse_time(run.get("startedAt"))
        running = ""
        if now and started:
            running = f", running {max(0, int((now - started).total_seconds() // 60))} min"
        what = f"Installing {n_updates(total)}" if total else "Installing"
        view.summary = (
            f"{what}{running}. Azure reports counts when the run finishes"
            + ("; the machine may restart." if may_restart else ".")
        )
        view.last_result = f"{local(run.get('startedAt'))} {what}{by}{running}"
        return view

    when = local(run.get("modifiedAt"))
    reboot = reboot_needed(run.get("reboot"))
    result = f"{when} {status}: {installed} of {run_total} installed"
    if failed:
        result += f", {failed} failed"
    if pending:
        result += f", {pending} not installed"
    if reboot:
        result += ", reboot required"
    view.last_result = result + by

    # 3. An assessment newer than the run has the real current numbers
    if assessment_is_newer(assessment, run):
        from_assessment()
        return view

    # 4. Finished run, newer than the assessment
    if is_failed_run(run):
        left = failed + pending
        if left:
            view.latest_version = n_updates(left)
        else:
            view.latest_version = n_updates(total) if total else "Failed"
        view.summary = (
            f"Last run {when}: {installed} installed, {failed} failed"
            + (f", {pending} not installed" if pending else "")
            + (" · reboot required" if reboot else "")
            + " – re-assessing for current numbers"
        )
        view.restart_needed = reboot
    elif reboot:
        view.latest_version = LATEST_REBOOT
        view.summary = (
            f"Last run {when}: {installed} of {run_total} installed. "
            "Press Install (or Restart) to restart the machine and finish."
        )
        view.restart_needed = True
    else:
        view.latest_version = LATEST_CURRENT
        view.summary = f"Last run {when}: {installed} of {run_total} installed"
    return view
