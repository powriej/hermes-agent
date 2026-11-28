"""What a client (chat/TUI/one-shot, a cron/kanban client, a headless ``cron tick``) may start (carry 19).

Upstream ``ensure_gateway_runtime`` starts whatever owns a profile when nothing answers for it: the
root multiplexer (which then connects EVERY served profile's messaging platforms and rewrites the root
config), an installed service (even a disabled one), or a per-profile daemon, and it stops an
older-Hermes owner to replace it. On a host where several profiles share one bot token that is a
second poller on the token, started by a one-shot client.

Default here (``gateway.client_may_start`` false or unset in the profile's and the root's config.yaml):

- an owner that is already ready is attached exactly as upstream does;
- an older-Hermes owner is never stopped by a client: ``incompatible`` / :data:`CLIENT_REPLACE_REFUSED`;
- an installed and enabled service that is stopped is never started by a client:
  ``inaccessible`` / :data:`CLIENT_START_REFUSED`;
- otherwise the client starts a client runtime for exactly its own home
  (``gateway run --idle-exit --client-runtime``, gateway/client_runtime.py): no platforms, no cron,
  no multiplexer, idle exit.

``gateway.client_may_start: true`` restores the upstream behaviour for that profile (or, in the root
config, for every profile).

``cron.headless_agent_jobs: true`` lets that profile's headless ``cron tick`` run its agent jobs
through such a client runtime instead of holding them while no gateway serves the home.
"""
from __future__ import annotations

from pathlib import Path

#: ``reason_code`` when a client would have had to start a service or multiplexer to serve the home.
CLIENT_START_REFUSED = "client_start_refused"
#: ``reason_code`` when a client would have had to stop an older Hermes's gateway to replace it.
CLIENT_REPLACE_REFUSED = "client_replace_refused"

CLIENT_START_REFUSED_DETAIL = (
    "this profile's gateway service is installed and enabled but not running, and a client does not "
    "start it (gateway.client_may_start is false). Start it with your service manager, or set "
    "gateway.client_may_start: true in this profile's config.yaml")
CLIENT_REPLACE_REFUSED_DETAIL = (
    "an older Hermes gateway owns this profile, and a client does not stop it "
    "(gateway.client_may_start is false). Restart it with your service manager, or set "
    "gateway.client_may_start: true in this profile's config.yaml")


def _flag(home: Path, section: str, key: str) -> bool:
    """``<section>.<key>`` from *home*'s own config.yaml, as written (the same raw per-home read
    ``hermes_cli.profiles.profile_is_standalone`` uses for ``gateway.standalone``). Unreadable,
    missing or not a true boolean token: False."""
    from gateway.config import _bool_token
    from hermes_cli.config import read_user_config_raw
    try:
        cfg = read_user_config_raw(Path(home) / "config.yaml") or {}
    except Exception:
        return False
    block = cfg.get(section) if isinstance(cfg, dict) else None
    if not isinstance(block, dict):
        return False
    value = block.get(key)
    return value is not None and _bool_token(value) is True


def client_may_start(home: str | Path) -> bool:
    """Whether a client may start/replace owners for *home* the upstream way."""
    home = Path(home)
    if _flag(home, "gateway", "client_may_start"):
        return True
    from hermes_cli.gateway_runtime_multiplex import multiplexer_root_for
    root = multiplexer_root_for(home)
    return root is not None and _flag(root, "gateway", "client_may_start")


def headless_agent_jobs(home: str | Path) -> bool:
    """Whether *home*'s headless ``cron tick`` runs agent jobs through a client runtime."""
    return _flag(Path(home), "cron", "headless_agent_jobs")


def enabled_service_refusal(home: Path, *, deadline: float) -> bool:
    """True when *home* has an installed, enabled and stopped service a client must not start."""
    from hermes_cli.gateway_runtime_service import discover_existing_gateway_service
    service = discover_existing_gateway_service(home, deadline=deadline)
    return service is not None and service.enabled and not service.running
