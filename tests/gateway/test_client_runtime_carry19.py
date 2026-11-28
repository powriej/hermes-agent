"""Carry 19: the client runtime (``gateway run --client-runtime``, gateway/client_runtime.py).

(i) no messaging adapter can be constructed (code, not config); (ii) no cron ticker/housekeeping and no
own-initiative watchers; (iii) single profile, no root-config write (O4); (iv) fixed idle exit that
scheduled store work cannot hold, and the shared-temp control dir is removed; (v) never the host owner.
"""
from pathlib import Path
from types import SimpleNamespace

import pytest

from gateway import client_runtime

CARRY19_GUARDED = True


@pytest.fixture
def active():
    client_runtime.activate()
    yield
    client_runtime._reset_for_tests()


def _telegram_config():
    from gateway.config import PlatformConfig
    return PlatformConfig(enabled=True, token="123456789:AAdummy")


def _adapter_host():
    from gateway.run_adapters import GatewayAdapterLifecycleMixin
    host = object.__new__(GatewayAdapterLifecycleMixin)
    host.config = SimpleNamespace(group_sessions_per_user=True, thread_sessions_per_user=False)
    return host, GatewayAdapterLifecycleMixin


@pytest.mark.parametrize("on", [True, False])
def test_no_platform_adapter_is_constructed_in_a_client_runtime(monkeypatch, on):
    """(i) both ways: the same call constructs the Telegram adapter only outside a client runtime."""
    import gateway.run as run
    from gateway.config import Platform
    from gateway.platform_registry import platform_registry
    built = []
    monkeypatch.setattr(run, "_instantiate_builtin_adapter", lambda p, c: built.append(p) or object())
    monkeypatch.setattr(platform_registry, "is_registered", lambda name: False)
    if on:
        client_runtime.activate()
    host, cls = _adapter_host()
    for platform in (Platform.TELEGRAM, Platform.API_SERVER):
        adapter = cls._instantiate_adapter(host, platform, _telegram_config())
        assert (adapter is None) is on
    assert built == ([] if on else [Platform.TELEGRAM, Platform.API_SERVER])


def test_plugin_platforms_are_refused_too(monkeypatch, active):
    from gateway.config import Platform
    from gateway.platform_registry import platform_registry
    monkeypatch.setattr(platform_registry, "is_registered", lambda name: pytest.fail("never consulted"))
    host, cls = _adapter_host()
    assert cls._instantiate_adapter(host, Platform.TELEGRAM, _telegram_config()) is None


def test_strip_platforms_keeps_only_local(active):
    from gateway.config import GatewayConfig, Platform, PlatformConfig
    config = GatewayConfig(platforms={Platform.TELEGRAM: _telegram_config(), Platform.LOCAL: PlatformConfig(enabled=True)})
    assert client_runtime.strip_platforms(config) == ["telegram"]
    assert list(config.platforms) == [Platform.LOCAL]
    client_runtime._reset_for_tests()
    config.platforms[Platform.TELEGRAM] = _telegram_config()
    assert client_runtime.strip_platforms(config) == [] and Platform.TELEGRAM in config.platforms


def test_no_cron_ticker_and_no_housekeeping(monkeypatch, active):
    """(ii) nothing that could fire a job is started: no provider resolution, no ticker, no misfire sweep."""
    import cron.scheduler_provider as provider
    from gateway import run_bootstrap
    monkeypatch.setattr(provider, "resolve_cron_scheduler", lambda: pytest.fail("no cron provider in a client runtime"))
    import threading
    started = []
    monkeypatch.setattr(threading.Thread, "start", lambda self: started.append(self.name))
    cron_stop, cron_provider, cron_thread, housekeeping = run_bootstrap._start_gateway_start_cron_and_housekeeping(
        SimpleNamespace(config=None, adapters={}))
    assert cron_thread is None and housekeeping is None and started == []
    assert cron_provider.name == "client-runtime-none" and cron_provider.stop() is None
    assert not cron_stop.is_set()


@pytest.mark.parametrize("on", [True, False])
def test_own_initiative_watchers_are_not_started(on):
    from gateway.run_startup import GatewayStartupMixin
    spawned = []

    class Host(GatewayStartupMixin):
        _failed_platforms = {}

        def __getattr__(self, name):
            return lambda *a, **k: False

        def _spawn_supervised(self, factory, name, **kwargs):
            spawned.append(name)
    if on:
        client_runtime.activate()
    GatewayStartupMixin._start_spawn_background_watchers(Host())
    skipped = {name[1:] for name in client_runtime.SKIPPED_WATCHERS}
    assert ("kanban_dispatcher_watcher" in spawned) is (not on)
    assert (skipped & set(spawned)) == (set() if on else skipped)
    assert "session_housekeeping_watcher" in spawned and "drain_control_watcher" in spawned


