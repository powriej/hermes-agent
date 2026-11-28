"""Carry 19 blocker: ``hermes update`` (fleet restart, abort recovery) and ``gateway restart`` must never
relaunch a client runtime. Its profile-derived relaunch argv would be a FULL gateway for that profile
(``--profile research gateway run --replace``: Telegram on a shared token). A client runtime is stopped
and left gone; the next client starts a fresh one."""
import asyncio
import signal
from pathlib import Path
from types import SimpleNamespace

import pytest

from gateway import client_runtime

CARRY19_GUARDED = True
CR_ARGV = ["/venv/python", "-m", "hermes_cli.main", "gateway", "run", "--quiet", "--idle-exit", "--client-runtime"]
FULL_ARGV = ["/venv/python", "-m", "hermes_cli.main", "--profile", "research", "gateway", "run"]


@pytest.fixture
def spawned(monkeypatch):
    """Every detached relaunch that would really be armed (the unchecked watcher), recorded."""
    from hermes_cli import gateway as gw
    calls = []
    monkeypatch.setattr(gw, "_spawn_gateway_restart_watcher_unchecked",
                        lambda old_pid, run_argv, **k: calls.append((old_pid, list(run_argv))) or True)
    monkeypatch.setattr(gw, "_gateway_run_args_for_profile",
                        lambda profile: ["--profile", profile, "gateway", "run", "--replace"])
    return calls


def _argv_of(monkeypatch, mapping):
    from hermes_cli import gateway as gw
    monkeypatch.setattr(gw, "_capture_gateway_argv", lambda pid: mapping.get(pid))
    monkeypatch.setattr(client_runtime, "_process_argv", lambda pid: mapping.get(pid) or [])
    import gateway.status as status
    monkeypatch.setattr(status, "_read_pid_record", lambda pid_path=None: {})


def test_update_arm_never_relaunches_a_client_runtime_both_ways(monkeypatch, spawned):
    from hermes_cli import gateway as gw
    _argv_of(monkeypatch, {77: CR_ARGV, 88: FULL_ARGV})
    assert gw._prepare_profile_gateway_update_restart("research", 77) == "client-runtime"
    assert spawned == []
    assert gw._prepare_profile_gateway_update_restart("research", 88) == "detached"
    assert spawned == [(88, ["--profile", "research", "gateway", "run", "--replace"])]


def test_no_relaunch_builder_ever_arms_for_a_client_runtime(monkeypatch, spawned):
    """Every builder funnels into the watcher; none produces an argv for the client runtime's home."""
    from hermes_cli import gateway as gw
    _argv_of(monkeypatch, {77: CR_ARGV})
    assert gw.launch_detached_profile_gateway_restart("research", 77) is False
    assert gw.launch_detached_gateway_restart_by_cmdline(77, list(CR_ARGV)) is False
    assert gw.launch_detached_gateway_restart_by_cmdline(99, list(CR_ARGV)) is False  # its argv alone suffices
    assert spawned == []


def _fleet_estate(monkeypatch, argv_by_pid):
    import hermes_cli.gateway as gw
    import hermes_cli.update_cmd_fleet as fleet
    import hermes_cli.update_cmd_posix_pause as pause
    from hermes_cli.gateway import ProfileGatewayProcess
    _argv_of(monkeypatch, argv_by_pid)
    procs = [ProfileGatewayProcess(profile="research" if pid == 77 else "offroad", path=Path(f"/h/{pid}"), pid=pid)
             for pid in argv_by_pid]
    monkeypatch.setattr(gw, "_get_service_pids", lambda all_profiles=True: set())
    monkeypatch.setattr(pause, "already_restarted", lambda: {"pids": set()})
    monkeypatch.setattr(gw, "find_gateway_pids", lambda exclude_pids=None, all_profiles=True: list(argv_by_pid))
    monkeypatch.setattr(gw, "find_profile_gateway_processes", lambda exclude_pids=None: procs)
    monkeypatch.setattr(fleet, "_scoped_manual_gateway_pids", lambda pids, keep=(), quiet=False: list(pids))
    monkeypatch.setattr(fleet, "_signalled_identity", lambda pid: None)
    monkeypatch.setattr(fleet, "_drain_or_signal_gateway_for_update", lambda *a, **k: True)
    monkeypatch.setattr(gw, "_wait_for_gateway_exit", lambda **k: None)
    killed = []
    monkeypatch.setattr(fleet.os, "kill", lambda pid, sig: killed.append((pid, sig)))
    out = fleet._GatewayRestartOutcome(incomplete=False, phase_errors=[], pre_restart_gateway_pids=None,
                                       restarted_services=[], failed_or_stale_units=[], relaunched_profiles=[],
                                       externally_supervised_profiles=[], killed_pids=set())
    return fleet, out, killed


def test_update_fleet_restart_stops_a_client_runtime_and_relaunches_nothing(monkeypatch, spawned, capsys):
    fleet, out, killed = _fleet_estate(monkeypatch, {77: CR_ARGV})
    fleet._restart_manual_gateways(out, 5.0)
    assert killed == [(77, signal.SIGTERM)] and spawned == []
    assert out.relaunched_profiles == [] and out.stopped_client_runtime_pids == {77}
    assert 77 in out.stopped_unmapped_pids  # the post-update fleet probe must not expect it back
    printed = capsys.readouterr().out
    assert "client runtime" in printed and "Restart manually" not in printed


def test_update_fleet_restart_still_relaunches_a_real_manual_gateway(monkeypatch, spawned):
    fleet, out, killed = _fleet_estate(monkeypatch, {88: FULL_ARGV})
    fleet._restart_manual_gateways(out, 5.0)
    assert out.relaunched_profiles == ["offroad"] and spawned and out.stopped_client_runtime_pids == set()


