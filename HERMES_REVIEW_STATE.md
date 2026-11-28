# Hermes code review — outcome record

**Date:** 2026-08-01 · **Reviewed revision:** `b5f8996cc` · **Fixes landed on:** `15cb86eba`
**Result:** 4 fixes merged to `main` and pushed to `fork` (`github.com/powriej/hermes-agent`)
at `4a917bd71`. Upstream `origin` (NousResearch) untouched.

---

## 1. What was found and what happened to it

A read-only review of `b5f8996cc` produced 18 findings. Partway through, a `hermes update`
moved the checkout to `15cb86eba` — **8,858 commits** of upstream change. Rather than port
stale line anchors into a much-changed codebase, every finding was **re-derived against the new
HEAD**. Most had been fixed upstream in the interim; the ones that survived were fixed here.

### Fixed in this repo (4 commits, merged + pushed)

| Commit | Severity | Fix |
|---|---|---|
| `f95a9c65f` | **P1** | sudo password no longer handed to a shell that won't read it |
| `7822b7c7b` | **P2** | cron policy no longer judges live gateway users |
| `7f79c8055` | P3 | `--include-integration` actually selects integration tests |
| `4a917bd71` | P3 | CI durations merge no longer discards five of six slices |

**P1 — `tools/terminal_tool.py`.** `sudo_stdin` is piped to the top-level shell, not to sudo.
`sudo -S` consumes one line only when it actually prompts; when it doesn't, the line falls
through and the operator's password comes back as command output — into model context,
transcripts, and logs. `SUDO_PASSWORD` is deliberately scrubbed from the child environment
(`environments/local.py`), so this handed it back through a different door. Two gaps closed:
the `_sudo_nopasswd_works()` probe was gated on `not has_configured_password` — skipped in
exactly the leaking case — and `sudo -n`/`--non-interactive` (which no host probe can detect,
being a property of the command) now withholds the password. **This host has passwordless sudo
and was therefore the vulnerable configuration**; `sudo -n true; cat` returned the password
verbatim before the fix and returns nothing now.

**P2 — `tools/approval.py`.** `HERMES_CRON_SESSION` is process-wide and never cleared, and the
gateway runs the cron ticker in its own process. `check_execute_code_guard` computed
`is_gateway`/`is_ask` and then checked the cron marker unconditionally, so after any cron job
a live user's `execute_code` took the cron branch: BLOCKED with a "no user present" message
under the default mode, or **silently approved with no prompt** under `cron_mode: approve`.
Now gated on `not is_gateway and not is_ask`. Real standalone cron is unchanged.

### Fixed upstream before we got there (no action needed)

