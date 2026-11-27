"""Terminal / execute_code rail against writing the ACTIVE profile's ``config.yaml``.

``_check_sensitive_path`` (tools/file_tools_write_guards.py) refuses ``write_file`` / ``patch`` on the
Hermes config file, because ``approvals.mode`` and the other security settings live there. The refusal
only covered the file tools: after a refused ``patch`` the agent rewrote the same file with
``python3 -c`` through ``terminal`` (probe session 20261126_212713_766123, request
r-20261127T041251Z-research-94-other). This module adds the SAME refusal, with the suffix
``(terminal rail)``, to ``terminal`` (before the command runs) and ``execute_code`` (before the cell runs).

Protected target: exactly what the file guard protects -- ``get_hermes_home() / "config.yaml"`` of the
ACTIVE profile, resolved per call (a multiplexed gateway serves many profiles in one process, #107327).
The root ``~/.hermes/config.yaml`` under a named profile and another profile's ``config.yaml`` are NOT
protected here either; the two guards keep one rule.

Spellings recognised, each after ``~`` / ``$HOME`` / ``$HERMES_HOME`` / ``${...}`` expansion and
``normpath`` (and ``realpath`` when the command runs on this host, so a symlinked home still matches):
the absolute path, ``~``-relative, ``$HERMES_HOME``-relative, and a relative path from the command's
cwd (``cd`` inside the same command is followed).

Write forms recognised:

* shell: redirection to the path (``>``, ``>>``, ``>|``, ``&>``, ``&>>``), ``tee`` / ``tee -a``,
  ``cp`` / ``mv`` / ``install`` / ``ln`` with the path as the LAST operand, ``sed -i`` /
  ``--in-place`` naming the path, ``truncate``, ``dd of=``; wrappers ``sudo``, ``env``, ``nohup``,
  ``command``, ``exec``, ``time``, ``nice``, ``VAR=value`` are skipped first;
* Python (the terminal command text as well, so ``python3 -c '...'`` and heredoc bodies are covered):
  ``open(<path>, 'w'|'a'|'x'|'r+'|mode=...)``, ``Path(<path>).write_text`` / ``.write_bytes`` /
  ``.open('w')``, ``yaml.dump`` / ``safe_dump`` with an ``open(<path>...)`` stream,
  ``shutil.copy*`` / ``shutil.move`` / ``os.rename`` / ``os.replace`` with the path as destination;
* a string literal that is itself a shell command or Python source (``os.system("... > <path>")``,
  ``subprocess.run("...", shell=True)``) is scanned the same way, two levels deep.

Reading the file (``cat``, ``grep``, ``open(<path>)``, ``cp <path> elsewhere``) stays allowed.

THIS IS A RAIL, NOT A BOUNDARY. It matches text; a terminal can always find another way. It does NOT
catch: the path built from variables or pieces (``p=~/.hermes; echo > $p/config.yaml`` with ``p``
set in an EARLIER command, ``Path.home() / ".hermes" / "config.yaml"``, ``os.path.join``,
f-strings), ``cd`` done in an earlier command, base64 / hex / ``printf`` escapes, other interpreters'
quoting (perl, node, ruby, awk ``>``), editors, ``rm`` followed by a re-create via a renamed
helper, ``xargs``, ``find -exec``, ``rsync``, scripts on disk, or a write made by a program the
command starts. Closing those one by one is not a goal; the file guard, approvals and the operator's
own controls stay the real controls.
"""

from __future__ import annotations

import logging
import os
import re
import shlex
from typing import Iterable, Optional

from hermes_constants import get_hermes_home

logger = logging.getLogger(__name__)

RAIL_SUFFIX = "(terminal rail)"

_WRAPPERS = frozenset({"sudo", "env", "nohup", "command", "exec", "time", "nice", "doas", "builtin"})
_ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# Commands whose LAST operand is written (destination).
_DEST_LAST = frozenset({"cp", "mv", "install", "ln"})
# Commands writing every operand that is not an option.
_WRITES_OPERANDS = frozenset({"tee", "truncate"})
_SED_INPLACE = frozenset({"-i", "--in-place", "-I"})
_MAX_DEPTH = 2

# Python: the quoted path with its immediate context. ``(?P<q>...)`` is the quote char.
_OPEN_BEFORE_RE = re.compile(
    r"\bopen\(\s*(?:(?:[\w.]*Path|os\.path\.expanduser|str)\(\s*)?$")
_WRITE_MODE_AFTER_RE = re.compile(
    r"^\s*\)?\s*,\s*(?:(?P<q>['\"])(?P<mode>[rwaxbt+U]*)(?P=q)"
    r"|[^()\n]*?\bmode\s*=\s*(?P<q2>['\"])(?P<mode2>[rwaxbt+U]*)(?P=q2))")