def test_update_recovery_never_restarts_a_client_runtime_profile():
    """Abort recovery runs ``-p <profile> gateway restart --detach`` for supervised candidates; a client
    runtime spawned by a systemd timer's tick sits in a systemd cgroup, but is never a candidate."""
    import hermes_cli.update_cmd_fleet as fleet
    plan = SimpleNamespace(runtimes=[
        SimpleNamespace(kind="gateway", profile="research", supervisor="client-runtime"),
        SimpleNamespace(kind="gateway", profile="johnny5", supervisor="systemd")])
    candidates, skipped = fleet._gateway_recovery_partition(plan)
    assert candidates == {"johnny5": "systemd"}
    assert skipped == [{"profile": "research", "kind": "gateway", "supervisor": "client-runtime",
                        "reason": fleet._CLIENT_RUNTIME_SKIP_REASON}]


@pytest.mark.parametrize("is_cr", [True, False])
def test_inventory_labels_a_client_runtime_whatever_cgroup_it_is_in(monkeypatch, is_cr):
    import hermes_cli.update_inventory as inv
    import hermes_cli.gateway as gw
    import hermes_cli.update_receipt as receipt
    import gateway.status as status
    from hermes_cli.gateway import ProfileGatewayProcess
    monkeypatch.setattr(inv, "_supervisor_classifier", lambda: (lambda pid: "systemd"))
    monkeypatch.setattr(receipt, "_socket_identity", lambda home: None)
    monkeypatch.setattr(status, "live_gateway_pid_for_home", lambda home: None)
    monkeypatch.setattr(gw, "find_profile_gateway_processes",
                        lambda: [ProfileGatewayProcess(profile="research", path=Path("/h/research"), pid=77)])
    monkeypatch.setattr(client_runtime, "pid_is_client_runtime", lambda pid, home=None: is_cr)
    plan = inv.UpdatePlan()
    inv._collect_gateway_runtimes(plan, [("research", Path("/h/research"))], set())
    [row] = plan.runtimes
    assert (row.supervisor, row.restart_via) == (("client-runtime", "none") if is_cr else ("systemd", "systemd"))


@pytest.mark.parametrize("is_cr", [True, False])
def test_gateway_restart_stops_a_client_runtime_and_starts_nothing(monkeypatch, is_cr, capsys):
    """``-p research gateway restart --detach`` (Desktop, update recovery): the restart path would start
    research's installed unit or a full detached gateway; for a client runtime it only stops it."""
    from hermes_cli import gateway as gw
    import gateway.status as status
    stopped = []
    monkeypatch.setattr(status, "get_running_pid", lambda *a, **k: 77)
    monkeypatch.setattr(status, "get_process_start_time", lambda pid: 1.0)
    monkeypatch.setattr(status, "terminate_pid", lambda pid, **k: stopped.append(pid))
    monkeypatch.setattr(client_runtime, "pid_is_client_runtime", lambda pid, home=None: is_cr)
    assert gw._stop_client_runtime_instead_of_restart() is is_cr
    assert stopped == ([77] if is_cr else [])


def test_cmd_restart_returns_before_any_service_or_detached_start(monkeypatch):
    from hermes_cli import gateway as gw
    monkeypatch.setattr(gw, "_refuse_from_inside_gateway", lambda *a: None)
    monkeypatch.setattr("hermes_cli.gateway_profile_lifecycle.profile_lifecycle", lambda verb, args: False)
    monkeypatch.setattr(gw, "_guard_named_profile_under_multiplexer", lambda force=False: None)
    monkeypatch.setattr("hermes_cli.gateway_lifecycle_guards.refuse_while_sessions_live", lambda verb, args: None)
    monkeypatch.setattr(gw, "_dispatch_via_service_manager_if_s6", lambda verb: False)
    monkeypatch.setattr(gw, "_stop_client_runtime_instead_of_restart", lambda: True)
    monkeypatch.setattr(gw, "_installed_service_kind_for", lambda *a: pytest.fail("no service restart"))
    monkeypatch.setattr(gw, "_reap_unsupervised_gateway_orphans", lambda: pytest.fail("nothing past the guard"))
    gw._cmd_restart(SimpleNamespace(system=False, all=False, force=False, detach=True))


@pytest.mark.parametrize("on", [True, False])
def test_a_client_runtime_never_launches_its_own_restart_helper(monkeypatch, on):
    import subprocess
    import gateway.run as run
    from gateway.run_shutdown import GatewayShutdownMixin
    launched = []
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: launched.append(a) or SimpleNamespace(pid=1))
    monkeypatch.setattr(run, "_resolve_hermes_bin", lambda: ["/venv/python", "-m", "hermes_cli.main"])
    monkeypatch.setattr(GatewayShutdownMixin, "_restart_watcher_env", staticmethod(lambda: {}))
    monkeypatch.setattr("sys.platform", "linux")
    host = SimpleNamespace(_detached_restart_helper_started=False, _restart_drain_timeout=0.0)
    if on:
        client_runtime.activate()
    asyncio.run(GatewayShutdownMixin._launch_detached_restart_command(host))
    assert (launched == []) is on


def test_a_client_runtime_never_promotes_itself_to_a_multiplexer():
    from gateway.run_profile_reconcile import GatewayProfileReconcileMixin
    client_runtime.activate()
    host = SimpleNamespace(_reconcile_lock=lambda: pytest.fail("never reached"))
    assert asyncio.run(GatewayProfileReconcileMixin._multiplex_for_added_profile(host)) is False
