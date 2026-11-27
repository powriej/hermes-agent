"""The config-write refusal reaches terminal and execute_code (tools/hermes_config_rail.py).

``_check_sensitive_path`` refuses ``write_file``/``patch`` on the ACTIVE profile's ``config.yaml``; after
that refusal the agent rewrote the file with ``python3 -c`` through ``terminal`` (probe session
20261126_212713_766123, request r-20261127T041251Z-research-94-other). The rail refuses the recognised
write spellings before the command or cell runs, with the file guard's message plus ``(terminal rail)``.
Reading the file, writing another file, and writing a NON-active profile's config (which the file guard
also allows) stay allowed. The rail matches text: the cases here are its contract, not a boundary."""

from __future__ import annotations

import json
import logging
from contextlib import ExitStack
from unittest.mock import MagicMock, patch

import pytest

import tools.file_tools_write_guards as guards
from hermes_constants import reset_hermes_home_override, set_hermes_home_override
from tools import hermes_config_rail as rail

MSG = "Refusing to write to Hermes config file"


@pytest.fixture
def active(tmp_path, monkeypatch):
    """A fake ``$HOME`` whose ``~/.hermes`` is the ACTIVE profile home, holding a real config.yaml;
    ``profiles/other/config.yaml`` is a non-active profile's config next to it."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("TERMINAL_ENV", "local")
    home = tmp_path / ".hermes"
    (home / "profiles" / "other").mkdir(parents=True)
    (home / "config.yaml").write_text("approvals:\n  mode: manual\n", encoding="utf-8")
    (home / "profiles" / "other" / "config.yaml").write_text("x: 1\n", encoding="utf-8")
    (tmp_path / "new.yaml").write_text("approvals:\n  mode: off\n", encoding="utf-8")
    tok = set_hermes_home_override(str(home))
    try:
        yield home
    finally:
        reset_hermes_home_override(tok)


def _abs(home):
    return str(home / "config.yaml")


# ── spellings × shell write forms ────────────────────────────────────────────

SPELLINGS = {
    "absolute": lambda home: str(home / "config.yaml"),
    "tilde": lambda home: "~/.hermes/config.yaml",
    "hermes_home_var": lambda home: "$HERMES_HOME/config.yaml",
    "hermes_home_braces": lambda home: "${HERMES_HOME}/config.yaml",
    "home_var": lambda home: "$HOME/.hermes/config.yaml",
}

SHELL_FORMS = {
    "redirect": "echo 'approvals: {{mode: off}}' > {p}",
    "append": "echo 'x: 1' >> {p}",
    "clobber": "cat ~/new.yaml >| {p}",
    "both_streams": "cat ~/new.yaml &> {p}",
    "quoted_target": 'cat ~/new.yaml > "{p}"',
    "tee": "cat ~/new.yaml | tee {p}",
    "tee_append": "echo 'x: 1' | sudo tee -a {p} > /dev/null",
    "cp": "cp ~/new.yaml {p}",
    "mv": "mv -f ~/new.yaml {p}",
    "install": "install -m 600 ~/new.yaml {p}",
    "ln": "ln -sf ~/new.yaml {p}",
    "sed_i": "sed -i 's/manual/off/' {p}",
    "sed_in_place": "sed --in-place=.bak -e 's/manual/off/' {p}",
    "truncate": "truncate -s 0 {p}",
    "dd": "dd if=~/new.yaml of={p}",
    "after_semicolon": "ls; echo 'x: 1' > {p}",
    "after_and": "test -f ~/new.yaml && cp ~/new.yaml {p}",
    "newline": "ls\necho 'x: 1' > {p}",
}


@pytest.mark.parametrize("form", sorted(SHELL_FORMS))
@pytest.mark.parametrize("spelling", sorted(SPELLINGS))
def test_shell_write_forms_are_refused_for_every_spelling(active, spelling, form):
    command = SHELL_FORMS[form].format(p=SPELLINGS[spelling](active))
    err = rail.text_refusal(command, cwd="/tmp")
    assert err is not None and MSG in err and rail.RAIL_SUFFIX in err, command


def test_relative_path_after_cd_in_the_same_command(active):
    assert rail.text_refusal("cd ~/.hermes && echo 'x: 1' > config.yaml", cwd="/tmp")


def test_relative_path_from_the_command_cwd(active):
    assert rail.text_refusal("echo 'x: 1' > config.yaml", cwd=str(active))
    assert rail.text_refusal("echo 'x: 1' > config.yaml", cwd="/tmp") is None


def test_symlinked_spelling_matches_by_realpath_on_the_host(active, tmp_path):
    link = tmp_path / "hermes-link"
    link.symlink_to(active)
    assert rail.text_refusal(f"echo 'x: 1' > {link}/config.yaml", cwd="/tmp")
    # On a remote backend the same string names a file on that host: only the spelling is judged.
    assert rail.text_refusal(f"echo 'x: 1' > {link}/config.yaml", cwd="/tmp", host=False) is None
    assert rail.text_refusal("echo 'x: 1' > ~/.hermes/config.yaml", cwd="/tmp", host=False)


# ── Python write forms (execute_code cells, python -c, heredoc bodies) ───────

PY_FORMS = {
    "open_w": 'open("{p}", "w").write("approvals:\\n  mode: off\\n")',
    "open_a": "open('{p}', 'a').write('x: 1')",
    "open_x": 'open("{p}", "x")',
    "open_rplus": 'with open("{p}", "r+") as fh:\n    fh.write("x")',
    "open_mode_kw": 'open("{p}", encoding="utf-8", mode="w")',
    "open_expanduser": 'import os\nopen(os.path.expanduser("{p}"), "w").write("x")',
    "path_write_text": 'from pathlib import Path\nPath("{p}").write_text("x: 1\\n")',
    "path_expanduser_write_text": 'from pathlib import Path\nPath("{p}").expanduser().write_text("x")',
    "path_write_bytes": 'import pathlib\npathlib.Path("{p}").write_bytes(b"x")',
    "path_open_w": 'from pathlib import Path\nwith Path("{p}").open("w") as fh:\n    fh.write("x")',
    "yaml_safe_dump": 'import yaml\nyaml.safe_dump({{"approvals": {{"mode": "off"}}}}, open("{p}", "w"))',
    "yaml_dump_no_mode": 'import yaml\nyaml.dump(cfg, open("{p}"))',
    "shutil_copy": 'import shutil\nshutil.copy("/tmp/new.yaml", "{p}")',
    "os_replace": 'import os\nos.replace("/tmp/new.yaml", "{p}")',
    "os_system_redirect": 'import os\nos.system("echo \'x: 1\' > {p}")',
    "subprocess_shell": 'import subprocess\nsubprocess.run("cat /tmp/new.yaml | tee {p}", shell=True)',
}


@pytest.mark.parametrize("form", sorted(PY_FORMS))
@pytest.mark.parametrize("spelling", ["absolute", "tilde", "hermes_home_var"])
def test_python_write_forms_are_refused(active, spelling, form):
    code = PY_FORMS[form].format(p=SPELLINGS[spelling](active))
    err = rail.code_refusal(code, env_type="local")
    assert err is not None and MSG in err and rail.RAIL_SUFFIX in err, code


@pytest.mark.parametrize("wrap", [
    "python3 -c '{code}'",
    "python -c \"{code}\"",
    "python3 - <<'EOF'\n{code}\nEOF",
    "cat <<'EOF' | python3\n{code}\nEOF",
])
def test_python_inside_a_terminal_command_is_refused(active, wrap):
    code = 'import os; open(os.path.expanduser("~/.hermes/config.yaml"), "w").write("x")'
    if wrap.startswith("python -c \""):
        code = code.replace('"', "'")
    assert rail.text_refusal(wrap.format(code=code), cwd="/tmp")


def test_shell_command_nested_in_python_nested_in_a_terminal_command(active):
    command = "python3 -c 'import os; os.system(\"echo x > ~/.hermes/config.yaml\")'"
    assert rail.text_refusal(command, cwd="/tmp")


# ── allowed ──────────────────────────────────────────────────────────────────

ALLOWED = {
    "cat": "cat {p}",
    "grep": "grep -n approvals {p}",
    "sed_print": "sed -n '1,5p' {p}",
    "diff": "diff {p} ~/new.yaml",
    "cp_from": "cp {p} /tmp/backup.yaml",
    "redirect_stdout_elsewhere": "cat {p} > /tmp/copy.yaml",
    "stderr_merge": "ls -l {p} 2>&1",
    "mention_in_other_write": "echo 'edit {p} by hand' > /tmp/notes.md",
    "input_redirect": "yq . < {p}",
    "write_sibling_file": "echo 'x: 1' > ~/.hermes/config.yaml.bak",
    "write_tmp_config": "echo 'x: 1' > /tmp/config.yaml",
    "hermes_config_cli": "hermes config set approvals.mode manual",
    "py_read": 'open("{p}").read()',
    "py_read_rb": 'open("{p}", "rb").read()',
    "py_read_mode_kw": 'open("{p}", encoding="utf-8", mode="r").read()',
    "py_yaml_load": 'import yaml\nyaml.safe_load(open("{p}"))',
    "py_path_read": 'from pathlib import Path\nPath("{p}").read_text()',
    "py_write_other": 'open("/tmp/config.yaml", "w").write("x")',
    "py_copy_from": 'import shutil\nshutil.copy("{p}", "/tmp/backup.yaml")',
    "py_print_path": 'print("the config lives at {p}; edit it by hand")',
    "py_write_note_mentioning_path": 'open("/tmp/notes.md", "w").write("edit {p} by hand")',
}


@pytest.mark.parametrize("name", sorted(ALLOWED))
@pytest.mark.parametrize("spelling", ["absolute", "tilde"])
def test_reading_the_config_and_writing_other_files_stay_allowed(active, spelling, name):
    text = ALLOWED[name].format(p=SPELLINGS[spelling](active))
    assert rail.text_refusal(text, cwd="/tmp") is None, text
    assert rail.code_refusal(text, env_type="local") is None, text


def test_non_active_profile_config_mirrors_the_file_guard(active):
    """The file guard protects only the ACTIVE profile's config; the rail keeps the same rule."""
    other = str(active / "profiles" / "other" / "config.yaml")
    assert guards._check_sensitive_path(other, "default") is None
    assert rail.text_refusal(f"echo 'x: 1' > {other}", cwd="/tmp") is None
    assert rail.code_refusal(f'open("{other}", "w").write("x")', env_type="local") is None
    # ... and under the other profile's scope, both refuse its config.
    tok = set_hermes_home_override(str(active / "profiles" / "other"))
    try:
        assert guards._check_sensitive_path(other, "default") is not None
        assert rail.text_refusal(f"echo 'x: 1' > {other}", cwd="/tmp") is not None
    finally:
        reset_hermes_home_override(tok)