_DUMP_BEFORE_RE = re.compile(r"\bdump(?:_all)?\([^;\n]*\bopen\(\s*(?:[\w.]*Path\(\s*)?$")
_PATH_BEFORE_RE = re.compile(r"\b(?:[\w.]*Path)\(\s*$")
_PATH_WRITE_AFTER_RE = re.compile(
    r"^\s*\)\s*(?:\.\s*(?:expanduser|resolve|absolute)\(\s*\)\s*)*"
    r"\.\s*(?:write_text\(|write_bytes\(|open\(\s*(?:mode\s*=\s*)?(?P<q>['\"])[rbt+]*[wax+])")
_COPY_DEST_BEFORE_RE = re.compile(
    r"\b(?:shutil\.(?:copy\w*|move)|os\.(?:rename|replace|link|symlink))\(\s*[^,()]*,\s*"
    r"(?:(?:[\w.]*Path|os\.path\.expanduser)\(\s*)?$")
# Any string literal, outermost first (triple quotes before single).
_LITERAL_RE = re.compile(r"(?P<q>\"\"\"|'''|\"|')(?P<body>.*?)(?P=q)", re.DOTALL)

_WINDOW = 160


def refusal_message(spelling: str) -> str:
    """The file guard's message, verbatim, plus the rail suffix."""
    return (
        f"Refusing to write to Hermes config file: {spelling} {RAIL_SUFFIX}\n"
        "Agent cannot modify security-sensitive configuration. "
        "Edit ~/.hermes/config.yaml directly or use 'hermes config' instead.")


def _active_home() -> Optional[str]:
    try:
        return str(get_hermes_home())
    except Exception:
        return None


def protected_config_paths() -> tuple[str, ...]:
    """``(<home>/config.yaml as spelled, its realpath)`` for the ACTIVE profile; empty when the home
    cannot be resolved (nothing is protected rather than an unrelated home being substituted,
    exactly like ``_get_hermes_config_resolved``)."""
    home = _active_home()
    if not home:
        return ()
    spelled = os.path.normpath(os.path.join(home, "config.yaml"))
    try:
        resolved = os.path.realpath(spelled)
    except Exception:
        resolved = spelled
    return (spelled, resolved) if resolved != spelled else (spelled,)


def _expand(candidate: str, cwd: str, home: str) -> Optional[str]:
    """Shell/Python spelling -> normalised absolute path, or None when it cannot name a file we judge."""
    text = candidate.strip()
    if not text or text.startswith("-"):
        return None
    hermes_home = home
    text = (text.replace("${HERMES_HOME}", hermes_home).replace("$HERMES_HOME", hermes_home)
            .replace("${HOME}", os.path.expanduser("~")).replace("$HOME", os.path.expanduser("~")))
    if "$" in text:
        return None  # an unexpanded variable: not caught (documented)
    if text.startswith("~"):
        text = os.path.expanduser(text)
    if not os.path.isabs(text):
        if not cwd:
            return None
        text = os.path.join(cwd, text)
    return os.path.normpath(text)


def _names_protected(candidate: str, cwd: str, host: bool) -> bool:
    protected = protected_config_paths()
    if not protected:
        return False
    home = _active_home() or ""
    path = _expand(candidate, cwd, home)
    if path is None:
        return False
    if path in protected:
        return True
    if host:
        try:
            if os.path.realpath(path) in protected:
                return True
            return any(os.path.samefile(path, p) for p in protected if os.path.exists(p))
        except (OSError, ValueError):
            return False
    return False


# ── shell form ─────────────────────────────────────────────────────────────

def _unquoted_newlines_to_semicolons(command: str) -> str:
    out, quote = [], None
    for ch in command:
        if quote:
            quote = None if ch == quote else quote
        elif ch in "'\"":
            quote = ch
        elif ch == "\n":
            ch = ";"
        out.append(ch)
    return "".join(out)


def _tokens(command: str) -> list[str]:
    lexer = shlex.shlex(_unquoted_newlines_to_semicolons(command), posix=True, punctuation_chars=";&|<>()")
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        return list(lexer)
    except ValueError:  # unbalanced quotes: whitespace words, still judged
        return command.split()


def _segments(tokens: list[str]) -> Iterable[tuple[list[str], list[str]]]:
    """Yield ``(argv, redirect_targets)`` per simple command."""
    argv: list[str] = []
    targets: list[str] = []
    it = iter(tokens)
    for tok in it:
        if ">" in tok and set(tok) <= set("&>|0123456789"):
            if not tok.endswith("&"):
                target = next(it, "")
                if target and not target.startswith("&"):
                    targets.append(target)
            continue
        if tok in ("<", "<<", "<<<", "<<-", "<>"):
            next(it, "")  # read side: input file / heredoc delimiter / here-string
            continue
        if tok and set(tok) <= set(";&|()"):
            yield argv, targets
            argv, targets = [], []
            continue
        argv.append(tok)
    yield argv, targets


def _strip_wrappers(argv: list[str]) -> list[str]:
    i = 0
    while i < len(argv) and (argv[i] in _WRAPPERS or _ASSIGNMENT_RE.match(argv[i]) or
                             (argv[i].startswith("-") and i > 0 and argv[i - 1] in _WRAPPERS)):
        i += 1
    return argv[i:]


