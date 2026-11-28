"""Carry 19: what a client's ``ensure_gateway_runtime`` may start (hermes_cli/gateway_client_start.py).

Default (``gateway.client_may_start`` unset): a ready owner is attached unchanged (O5); an older owner is
never replaced (O6, ``client_replace_refused``); a stopped ENABLED service is never started
(``client_start_refused``); otherwise exactly one client runtime is spawned for exactly the calling home,
never the root multiplexer (O2/O3). ``client_may_start: true`` (profile or root) is the upstream path.
"""
from pathlib import Path

import pytest

CARRY19_GUARDED = True  # tests/conftest.py: do not opt this module into upstream client starts


@pytest.fixture
def estate(tmp_path, monkeypatch):
    """root + profiles/research with fakes for every start/replace primitive; returns a recorder."""
    import hermes_dir_acl
    from hermes_cli import gateway_runtime as runtime, gateway_runtime_replace as replace
    from hermes_cli import gateway_runtime_service as service, gateway_runtime_start as start
    from hermes_cli.gateway_runtime import GatewayDiscovery, GatewayEndpoint

    monkeypatch.setattr(hermes_dir_acl, "process_is_elevated", lambda: False)
    root = tmp_path / "root"
    home = root / "profiles" / "research"
    home.mkdir(parents=True, mode=0o700)
    (root / "config.yaml").write_text("model:\n  default: m\n", encoding="utf-8")
    (home / "config.yaml").write_text("platforms:\n  telegram:\n    enabled: true\n", encoding="utf-8")
    rec = {"spawn": [], "start": [], "replace": [], "services": {}, "state": "absent", "ready_after_spawn": True}
    ready = GatewayDiscovery("ready", endpoint=GatewayEndpoint(
        profile_id=str(home), instance_id="i", authority_epoch=1, runtime_protocol=1,
        api_origin="http://127.0.0.1:1", supervisor="none", capabilities=frozenset({"session-authority-v1"})))
    rec["ready"] = ready

    def discover(h, *, timeout=2.0):
        if rec["state"] == "ready":
            return ready
        if rec["state"] == "incompatible":
            return GatewayDiscovery("incompatible", reason_code="runtime_protocol")
        return GatewayDiscovery("absent")

    def spawn(h, *, deadline, idle_exit=False, force=False, client_runtime=False):
        rec["spawn"].append({"home": Path(h), "idle_exit": idle_exit, "force": force, "client_runtime": client_runtime})
        if rec["ready_after_spawn"]:
            rec["state"] = "ready"
        class Child:
            pid = 4242
            def poll(self):
                return None
        return Child()

    def start_service(svc, *, deadline):
        rec["start"].append(svc)
        rec["state"] = "ready"

    def replace_owner(h, *, deadline):
        rec["replace"].append(Path(h))
        rec["state"] = "absent"
        return None

    monkeypatch.setattr(runtime, "discover_gateway_endpoint", discover)
    monkeypatch.setattr(runtime, "_update_fenced", lambda homes: False)
    monkeypatch.setattr(runtime, "_starting_multiplexer_root", lambda h: None)
    monkeypatch.setattr(runtime, "run_elsewhere_verdict", lambda h: None)
    monkeypatch.setattr(service, "discover_existing_gateway_service",
                        lambda h, *, deadline: rec["services"].get(Path(h).resolve()))
    monkeypatch.setattr(service, "start_existing_gateway_service", start_service)
    monkeypatch.setattr(service, "refresh_ready_owner_launcher", lambda h, observed: None)
    monkeypatch.setattr(start, "spawn_unmanaged_gateway", spawn)
    monkeypatch.setattr(start, "stdio_log_size", lambda h: 0)
    monkeypatch.setattr(replace, "replace_incompatible_owner", replace_owner)
    rec.update(root=root, home=home, runtime=runtime)
    return rec


def _svc(**kw):
    from hermes_cli.gateway_runtime_service import ExistingService
    return ExistingService("systemd", ("systemctl", "--user", "start", "x.service"), **kw)


def _ensure(estate):
    return estate["runtime"].ensure_gateway_runtime(estate["home"], timeout=5.0, idle_exit=True)


def test_absent_profile_gets_a_client_runtime_for_itself_never_the_multiplexer(estate):
    """O2/O3: a gateway-less named profile is served by a client runtime for its OWN home."""
    result = _ensure(estate)
    assert result.state == "ready"
    assert estate["spawn"] == [{"home": estate["home"].resolve(), "idle_exit": False, "force": False,
                                "client_runtime": True}]
    assert estate["start"] == [] and estate["replace"] == []