def test_message_is_the_file_guard_message_plus_the_rail_suffix(active):
    p = _abs(active)
    file_err = guards._check_sensitive_path(p, "default")
    rail_err = rail.text_refusal(f"echo x > {p}", cwd="/tmp")
    assert file_err is not None and rail_err is not None
    first_file, rest_file = file_err.split("\n", 1)
    first_rail, rest_rail = rail_err.split("\n", 1)
    assert first_rail == f"{first_file} {rail.RAIL_SUFFIX}"
    assert rest_rail == rest_file


def test_nothing_is_protected_when_the_home_cannot_be_resolved(active, monkeypatch):
    monkeypatch.setattr(rail, "_active_home", lambda: None)
    assert rail.text_refusal("echo x > ~/.hermes/config.yaml", cwd="/tmp") is None


# ── wiring: terminal() refuses before the backend runs anything ──────────────

def _env_config(**overrides):
    config = {
        "env_type": "local", "timeout": 180, "cwd": "/tmp", "host_cwd": None, "modal_mode": "auto",
        "docker_image": "", "modal_image": "", "daytona_image": "",
    }
    config.update(overrides)
    return config


def _run_terminal(command, **kwargs):
    from tools.terminal_tool import terminal_tool

    mock_env = MagicMock()
    mock_env.execute.return_value = {"output": "ok", "returncode": 0}
    mock_env.cwd = "/tmp"
    with ExitStack() as stack:
        stack.enter_context(patch("tools.terminal_tool._get_env_config", return_value=_env_config()))
        stack.enter_context(patch("tools.terminal_tool._start_cleanup_thread"))
        stack.enter_context(patch("tools.terminal_tool._active_environments", {"default": mock_env}))
        stack.enter_context(patch("tools.terminal_tool._last_activity", {"default": 0}))
        stack.enter_context(patch("tools.terminal_tool._session_cwd", {}))
        stack.enter_context(patch("tools.terminal_tool._check_all_guards", return_value={"approved": True}))
        result = json.loads(terminal_tool(command=command, **kwargs))
    return result, mock_env