| Finding | Evidence at `15cb86eba` |
|---|---|
| HCR-003 job-store lost updates | `cron/jobs.py:104` — `RLock` **plus** cross-process `flock` on `.jobs.lock` (#60703); all three mutators take it. Exactly the layering the proposal specified. |
| HCR-005 compression drops a turn's transcript | `conversation_compression.py:1845-1850` now skips session rotation entirely on an aborted/no-op compression, so nothing zeroes the flush cursor. |
| HCR-006 test runner picks an unusable venv | `scripts/run_tests.sh` probes `import pytest` and skips venvs lacking it. |
| HCR-007 stale testing documentation | `_isolate_plugin`, `isolate_timeout`, `--no-isolate`, and the xdist claims are all gone from `AGENTS.md`; bare pytest flags now work without `--`. Verified by running the documented forms. |
| HCR-011 skill PRs unvalidated pre-merge | `scripts/ci/classify_changes.py:42` — the site lane is now `("website/", "skills/", "optional-skills/")`. |

### Obsolete by design change

- **HCR-004** (profile cron leaking `HERMES_HOME`) and the **uncommitted WIP** in `stash@{0}`:
  upstream redesigned cron to be per-profile (`cron/scheduler.py:574-578`, #4707). Per-job
  profile switching is gone and `_job_profile_context` no longer exists.
- **HCR-009** (untrusted-result fence): the `startswith` fail-open guard no longer exists in
  that form. Needs fresh derivation if still wanted — not a port.

### The remaining five — re-derived and fixed (2026-08-01)

All five were re-derived at `15cb86eba`; all five still existed. Four are fixed:

| Commit | Finding | Fix |
|---|---|---|
| `29e0b25fb` | HCR-013 | Browser reaper skips socket dirs this uid doesn't own (and symlinks). Upstream had already added `_verify_reapable_browser_daemon` ("is this PID a browser daemon"); this adds "is this directory even ours", which that cannot answer. |
| `56a68c0af` | HCR-014 | Iteration-summary request flagged `_iteration_summary_request` so it never reaches the durable transcript. |
| `26c544096` | HCR-016 | Steer scan bounded at `current_turn_user_idx`, so it can no longer rewrite a previous turn's tool result or invalidate the cache prefix. |
| `c36d87bd6` | HCR-012 | MCP refuses to record a stdio child's pgid when it equals `os.getpgid(0)`. Upstream's `_filter_mcp_children` is a denylist; this makes the "killpg signals Hermes itself" case structurally impossible instead of dependent on that list staying complete. |

**HCR-010 (token accounting on truncated responses) — NOT FIXED, deliberately.**

The defect is real and re-confirmed: the three `finish_reason == "length"` exits
(`agent/conversation_loop.py:2961`, `:3032`, `:3083`) all precede the only site that
increments session token counters (`:3241-3250`), so truncated responses — typically the
largest completions, since they hit the output cap — contribute nothing to totals, cost
estimates, or the session DB.

It is not fixed because the minimal correct fix is not small. `canonical_usage` is not
normalized until `:3148`, *after* the length branch, so the accounting cannot simply be
hoisted — normalization has to move with it, inside the hottest path of a ~7,000-line
function, touching streaming and provider-fallback interactions that this review explicitly
never assessed (see "not assessed" in the coverage notes). The payoff is analytics accuracy:
no data loss, no correctness impact, no security impact. That risk/benefit does not justify
an under-validated refactor of the core loop.

**For whoever picks it up:** either hoist normalization + accounting above `:2823`, or
extract the accounting into a helper and call it at each of the three exits. Either way it
needs streaming and provider-fallback coverage that does not exist today, and a test
asserting the same response is not counted twice across the continuation retry.

---

## 2. Validation

- Full suite on the merged tree: **23,740 passed, 12 failed** (+3 vs 23,737 pre-fix — the new
  regression tests). **All 12 failures are pre-existing**: 11 reproduce on a pristine clone of
  `15cb86eba`; membership varies between `test_pin_peer_name` and `test_tui_gateway_server`,
  both of which pass in isolation on *both* trees — load-dependent flakes under 16-way
  parallelism.
- `tests/tools/` 5,181 passed · approvals + cron 509 passed · `ruff` clean on every changed file.
- 9 behavioral regression tests added. The runner test was **verified to fail with the fix
  reverted** — an earlier version passed for the wrong reason, because a probe under `tmp_path`
  makes pytest resolve rootdir to the temp tree so the repo's `addopts` never applied.
- Two pre-existing sudo tests were made hermetic; they silently depended on the developer's own
  sudoers config.

### Test environment
`pytest-asyncio==1.3.0` and `pytest-timeout==2.4.0` — declared at `pyproject.toml` dev pins but
absent — were installed into `venv/` with `uv` (the venv has no `pip`). `venv/` is gitignored.
This unblocked ~2,447 previously-unrunnable async tests and removed the need for an `addopts`
override, giving true CI parity.

---

## 3. Your stashed work

`stash@{0}` (`hermes-update-autostash-20260801-105036`) holds three files: your cross-profile
cron delivery WIP plus two agent edits from the interrupted implementation run. A plain-text
backup lives outside the repo.

**It was deliberately never popped.** The WIP calls `_job_profile_context`, which no longer
exists at this HEAD — popping would produce code referencing an undefined symbol. It also had a
latent crash: `job.get("profile", "").strip()` raises `AttributeError` because `create_job`
stores `"profile": None` explicitly (`cron/jobs.py:705`), and `tick()` swallows it as a delivery
error — every profile-less delivering cron job would have stopped delivering.

**Recommendation: drop it.** Upstream's per-profile cron design solves the problem it was
written for. Kept anyway, because recommending and destroying are different things.

---

## 4. Operational notes

- **A `hermes update` mid-session is disruptive**: it autostashes tracked work, moves HEAD, and
  removed the untracked review artifacts that existed at the time. There is no config knob —
  the banner check is passive and `hermes update` is an explicit command — so the mitigation is
  simply not to run it during long agent sessions.
- **This file is untracked on purpose**, to keep session-specific notes out of a history that
  tracks upstream. It is backed up outside the repo, because the last update deleted exactly
  this kind of file. Commit it if you'd rather it survive in the fork.
- **Upstream moves fast** — `origin/main` was already past `15cb86eba` at push time.

## 5. Upstream PR — DEFERRED (operator decision, 2026-08-01)

The P1 (sudo password) and P2 (cron approval) fixes live **only in this fork**. Both defects
still exist in `NousResearch/hermes-agent`; upstreaming them was considered and **deferred**.

Not an oversight — recorded so it is not re-raised as an open action. Standing facts for
whenever it is revisited:

- This fork is protected; the exposure is to other Hermes operators, not to this machine.
- The P1 is the one with reach beyond a single user: on any host with passwordless sudo or a
  warm sudo timestamp, a configured `SUDO_PASSWORD` is echoed into command output, and from
  there into model context, transcripts, and logs. No malicious model is required.
- Both fixes are self-contained, carry regression tests, and rebase cleanly in principle —
  though upstream moves fast enough (`origin/main` was already past `15cb86eba` at push time)
  that they will need re-verification against whatever HEAD is current at PR time.
- SECURITY.md §3.1 classes the sudo issue as in-scope credential exfiltration ("via a mechanism
  that should have prevented it"), so it would go through the private security channel rather
  than a plain PR. The cron approval issue is a functional/trust-model defect, not a §3.1
  vulnerability, and belongs in a normal PR.

---

## 6. Re-derivation onto `1212a7f18c` (2026-10-06)

The carry was rebuilt as `carry/hermes-local-20261006` on upstream `1212a7f18c`, which is
14 commits short of `origin/main` @ `65bc6727b4` ON PURPOSE: the next two upstream commits
(`68dd992769`, `911da42e9e`) delete the bundled tirith pre-exec scanner, and config v50 drops
`security.tirith_*`. The johnny5 profile pins its own tirith binary with
`tirith_fail_open: false` as a fail-closed safeguard. At `68dd992769` alone that profile would
block every terminal command (scanner un-importable, fail-closed); from `911da42e9e` on it
would run with no scanner at all. Advancing past `1212a7f18c` is an operator decision: carry a
revert of both commits, or accept the loss of the scanner. The fixes were first re-derived on
`65bc6727b4` and then rebased here without conflict. Every previously carried fix was
re-derived against current code, not ported by line anchor.

| Original | Finding | Outcome |
|---|---|---|
| `d057999212` | `--include-integration` selects nothing | carried (clean cherry-pick) |
| `fb48247711` | browser reaper touches foreign socket dirs | carried (clean cherry-pick) |
| `f95a9c65f0` | sudo password handed to a shell that won't read it (P1) | **carried, re-implemented** in `tools/terminal_tool_sudo.py` (`_sudo_never_prompts`) |
| `aa9b129cb7` | no ticker heartbeat from one-shot `cron tick` | **carried, re-implemented**; no heartbeat on `CronTickYielded` |
| `905b266731` | `cron status` calls an externally ticked profile dead | **carried, new mechanism**: `cron/ticker_external` marker, `record_external_tick`, `_external_ticker_is_live` |
| `f5a61db54f` | usage audit records requested, not served, model | **carried, re-implemented** (`_served_model_fields`) |
| `26c544096` | steer injected into a previous turn (HCR-016) | **carried, re-implemented** (`_steer_scan_floor` in `agent/turn_iteration_prep.py`) |
| `7822b7c7b5` | cron policy judges live gateway users (P2) | fixed upstream (per-job ContextVar, `_CronRunScope`); regression test added |
| `56a68c0af` | iteration-summary request left as unanswered tail (HCR-014) | harmful outcome fixed upstream (`_close_transcript_tail`); the row is still persisted; test added |
| `da6e3a6ab3` | failed heartbeat write masquerades as failed tick | fixed upstream (`_write_marker` swallows) ; guard test rides with the heartbeat commit |
| `c9849458cc` | gateway PIDs attributed to the wrong profile | fixed upstream (#98790) |
| `c36d87bd6` | MCP may killpg its own group (HCR-012) | fixed upstream at every use site; own pgid is still recorded |
| `3019c111f9` | opencode-go 1h cache TTL clamped | fixed upstream (`MEASURED_1H_PROVIDERS`), patch-id equivalent |
| `4a917bd71e` | CI durations merge drops slices | obsolete (workflow redesigned) |

Known limits of the sudo fix (shared-stdin design, not closed): compound `sudo a; sudo b; cat`
on a prompting host, a command that starves sudo of stdin, and sudoers that grant NOPASSWD to
the target but not to `true`. It is a guard against accident, not containment.

## 7. After the unpin (2026-10-06 19:01) — §6 no longer describes the install

§6 is history. The pin at `1212a7f18c` ended the same evening: the install moved to
`carry/hermes-local-next`, the same carried commits on upstream `ee8dd6c886`
(`~/infra/scripts/hermes-unpin-cutover.sh`; reflog `HEAD@{2026-10-06 19:01:00}`). Both
scanner-deletion commits (`68dd992769`, `911da42e9e`) are ancestors of that base, so there is no
in-core tirith scanner on the execution path. Its replacement is a `pre_tool_call` shell hook,
`~/.hermes/tirith-hook/tirith_guard.py`, configured per profile. As measured 2026-10-10 it runs
with `--on-error block` for johnny5 and `--on-error allow` — fail-open — for the other seven
profiles and the root config.

Carried since §6:

| Commit | Finding | Outcome |
|---|---|---|
| `3107530a5d` | A standalone gateway fires every profile's cron jobs but drained only its own delivery queue; other profiles' output stayed pending while the run was recorded delivered | **carried**: opt-in `cron.drain_profile_queues` in the launch profile's config (`gateway/run.py`). Background: `~/infra/docs/reports/infra-agent-review-20261006/REVIEW.md` §11 |
| this commit's parent | Langfuse plugin released the root span's context from a different contextvars Context: two `Failed to detach context` ERROR tracebacks per trace, 304 of 326 ERROR records fleet-wide over 2026-10-08..10. Exported span data was not affected | **carried**: context entered and released in the same call (`plugins/observability/langfuse/__init__.py`). Background: `~/infra/docs/reports/admin-agent-review-20261010/HANDOFF.md` |

Run the suite from a clone outside `~/.hermes`, not from a worktree of the install: in a
worktree, `tests/home_io_guard.py` rejects the gitdir under `~/.hermes/hermes-agent/.git` and
four `TestSystemPromptCrossesHookBoundary` tests fail for that reason alone.

## 8. Re-derivation onto `8fc0374447` (tag v0.23.4, 2026-11-27) — branch `carry/hermes-local-next-v0.23.4`

Built in a shared clone outside `~/.hermes` (plan12 `hermes-update-plan.md` U2, package
`hermes-update-u2-20261127`); nothing here was installed, pushed or run against the live tree.
Base `ee8dd6c886` -> `8fc0374447` is 26,183 upstream commits. 15 of the 17 carries picked
(`git cherry-pick -x`); 7 needed a hand resolution, each re-derived against the v0.23.4 code
and pinned by its own test failing with the fix reverted and passing with it.

| # | was | now | resolution |
|---|---|---|---|
| 1-3 | `c063100a17` `96341cbac6` `66a69b599f` | `3595bd28fc` `ab7eb3db08` `5f50ff3f50` | docs, clean |
| 4 | `cec8278065` | `f6cb5724b2` | discovery moved into `_select_files()`; marker override placed there. `addopts` now also excludes `live`, so the expression is `(integration or not integration) and not live` |
| 5 | `e8115ae0a3` | **dropped** | `tools/browser_tool_lifecycle.py` deleted upstream by `68500d9ff9` |
| 6 | `afbeef0319` | `8ffd3c8e78` | upstream added `askpass=` (SUDO_ASKPASS mode) as the rewriter's second argument; `sudo_ends` is keyword-only now, the `-n` gate and the always-probe rule sit ahead of the untouched askpass branch |
| 7 | `3af78e21a1` | `346a0c7754` | clean |
| 8 | `0efbb94cce` | `668efafd6d` | `tick(verbose=True, headless=True)` kept, heartbeat `finally` re-applied |
| 9 | `32dd78dcb1` | `101fe3602d` | add/add only: store-health helpers and `cron/occurrences.py` landed next to the insertion points |
| 10 | `41fd7b8063` | `4d7ab287c6` | `_construct_cron_agent(..., persistence=_session_db)` kept, `requested_model=jc.model` added |
| 11 | `4539413996` + `d648e0e81d` | `7506a67837` | typing import union; the test could not build its agent (`SessionDB(db_path=)` is refused at v0.23.4) and was adapted to `open_persistence(profile_scope(home=...))` in the follow-up commit |
| 12 | `e7de076bac` | `f6dfec3d9f` | clean, 2 passed unchanged |
| 13 | `44474d1efa` | `52407eff13` | docs, clean |
| 14 | `3107530a5d` | `51cb32900e` | clean despite 138 upstream commits on `gateway/run.py`; 11 passed |
| 15 | `ded6f03a7b` | **dropped** | core Langfuse plugin removed by `cdf5732af6` (now `plugin-catalog/langfuse.yaml`); whether the catalog plugin has the fix is unknown until the post-install 24 h check for `Failed to detach context` |
| 16 | `8495ff4ce0` | `<this commit's parent>` | docs, clean |
| 17 | `5eb413bfc1` | `9097c01d6f` | adjacent-definition conflict; `Path` annotation spelled unquoted like upstream |

Carry 18 (plan §1.4 row 18, request `r-20261127T041251Z-research-94-other`) is authored on top of
this branch as `carry18/config-write-guard`: `tools/hermes_config_rail.py` adds the file tools'
"Refusing to write to Hermes config file" refusal to `terminal` (`_pre_exec_block`) and
`execute_code`, suffixed `(terminal rail)`, for the recognised write spellings of the ACTIVE
profile's `config.yaml` (probe session 20261126_212713_766123 rewrote it with `python3 -c` after a
refused `patch`). It is a rail, not a boundary: it matches text, and the module docstring lists
what it does not catch. Test: `tests/tools/test_hermes_config_rail.py`. Verifier sentinels for a
carry-verify row: `hermes_config_rail` in `tools/terminal_tool.py` and `tools/code_execution_tool.py`. Tests ran with the install's own test environment
interpreter (read-only, `PYTHONDONTWRITEBYTECODE=1`, fake `HOME`) on the plan's minimum set
`tests/tools tests/cron tests/gateway tests/hermes_cli tests/agent`, pristine first, then this
branch; the result lines are in the package `REPORT.md`.

### 8.1 Carries 18b and 18c (2026-11-27/28)

- **18b** `fd760ccca7` makes the carry-18 rail fail OPEN on a parser exception. A rail that raised would block every
  terminal and execute_code call. The verifier row is unchanged: `hermes_config_rail` stays in both wired files.
- **18c** `aacb9e5216` (option B) keeps carry 6's no-stray-password-line rule on top of upstream's askpass delivery
  (`aa3155aa0a`, `0a5c7ea5c3`, `de5f9fe23f`). **No code path changes**: with docstrings ignored, `tools/terminal_tool_sudo.py`
  has the same AST as `fd760ccca7`. The NOPASSWD probe already runs before the askpass branch whenever a password line
  could be piped. When askpass setup fails at run time, the prologue leaves the lines on stdin for `-S`, and a sudo that
  will not prompt reads none. The rehearsal (U3) found 16 failing upstream askpass tests at the tip. 13 reached the
  host's real sudo through the probe while calling a fake sudo; they now pin the probe in setup. 3 assert behaviour this
  carry changes on purpose. New test: `test_live_askpass_setup_failure_on_non_prompting_backend_delivers_no_password_line`.
  It fails on option A (`f0cc61969c`, probe skipped on the askpass path, not used) and on pristine v0.23.4.
- **Accepted behaviour change** (admin read, 2026-11-28): with `sudo -n` anywhere in the command, no password line is
  sent. So in `sudo -n a; sudo b`, `sudo b` no longer authenticates from a configured or cached password; it fails
  "a password is required" where upstream authenticated it. This is the pre-rebase carry's `_sudo_never_prompts` rule.
- **Still open**: the Modal, Daytona and Vercel SDK backends never run the NOPASSWD probe. The probe asks bare `sudo`
  on the backend PATH, not the command's own sudo word. A second sudo reusing a fresh timestamp in the stdin form still
  leaves a line, and upstream's test asserts that.

### 8.2 Carry 19 (2026-11-28): gateway spawn guard, client runtime, headless agent jobs
- Found 2026-11-28 by research: at v0.23.4 a headless `cron tick` holds every agent job unless a ready gateway serves the
  home (cron/scheduler_gateway_gate.py). Client entry points (chat, TUI, cron/kanban/ACP clients) spawn a gateway with
  adapters and cron, the root multiplexer for a named profile, start an installed service, or replace an older-version
  gateway. On this host research, offroad and default share infra's Telegram token.
- Carry 19 (e9a9f6aad7 cff74c0c2c 445de801ac 40ef90267e ): `gateway.client_may_start` (default false). A client attaches to a ready owner. It refuses to start
  an enabled stopped service (CLIENT_START_REFUSED) or to replace an older owner (CLIENT_REPLACE_REFUSED). Otherwise it
  spawns `gateway run --quiet --idle-exit --client-runtime` for exactly that home: no adapter (in code), no cron
  ticker or housekeeping, single profile, no root-config write, idle exit 30 s, socket dir removed, never the host owner,
  never relaunched by update or recovery. A masked unit counts as no startable service. `cron.headless_agent_jobs: true`
  lets a headless tick run agent jobs through it. Opted in: fantasy-football, research, offroad.
- Read by admin's supervisor session and by an independent adversarial review (S1-S7). Sandbox-proven both ways under
  bwrap --unshare-net (package hermes-update-carry19-20261128).