def test_installed_but_disabled_service_is_not_started_and_a_client_runtime_is_used(estate):
    """research's case: hermes-gateway-research.service installed, disabled. Upstream would start it."""
    estate["services"][estate["home"].resolve()] = _svc(running=False, enabled=False)
    estate["services"][estate["root"].resolve()] = _svc(running=False, enabled=True)
    assert _ensure(estate).state == "ready"
    assert estate["start"] == []
    assert [s["client_runtime"] for s in estate["spawn"]] == [True]


def test_stopped_enabled_service_is_refused_with_the_named_reason(estate):
    from hermes_cli.gateway_client_start import CLIENT_START_REFUSED
    estate["services"][estate["home"].resolve()] = _svc(running=False, enabled=True)
    result = _ensure(estate)
    assert (result.state, result.reason_code) == ("inaccessible", "client_start_refused") == ("inaccessible", CLIENT_START_REFUSED)
    assert "gateway.client_may_start" in result.detail
    assert estate["start"] == [] and estate["spawn"] == []


def test_running_service_is_waited_for_not_started_and_not_spawned_beside(estate):
    estate["services"][estate["home"].resolve()] = _svc(running=True, enabled=True)
    estate["ready_after_spawn"] = False
    result = _ensure(estate)
    assert result.state == "starting" and result.reason_code == "deadline"
    assert estate["start"] == [] and estate["spawn"] == []


def test_ready_owner_is_attached_unchanged_in_both_modes(estate, monkeypatch):
    """O5: infra/johnny5/home with their own running gateway attach exactly as upstream."""
    import hermes_cli.gateway_client_start as client_start
    estate["state"] = "ready"
    assert _ensure(estate) is estate["ready"]
    monkeypatch.setattr(client_start, "client_may_start", lambda home: True)
    assert _ensure(estate) is estate["ready"]
    assert estate["spawn"] == [] and estate["start"] == [] and estate["replace"] == []


def test_older_owner_is_never_replaced_by_default(estate):
    """O6: in the upgrade window a client does not stop the old service gateway."""
    from hermes_cli.gateway_client_start import CLIENT_REPLACE_REFUSED
    estate["state"] = "incompatible"
    result = _ensure(estate)
    assert (result.state, result.reason_code) == ("incompatible", CLIENT_REPLACE_REFUSED)
    assert result.reason_code == "client_replace_refused"
    assert estate["replace"] == [] and estate["spawn"] == [] and estate["start"] == []


def test_older_owner_is_replaced_when_the_profile_opts_in(estate):
    estate["state"] = "incompatible"
    (estate["home"] / "config.yaml").write_text("gateway:\n  client_may_start: true\n", encoding="utf-8")
    assert _ensure(estate).state == "ready"
    assert estate["replace"] == [estate["home"].resolve()]
    assert [s["client_runtime"] for s in estate["spawn"]] == [False]


@pytest.mark.parametrize("where", ["profile", "root"])
def test_opt_in_restores_the_upstream_multiplexer_and_service_start(estate, where):
    """``client_may_start: true`` (profile or root config): the upstream target (root host) is started."""
    target = estate["home"] if where == "profile" else estate["root"]
    (target / "config.yaml").write_text("gateway:\n  client_may_start: true\n", encoding="utf-8")
    root_service = _svc(running=False, enabled=True)
    estate["services"][estate["root"].resolve()] = root_service
    assert _ensure(estate).state == "ready"
    assert estate["start"] == [root_service] and estate["spawn"] == []


def test_opted_in_absent_profile_without_service_spawns_the_root_upstream_way(estate):
    (estate["root"] / "config.yaml").write_text("gateway:\n  client_may_start: yes\n", encoding="utf-8")
    assert _ensure(estate).state == "ready"
    assert estate["spawn"] == [{"home": estate["root"].resolve(), "idle_exit": True, "force": False,
                                "client_runtime": False}]


def test_client_may_start_reads_only_true_tokens(tmp_path):
    from hermes_cli.gateway_client_start import client_may_start, headless_agent_jobs
    home = tmp_path / "solo"
    home.mkdir()
    assert client_may_start(home) is False and headless_agent_jobs(home) is False
    for text, expected in (("gateway:\n  client_may_start: false\n", False), ("gateway: 1\n", False),
                           ("gateway:\n  client_may_start: 'true'\n", True), ("{{bad", False)):
        (home / "config.yaml").write_text(text, encoding="utf-8")
        assert client_may_start(home) is expected, text
    (home / "config.yaml").write_text("cron:\n  headless_agent_jobs: true\n", encoding="utf-8")
    assert headless_agent_jobs(home) is True and client_may_start(home) is False