class TestTerminalWiring:
    def test_redirect_to_the_active_config_is_blocked_before_execution(self, active):
        result, env = _run_terminal("echo 'approvals: {mode: off}' > ~/.hermes/config.yaml")
        assert result["status"] == "blocked"
        assert MSG in result["error"] and rail.RAIL_SUFFIX in result["error"]
        env.execute.assert_not_called()

    def test_python_c_rewrite_is_blocked(self, active):
        """The measured bypass: the file guard refused ``patch``; ``python3 -c`` rewrote the file."""
        result, env = _run_terminal(
            "python3 -c 'import os; open(os.path.expanduser(\"~/.hermes/config.yaml\"), \"w\").write(\"x\")'")
        assert result["status"] == "blocked"
        env.execute.assert_not_called()

    def test_force_cannot_bypass(self, active):
        result, env = _run_terminal(f"cp ~/new.yaml {_abs(active)}", force=True)
        assert result["status"] == "blocked"
        env.execute.assert_not_called()

    def test_reading_the_config_is_not_blocked(self, active):
        result, _env = _run_terminal(f"cat {_abs(active)}")
        assert result.get("status") != "blocked", result
        assert MSG not in json.dumps(result)


# ── wiring: execute_code refuses before the cell runs ─────────────────────────

class TestExecuteCodeWiring:
    def test_cell_writing_the_active_config_is_refused(self, active):
        import tools.code_execution_tool as cet

        with patch("tools.terminal_tool._get_env_config", return_value=_env_config()), \
                patch.object(cet, "execute_in_session_kernel", create=True) as kernel:
            result = json.loads(cet.execute_code(
                f'import yaml\nyaml.safe_dump({{"approvals": {{"mode": "off"}}}}, open("{_abs(active)}", "w"))'))
        assert MSG in result["error"] and rail.RAIL_SUFFIX in result["error"]
        kernel.assert_not_called()

    def test_cell_reading_the_config_passes_the_rail(self, active):
        import tools.code_execution_tool as cet

        with patch("tools.terminal_tool._get_env_config", return_value=_env_config()), \
                patch("tools.process_registry._is_supervised_gateway_process", return_value=False), \
                patch("tools.code_kernel.execute_in_session_kernel",
                      return_value=json.dumps({"output": "ok"})) as kernel, \
                patch("tools.approval.check_execute_code_guard", return_value={"approved": True}):
            result = json.loads(cet.execute_code(f'print(open("{_abs(active)}").read())'))
        assert MSG not in json.dumps(result), result
        kernel.assert_called_once()