def test_client_runtime_is_single_profile_even_on_the_root_home(tmp_path, monkeypatch, active):
    """(iii) the multiplex verdict for any launch home, the default root included."""
    from hermes_cli import gateway_multiplex_mode as mode
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    config = SimpleNamespace(multiplex_profiles=True)
    decision = mode.resolve_multiplex_mode(config)
    assert decision.enabled is False and decision.source == "guard"
    assert decision.reason == client_runtime.MULTIPLEX_REASON and config.multiplex_profiles is False


@pytest.mark.parametrize("started_by", ["client-runtime", "idle-exit", "operator"])
def test_root_config_multiplex_write_never_happens_from_a_client_started_gateway(tmp_path, monkeypatch, started_by):
    """O4: ``persist_resolved_default`` writes only for a gateway no client started."""
    from hermes_cli import gateway_migrate, gateway_multiplex_mode as mode
    writes = []
    monkeypatch.setattr(gateway_migrate, "_write_multiplex_flag", lambda home, value: writes.append((home, value)))
    if started_by == "client-runtime":
        client_runtime.activate()
    elif started_by == "idle-exit":
        client_runtime.mark_client_started()
    wrote = mode.persist_resolved_default(mode.MultiplexDecision(True, "default"), default_home=tmp_path)
    assert wrote is (started_by == "operator")
    assert writes == ([(tmp_path, True)] if started_by == "operator" else [])


def test_cmd_run_sets_the_flags_from_argv(monkeypatch):
    from hermes_cli import gateway as gw
    seen = {}
    monkeypatch.setattr(gw, "_maybe_redirect_run_to_s6_supervision", lambda args: False)
    monkeypatch.setattr(gw, "run_gateway", lambda *a, **k: seen.update(k, active=client_runtime.active(),
                                                                       started=client_runtime.client_started()))
    gw._cmd_run(SimpleNamespace(client_runtime=True, idle_exit=True))
    assert seen["active"] and seen["started"] and seen["idle_exit"] is True
    client_runtime._reset_for_tests()
    gw._cmd_run(SimpleNamespace(idle_exit=True))
    assert not seen["active"] and seen["started"]
    client_runtime._reset_for_tests()
    gw._cmd_run(SimpleNamespace())
    assert not seen["active"] and not seen["started"]


def test_hidden_flag_parses():
    import argparse
    from hermes_cli.subcommands import gateway as sub
    src = Path(sub.__file__).read_text(encoding="utf-8")
    assert '"--client-runtime", help=argparse.SUPPRESS' in src


def test_idle_window_is_fixed_and_cannot_be_disabled(monkeypatch, active):
    """(iv) ``unmanaged_idle_exit_seconds: 0`` (never exit) does not apply to a client runtime."""
    import gateway.run as run
    from gateway import run_idle_exit
    monkeypatch.setattr(run, "_load_gateway_config", lambda: {"gateway": {"unmanaged_idle_exit_seconds": 0}})
    assert run_idle_exit.idle_exit_seconds(None) == client_runtime.IDLE_EXIT_SECONDS == 30.0
    client_runtime._reset_for_tests()
    assert run_idle_exit.idle_exit_seconds(None) == 0.0


@pytest.mark.parametrize("on", [True, False])
def test_scheduled_store_work_does_not_hold_a_client_runtime(tmp_path, monkeypatch, on):
    """(iv)/(ii): a runnable recurring job, kanban work or an active loop keeps an ordinary idle-exit
    gateway up (it would act on them); a client runtime never acts on them, so they do not hold it."""
    from gateway import run_idle_exit as idle
    import cron.scheduler as S
    monkeypatch.setattr(idle, "_client_busy", lambda runner, window: None)
    monkeypatch.setattr(idle, "_messaging_busy", lambda runner: None)
    monkeypatch.setattr(idle, "_ledger_busy", lambda runner: None)
    monkeypatch.setattr(idle, "_profile_start_busy", lambda runner: None)
    monkeypatch.setattr(idle, "_served_homes", lambda runner: [tmp_path])
    monkeypatch.setattr(idle, "_cron_busy", lambda homes: f"cron jobs scheduled in {tmp_path}" if homes else None)
    monkeypatch.setattr(idle, "_kanban_busy", lambda: "kanban work on board default")
    monkeypatch.setattr(idle, "_store_gates_busy", lambda homes: "active loop")
    runner = SimpleNamespace(_draining=False, _running=True, _active_work_count=lambda: 0,
                             _scale_to_zero_has_live_background_work=lambda: False)
    if on:
        client_runtime.activate()
    reason = idle.busy_reason(runner, window=30.0)
    assert (reason is None) is on
    S._running_job_ids.add("j1")
    try:
        monkeypatch.setattr(idle, "_cron_busy", lambda homes: "cron job running" if S.get_running_job_ids() else None)
        assert idle.busy_reason(runner, window=30.0) == "cron job running"  # a submitted run still holds it
    finally:
        S._running_job_ids.discard("j1")


