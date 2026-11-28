"""Client runtime: the only gateway a client or a headless ``cron tick`` starts by default (carry 19).

``gateway run --client-runtime`` (hidden; set only by ``hermes_cli.gateway_runtime_start``) boots a
gateway that serves exactly its launch home and nothing else a messaging gateway does:

- no messaging adapter is ever constructed (``GatewayRunner._instantiate_adapter`` refuses every
  platform but LOCAL, and the boot empties ``config.platforms``), so a profile ``.env`` that holds a
  bot token cannot start a second poller on it;
- no cron ticker, no housekeeping (its misfire sweep fires overdue jobs), no kanban dispatcher, no
  /loop, handoff or delegation auto-resume watcher: a job reaches it only as an explicit
  ``cron.submit`` from the tick that started it;
- never the multiplexer, never the host gateway (no host lock, no host record, no attach/rescan of
  the host), never ``--replace``, never a systemd unit refresh;
- always idle-exits after :data:`IDLE_EXIT_SECONDS` without clients or work.

The flag is process-wide: it is set once, from argv, before the gateway boots.
"""
from __future__ import annotations

from pathlib import Path

#: The hidden ``gateway run`` switch.
CLI_FLAG = "--client-runtime"
#: Idle window of a client runtime; ``gateway.unmanaged_idle_exit_seconds`` (and its 0 = never) does
#: not apply: a client runtime always ends.
IDLE_EXIT_SECONDS = 30.0
#: Multiplex verdict reason recorded for a client runtime.
MULTIPLEX_REASON = "client runtime (carry 19): serves only its launch profile, without messaging platforms or cron"
#: Watchers a client runtime never starts (they act on their own initiative, not for a client).
SKIPPED_WATCHERS = frozenset({
    "_kanban_notifier_watcher", "_kanban_dispatcher_watcher", "_loop_wakeup_watcher",
    "_handoff_watcher", "_delegation_auto_resume_watcher"})

_state = {"client_runtime": False, "client_started": False}


def activate() -> None:
    """Mark this process a client runtime (``gateway run --client-runtime``)."""
    _state["client_runtime"] = True
    _state["client_started"] = True


def mark_client_started() -> None:
    """Mark this process a client-started gateway (``gateway run --idle-exit``)."""
    _state["client_started"] = True


def active() -> bool:
    return _state["client_runtime"]


def client_started() -> bool:
    """A client (not an operator, a service or Desktop's ``gateway ensure``) started this gateway."""
    return _state["client_started"]


def _reset_for_tests() -> None:
    _state.update(client_runtime=False, client_started=False)


#: Inventory supervisor id / restart mechanism of a client runtime: stopped by an update, never relaunched.
SUPERVISOR = "client-runtime"


def _process_argv(pid: int) -> list:
    try:
        import psutil
        return list(psutil.Process(pid).cmdline())
    except Exception:
        pass
    try:
        raw = Path(f"/proc/{int(pid)}/cmdline").read_bytes()
    except (OSError, ValueError):
        return []
    return [part.decode("utf-8", "replace") for part in raw.split(b"\0") if part]


def pid_is_client_runtime(pid, home=None) -> bool:
    """Whether gateway *pid* is a client runtime: the home's PID record (``home`` given, else this
    process's) names ``--client-runtime`` for that PID, or the live process's own argv does."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        from gateway.status import _read_pid_record
        record = _read_pid_record(Path(home) / "gateway.pid" if home is not None else None) or {}
    except Exception:
        record = {}
    argv = record.get("argv")
    if record.get("pid") == pid and isinstance(argv, list) and CLI_FLAG in argv:
        return True
    return CLI_FLAG in _process_argv(pid)


def owner_is_client_runtime(pid: int) -> bool:
    """Whether the live gateway *pid* owning this home is a client runtime. A real gateway (service,
    operator, Desktop) starting for the same home replaces such an owner as if ``--replace`` were
    given, so a disposable client runtime never keeps a service gateway from starting."""
    return pid_is_client_runtime(pid)


def replaces_owner(pid: int, replace: bool) -> bool:
    """``--replace`` for this start: as given, or True when this real gateway meets a client runtime."""
    return replace or (not active() and owner_is_client_runtime(pid))


def platform_allowed(platform) -> bool:
    """Only the in-process LOCAL surface exists in a client runtime."""
    from gateway.config import Platform
    return not active() or platform == Platform.LOCAL


def strip_platforms(config) -> list:
    """Drop every non-LOCAL platform from *config* (in place); returns the dropped platform values."""
    platforms = getattr(config, "platforms", None)
    if not active() or not isinstance(platforms, dict):
        return []
    dropped = [p for p in platforms if not platform_allowed(p)]
    for platform in dropped:
        del platforms[platform]
    return [getattr(p, "value", str(p)) for p in dropped]