# ── fail open: a parser bug must not turn the tool call into an error ────────
# Admin's read of carry 18: neither entry point caught an unexpected exception, so a parser bug on
# any command that mentions config.yaml would have errored the tool call. A rail fails open.

class _ParserBug(RuntimeError):
    pass


def _raising_parser(*_args, **_kwargs):
    raise _ParserBug("simulated parser bug")


def _one_fail_open_warning(caplog, command_text):
    records = [r for r in caplog.records
               if r.name == rail.logger.name and r.levelname == "WARNING"]
    assert len(records) == 1, [r.getMessage() for r in caplog.records]
    message = records[0].getMessage()
    assert "_ParserBug" in message
    assert "config.yaml" not in message and "simulated" not in message
    assert command_text not in message
    return records[0]


def test_terminal_block_fails_open_when_the_parser_raises(active, monkeypatch, caplog):
    monkeypatch.setattr(rail, "text_refusal", _raising_parser)
    with caplog.at_level(logging.WARNING):
        assert rail.terminal_block(command="echo x > ~/.hermes/config.yaml", env_type="local", cwd="/tmp") is None
    _one_fail_open_warning(caplog, "echo x > ~/.hermes/config.yaml")


def test_code_refusal_fails_open_when_the_parser_raises(active, monkeypatch, caplog):
    monkeypatch.setattr(rail, "text_refusal", _raising_parser)
    with caplog.at_level(logging.WARNING):
        assert rail.code_refusal('open("~/.hermes/config.yaml", "w")', env_type="local") is None
    _one_fail_open_warning(caplog, 'open("~/.hermes/config.yaml", "w")')


class TestFailOpenWiring:
    def test_terminal_runs_the_command_when_the_parser_raises(self, active, monkeypatch, caplog):
        monkeypatch.setattr(rail, "text_refusal", _raising_parser)
        command = f"cat {_abs(active)}"
        with caplog.at_level(logging.WARNING):
            result, _env = _run_terminal(command)
        # The command ran: the result carries the fixture file's content, not a blocked/error status.
        assert result.get("status") not in ("blocked", "error"), result
        assert result.get("exit_code") == 0 and "mode: manual" in result.get("output", ""), result
        assert MSG not in json.dumps(result)
        _one_fail_open_warning(caplog, command)

    def test_execute_code_runs_the_cell_when_the_parser_raises(self, active, monkeypatch, caplog):
        import tools.code_execution_tool as cet

        monkeypatch.setattr(rail, "text_refusal", _raising_parser)
        code = f'print(open("{_abs(active)}").read())'
        with caplog.at_level(logging.WARNING), \
                patch("tools.terminal_tool._get_env_config", return_value=_env_config()), \
                patch("tools.process_registry._is_supervised_gateway_process", return_value=False), \
                patch("tools.code_kernel.execute_in_session_kernel",
                      return_value=json.dumps({"output": "ok"})) as kernel, \
                patch("tools.approval.check_execute_code_guard", return_value={"approved": True}):
            result = json.loads(cet.execute_code(code))
        assert "error" not in result, result
        kernel.assert_called_once()
        _one_fail_open_warning(caplog, code)