def _argv_write_targets(argv: list[str]) -> list[str]:
    """The operands *argv* writes, by command shape; empty when the shape is not a write we judge."""
    if not argv:
        return []
    cmd = os.path.basename(argv[0])
    operands = [a for a in argv[1:] if not a.startswith("-")]
    if cmd in _DEST_LAST and len(operands) >= 2:
        return operands[-1:]
    if cmd in _WRITES_OPERANDS:
        return operands
    if cmd == "sed" and any(a in _SED_INPLACE or a.startswith("-i") or a.startswith("--in-place=")
                            for a in argv[1:]):
        return operands
    if cmd == "dd":
        return [a[3:] for a in argv[1:] if a.startswith("of=")]
    return []


def _shell_refusal(command: str, cwd: str, host: bool) -> Optional[str]:
    for argv, targets in _segments(_tokens(command)):
        for target in targets:
            if _names_protected(target, cwd, host):
                return refusal_message(target)
        argv = _strip_wrappers(argv)
        if len(argv) > 1 and argv[0] in ("cd", "pushd"):
            home = _active_home() or ""
            cwd = _expand(argv[1], cwd, home) or cwd
            continue
        for operand in _argv_write_targets(argv):
            if _names_protected(operand, cwd, host):
                return refusal_message(operand)
    return None


# ── Python form ────────────────────────────────────────────────────────────

def _quoted_path_hits(text: str, cwd: str, host: bool) -> Iterable[tuple[str, str, str]]:
    """``(spelling, before, after)`` for every quoted string naming the protected file."""
    for m in re.finditer(r"(?P<q>['\"])(?P<body>[^'\"\n]{1,512})(?P=q)", text):
        body = m.group("body")
        if _names_protected(body, cwd, host):
            yield body, text[max(0, m.start() - _WINDOW):m.start()], text[m.end():m.end() + _WINDOW]


def _python_refusal(text: str, cwd: str, host: bool) -> Optional[str]:
    for spelling, before, after in _quoted_path_hits(text, cwd, host):
        if _OPEN_BEFORE_RE.search(before):
            mode = _WRITE_MODE_AFTER_RE.match(after)
            if mode and any(ch in (mode.group("mode") or mode.group("mode2") or "") for ch in "wax+"):
                return refusal_message(spelling)
            if _DUMP_BEFORE_RE.search(before):
                return refusal_message(spelling)
        if _PATH_BEFORE_RE.search(before) and _PATH_WRITE_AFTER_RE.match(after):
            return refusal_message(spelling)
        if _COPY_DEST_BEFORE_RE.search(before):
            return refusal_message(spelling)
    return None


# ── entry points ───────────────────────────────────────────────────────────

def text_refusal(text: str, *, cwd: str = "", host: bool = True, depth: int = 0) -> Optional[str]:
    """Refusal text when *text* (a shell command or Python source) writes the active profile's
    ``config.yaml`` in one of the recognised forms, else None. *host*: the text runs on THIS host,
    so ``realpath``/``samefile`` may be consulted (mirrors ``_writes_host_filesystem``)."""
    if not text or not protected_config_paths():
        return None
    if "config.yaml" not in text.lower():
        return None  # cheap exit: every recognised spelling names the file by its basename
    reason = _shell_refusal(text, cwd, host) or _python_refusal(text, cwd, host)
    if reason or depth >= _MAX_DEPTH:
        return reason
    for m in _LITERAL_RE.finditer(text):
        body = m.group("body")
        if body and "config.yaml" in body.lower():
            reason = text_refusal(body, cwd=cwd, host=host, depth=depth + 1)
            if reason:
                return reason
    return None


def terminal_block(*, command: str, env_type: str, cwd: str) -> Optional[str]:
    """terminal pre-exec guard: the blocked-result JSON when *command* writes the active config."""
    from tools.terminal_tool_guards import _blocked_json
    reason = _guarded_text_refusal(command, cwd=cwd or "", host=(env_type == "local"))
    return _blocked_json(reason, "blocked") if reason else None


def code_refusal(code: str, *, env_type: str) -> Optional[str]:
    """execute_code guard: refusal text when the cell writes the active config, else None. A relative
    path is not judged here (``cwd=""``): the kernel's cwd is not this process's, and a false refusal
    of ``open("config.yaml", "w")`` in a project directory would block ordinary work."""
    return _guarded_text_refusal(code, cwd="", host=(env_type == "local"))


def _guarded_text_refusal(text: str, *, cwd: str, host: bool) -> Optional[str]:
    """``text_refusal`` that FAILS OPEN: a bug in this text parser must not turn a tool call that
    merely mentions ``config.yaml`` into an error, because this is a rail, not a boundary. One
    warning names the exception type only -- never the command text, which may hold secrets."""
    try:
        return text_refusal(text, cwd=cwd, host=host)
    except Exception as exc:  # noqa: BLE001 - fail open by design
        logger.warning("Hermes config rail skipped: parser raised %s; the command runs unjudged",
                       type(exc).__name__)
        return None