def test_spawn_command_of_a_client_runtime(tmp_path, monkeypatch):
    """The detached command carries --idle-exit --client-runtime and never --force/--replace."""
    import hermes_dir_acl
    from hermes_cli import gateway_runtime_start as start
    monkeypatch.setattr(hermes_dir_acl, "process_is_elevated", lambda: False)
    seen = {}

    def popen(command, **kwargs):
        seen["command"] = command
        class P:
            pid = 1
        return P()
    monkeypatch.setattr(start.subprocess, "Popen", popen)
    home = tmp_path / "root" / "profiles" / "research"
    home.mkdir(parents=True)
    import time
    start.spawn_unmanaged_gateway(home, deadline=time.monotonic() + 30, client_runtime=True)
    command = seen["command"]
    assert command[command.index("gateway"):] == ["gateway", "run", "--quiet", "--idle-exit", "--client-runtime"]
    assert "--force" not in command and "--replace" not in command
    with pytest.raises(ValueError):
        start.spawn_unmanaged_gateway(home, deadline=time.monotonic() + 30, client_runtime=True, force=True)


def test_systemd_discovery_marks_a_disabled_unit(tmp_path, monkeypatch):
    """``ExistingService.enabled`` follows UnitFileState; a disabled unit is still discovered."""
    import os, sys
    from hermes_cli import gateway as gw
    from hermes_cli import gateway_runtime_service as service
    from hermes_cli.gateway_runtime_service_identity import SYSTEMD_IDENTITY_PROPERTIES
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr("hermes_cli.service_manager._s6_running", lambda: False)
    home = tmp_path / "profile"
    home.mkdir(mode=0o700)
    unit = tmp_path / ".config/systemd/user" / f"hermes-gateway-{service.service_suffix(home)}.service"
    unit.parent.mkdir(parents=True)
    unit.write_text("[Service]\nExecStart=/x\n", encoding="utf-8")
    identity = {key: "" for key in SYSTEMD_IDENTITY_PROPERTIES}
    identity.update(User=str(os.getuid()), DynamicUser="no", Environment=f'"HERMES_HOME={home}"',
                    ExecStart=f'{{ path={sys.executable} ; argv[]={sys.executable} -m hermes_cli.main gateway run ; ignore_errors=no ; }}')
    for state, enabled in (("disabled", False), ("enabled", True)):
        props = "LoadState=loaded\nActiveState=inactive\nSubState=dead\nUnitFileState=" + state + "\n"
        props += "\n".join(f"{k}={v}" for k, v in identity.items())

        class Done:
            def __init__(self, out, code=0):
                self.stdout, self.stderr, self.returncode = out, "", code

        def run(argv, deadline, *, encoding="utf-8", props=props):
            if "show-environment" in argv:
                return Done("")
            if "system" in argv:
                return Done("LoadState=not-found\n", 0)
            return Done(props)
        monkeypatch.setattr(service, "_run", run)
        monkeypatch.setattr(gw, "_systemctl_cmd", lambda system=False: ["systemctl", "system" if system else "user"])
        import time
        found = service._systemd(home, time.monotonic() + 5)
        assert found is not None and found.enabled is enabled and found.running is False


def test_config_defaults_carry_both_keys_off():
    from hermes_cli.config_defaults import DEFAULT_CONFIG
    assert DEFAULT_CONFIG["gateway"]["client_may_start"] is False
    assert DEFAULT_CONFIG["cron"]["headless_agent_jobs"] is False


def test_opted_in_keys_survive_the_default_stripping_save_path():
    """``_strip_default_values`` (the config save/migrate normaliser) keeps a non-default true."""
    from hermes_cli.config import _strip_default_values
    from hermes_cli.config_defaults import DEFAULT_CONFIG
    kept = _strip_default_values({"cron": {"headless_agent_jobs": True}, "gateway": {"client_may_start": True}},
                                 DEFAULT_CONFIG)
    assert kept["cron"]["headless_agent_jobs"] is True and kept["gateway"]["client_may_start"] is True


@pytest.mark.parametrize("behind", [0, 1, 4])
def test_config_migrate_keeps_both_opt_ins(tmp_path, monkeypatch, behind):
    """``hermes config migrate`` (from the current schema and from older stamps) neither drops nor
    rewrites ``cron.headless_agent_jobs`` / ``gateway.client_may_start``."""
    from hermes_cli import config as cfg_mod
    from hermes_cli.config_defaults import DEFAULT_CONFIG
    stamp = DEFAULT_CONFIG["_config_version"] - behind
    (tmp_path / "config.yaml").write_text(
        f"_config_version: {stamp}\ncron:\n  headless_agent_jobs: true\ngateway:\n  client_may_start: true\n",
        encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    cfg_mod.migrate_config(interactive=False, quiet=True)
    raw = cfg_mod.read_user_config_raw(tmp_path / "config.yaml")
    assert raw["cron"]["headless_agent_jobs"] is True and raw["gateway"]["client_may_start"] is True
    from hermes_cli.gateway_client_start import client_may_start, headless_agent_jobs
    assert client_may_start(tmp_path) and headless_agent_jobs(tmp_path)