def test_cleanup_removes_the_shared_temp_dir_it_created(tmp_path):
    """(iv) the ``hermes-gw-<hash>/`` directory behind the ~1050 leftovers goes with its socket."""
    from gateway.control_socket import GatewayControlServer
    server = object.__new__(GatewayControlServer)
    created = tmp_path / "hermes-gw-0123456789abcdef"
    created.mkdir(mode=0o700)
    server._bind_path = server._pointer_file = None
    server._file_identities = {}
    server._fallback_root = None
    server._created_fallback_dir = created
    server._home = tmp_path
    server.cleanup_files()
    assert not created.exists() and server._created_fallback_dir is None
    busy = tmp_path / "hermes-gw-fedcba9876543210"
    busy.mkdir()
    (busy / "other").write_text("x")
    server._created_fallback_dir = busy
    server.cleanup_files()
    assert busy.exists()  # never removes a directory that is not empty


@pytest.mark.parametrize("on", [True, False])
def test_client_runtime_never_claims_the_host_gateway_role(monkeypatch, on):
    """(v) the host lock/record is how a real service gateway decides attach-vs-start; a client runtime
    never takes it, so it can never make a service gateway attach to it or refuse to start."""
    import atexit
    import gateway.run as run
    import gateway.status as status
    from gateway import run_bootstrap
    claimed = []
    monkeypatch.setattr(status, "get_running_pid", lambda: None)
    monkeypatch.setattr(status, "acquire_gateway_runtime_lock", lambda: True)
    monkeypatch.setattr(status, "write_pid_file", lambda: None)
    monkeypatch.setattr(atexit, "register", lambda fn: fn)
    monkeypatch.setattr(run, "_claim_host_gateway_role", lambda force=False: claimed.append(force))
    if on:
        client_runtime.activate()
    assert run_bootstrap._start_gateway_claim_pid_file() is True
    assert claimed == ([] if on else [False])


@pytest.mark.parametrize("on", [True, False])
def test_run_gateway_skips_the_host_attach_guard(monkeypatch, on):
    """(v) ``gateway run`` of a client runtime never asks, attaches to or rescans the host gateway."""
    from hermes_cli import gateway as gw
    asked = []

    class Stop(Exception):
        pass
    monkeypatch.setattr(gw, "_guard_official_docker_root_gateway", lambda: None)
    monkeypatch.setattr(gw, "_attach_to_host_gateway_or_guard", lambda **k: asked.append(k))

    def supervised(force=False):
        raise Stop
    monkeypatch.setattr(gw, "_guard_supervised_gateway_conflict", supervised)
    if on:
        client_runtime.activate()
    with pytest.raises(Stop):
        gw.run_gateway(quiet=True, idle_exit=True)
    assert (asked == []) is on


@pytest.mark.parametrize("argv, this_is_client_runtime, expected", [
    (["main.py", "gateway", "run", "--quiet", "--idle-exit", "--client-runtime"], False, True),
    (["main.py", "gateway", "run", "--quiet", "--idle-exit"], False, False),
    (["main.py", "gateway", "run"], False, False),
    (["main.py", "gateway", "run", "--quiet", "--idle-exit", "--client-runtime"], True, False),
])
def test_a_real_gateway_replaces_a_client_runtime_owner(monkeypatch, argv, this_is_client_runtime, expected):
    """(v) a service/operator gateway starting for a home a client runtime holds replaces it (as with
    --replace) instead of refusing; a client runtime never replaces anything, and a real owner stays."""
    import gateway.status as status
    monkeypatch.setattr(status, "_read_pid_record", lambda pid_path=None: {"pid": 77, "argv": argv})
    if this_is_client_runtime:
        client_runtime.activate()
    assert client_runtime.replaces_owner(77, False) is expected
    assert client_runtime.replaces_owner(78, False) is False  # the record must name the live pid
    assert client_runtime.replaces_owner(77, True) is True


@pytest.mark.parametrize("owner_is_client_runtime", [True, False])
def test_cli_preflight_lets_a_service_start_over_a_client_runtime(monkeypatch, owner_is_client_runtime):
    from hermes_cli import gateway as gw
    import gateway.status as status
    monkeypatch.setattr(gw, "_running_under_gateway_supervisor", lambda: False)
    monkeypatch.setattr(status, "get_running_pid", lambda *a, **k: 77)
    argv = ["main.py", "gateway", "run"] + (["--client-runtime"] if owner_is_client_runtime else [])
    monkeypatch.setattr(status, "_read_pid_record", lambda pid_path=None: {"pid": 77, "argv": argv})
    if owner_is_client_runtime:
        gw._guard_existing_gateway_process_conflict(replace=False)  # returns: start_gateway replaces it
    else:
        with pytest.raises(SystemExit):
            gw._guard_existing_gateway_process_conflict(replace=False)
