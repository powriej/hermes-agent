"""Carry 19 (O1): ``cron.headless_agent_jobs: true`` lets a headless ``hermes cron tick`` fire agent jobs
while nothing serves the home; without it the v0.23.4 hold is unchanged. The fire itself goes through
``run_canonical_job`` -> ``connect_gateway`` -> ensure, which (guarded default) starts a client runtime
for this home only (tests/hermes_cli/test_gateway_spawn_guard_carry19.py)."""
from datetime import timedelta

import pytest

import cron.jobs as J
import cron.scheduler as S
from cron import scheduler_authority, scheduler_gateway_gate as gate

CARRY19_GUARDED = True


@pytest.fixture
def cron_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "cron").mkdir(parents=True)
    (home / "scripts").mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(J, "HERMES_DIR", home)
    monkeypatch.setattr(J, "CRON_DIR", home / "cron")
    monkeypatch.setattr(J, "JOBS_FILE", home / "cron" / "jobs.json")
    monkeypatch.setattr(J, "OUTPUT_DIR", home / "cron" / "output")
    monkeypatch.setattr(S, "_hermes_home", home)
    monkeypatch.setattr(S, "_sweep_mcp_orphans", lambda: None)
    S._running_job_ids.clear()
    return home


def _opt_in(home, extra=""):
    (home / "config.yaml").write_text("cron:\n  headless_agent_jobs: true\n" + extra, encoding="utf-8")


def _due_agent_job():
    job = J.create_job(prompt="summarise inbox", schedule="every 1h", name="agent", deliver="local")
    stored = J.load_jobs()
    slot = (J._hermes_now() - timedelta(minutes=1)).replace(microsecond=0).isoformat()
    next(r for r in stored if r["id"] == job["id"])["next_run_at"] = slot
    J.save_jobs(stored)
    return job


def _no_service(monkeypatch, enabled_stopped=False):
    import hermes_cli.gateway_client_start as client_start
    monkeypatch.setattr(client_start, "enabled_service_refusal", lambda home, *, deadline: enabled_stopped)


def test_opted_in_tick_dispatches_the_agent_job(cron_home, monkeypatch):
    _opt_in(cron_home)
    _no_service(monkeypatch)
    fired = []

    def canonical(job, **kwargs):
        fired.append(job["id"])
        return True, "# Cron Job\n\nok\n", "ok", None
    monkeypatch.setattr(scheduler_authority, "run_canonical_job", canonical)
    job = _due_agent_job()
    assert S.tick(verbose=False, headless=True) == 1
    assert fired == [job["id"]]
    stored = {j["id"]: j for j in J.load_jobs()}[job["id"]]
    assert stored["last_run_at"] is not None and stored.get("last_fire_error") is None


def test_not_opted_in_tick_still_holds(cron_home, monkeypatch):
    _no_service(monkeypatch)
    monkeypatch.setattr(scheduler_authority, "run_canonical_job",
                        lambda job, **k: pytest.fail("held job must not fire"))
    job = _due_agent_job()
    assert S.tick(verbose=False, headless=True) == 0
    stored = {j["id"]: j for j in J.load_jobs()}[job["id"]]
    assert stored["last_run_at"] is None
    assert stored["last_fire_error"]["detail"] == "Skipped: " + gate.GATEWAY_DOWN_HINT


def test_opted_in_tick_holds_while_an_enabled_service_is_stopped(cron_home, monkeypatch):
    """The tick never starts a profile's own service; it holds (no failed run) until it is up."""
    _opt_in(cron_home)
    _no_service(monkeypatch, enabled_stopped=True)
    monkeypatch.setattr(scheduler_authority, "run_canonical_job",
                        lambda job, **k: pytest.fail("held job must not fire"))
    job = _due_agent_job()
    assert S.tick(verbose=False, headless=True) == 0
    stored = {j["id"]: j for j in J.load_jobs()}[job["id"]]
    assert stored["last_run_at"] is None
    assert stored["last_fire_error"]["detail"] == "Skipped: " + gate.CLIENT_RUNTIME_SERVICE_HINT


def test_opted_in_still_holds_every_not_ready_state_but_absent(cron_home, monkeypatch):
    from hermes_cli import gateway_runtime
    from hermes_cli.gateway_runtime import GatewayDiscovery
    _opt_in(cron_home)
    _no_service(monkeypatch)
    for state in ("starting", "draining", "inaccessible", "incompatible"):
        monkeypatch.setattr(gateway_runtime, "discover_gateway_endpoint",
                            lambda home, *, timeout, state=state: GatewayDiscovery(state))
        assert gate._gateway_unavailable(cron_home) is not None, state
    monkeypatch.setattr(gateway_runtime, "discover_gateway_endpoint",
                        lambda home, *, timeout: GatewayDiscovery("absent"))
    assert gate._gateway_unavailable(cron_home) is None


def test_unreadable_service_manager_holds(cron_home, monkeypatch):
    import hermes_cli.gateway_client_start as client_start
    _opt_in(cron_home)

    def broken(home, *, deadline):
        raise RuntimeError("no bus")
    monkeypatch.setattr(client_start, "enabled_service_refusal", broken)
    assert "cannot be read" in gate._absent_hint(cron_home)


def test_opted_in_with_client_may_start_skips_the_service_probe(cron_home, monkeypatch):
    import hermes_cli.gateway_client_start as client_start
    _opt_in(cron_home, "gateway:\n  client_may_start: true\n")
    monkeypatch.setattr(client_start, "enabled_service_refusal",
                        lambda home, *, deadline: pytest.fail("upstream starts were asked for"))
    assert gate._absent_hint(cron_home) is None


def test_opted_in_tick_runs_the_agent_job_when_the_unit_is_masked(cron_home, monkeypatch):
    """Defect 1, tick side: a masked unit is no reason to hold (was "service manager unreadable")."""
    from hermes_cli import gateway_runtime_service as service
    _opt_in(cron_home)
    error = service.RuntimeStartError("service_masked")
    error.unit_states = ("masked", "inactive")

    def masked(home, *, deadline):
        raise error
    monkeypatch.setattr(service, "discover_existing_gateway_service", masked)
    fired = []
    monkeypatch.setattr(scheduler_authority, "run_canonical_job",
                        lambda job, **k: fired.append(job["id"]) or (True, "# ok\n", "ok", None))
    job = _due_agent_job()
    assert S.tick(verbose=False, headless=True) == 1 and fired == [job["id"]]


@pytest.mark.parametrize("reason, states, held", [
    ("profile_mismatch", ("enabled", "active"), True), ("service_identity_unverified", ("disabled", "inactive"), False),
    ("service_failed", ("enabled", "failed"), True)])
def test_tick_holds_on_named_unit_refusals_only_when_the_unit_is_owned_or_running(cron_home, monkeypatch, reason, states, held):
    from hermes_cli import gateway_runtime_service as service
    _opt_in(cron_home)
    error = service.RuntimeStartError(reason)
    error.unit_states = states

    def refuse(home, *, deadline):
        raise error
    monkeypatch.setattr(service, "discover_existing_gateway_service", refuse)
    assert (gate._absent_hint(cron_home) is not None) is held
