# Integration test backlog

Everything the #32 review found that is **not** in the harness yet. The harness
is deliberately scoped to tests and CI; items that need a product decision or a
production change are listed here with the smallest test that would prove them
and the change that has to land first.

Use this list when planning work: an item is done when the named test exists,
fails against the old behaviour, and passes against the new one.

## Completed

- **Remove the cross-theme `After=` from the timer template** (#33) — timers no
  longer order themselves after other themes' services, existing units are
  rewritten on the next run, and `test_generated_units_pass_verify` is no
  longer an `xfail`. Tier 2 asserts that timers and services can restart in one
  transaction.
- **Read the rotated log backup** (#34) — `parse_theme_logs()` falls back to
  `kshift.log.1` when the current file has no matching event, prefers the
  current file, and returns `None` for missing logs.
- **Pin the wall-clock DST policy** (#35) — `_select_current_theme` documents
  that comparisons are local wall-clock minutes, with tests for the
  spring-forward gap and the repeated fall-back hour.

## Priority 1 — product decision required

### 1. Support, or explicitly reject, mixed calendar/daytime configs

- **Problem**: `_daily_schedules()` returns `False` when any timed theme uses a
  calendar expression or a mix of calendar and `datetime` entries. That keeps
  the named systemd activation for **all** themes, so the #31 catch-up fix does
  not apply to them. It is a silent, global behaviour switch.
- **Options**: (a) decide per theme — daily themes re-evaluate, calendar themes
  keep their name; (b) evaluate calendar occurrences too via
  `systemd-analyze calendar`; (c) keep the legacy path, log a one-line warning
  at install time, and document it.
- **Test**: the truth table in `tests/test_theme_selection.py` pins the current
  policy; extend it with the chosen behaviour plus an end-to-end Tier 1 case.
- **Done when**: the behaviour is a decision, not a side effect of `all()`.

## Priority 2 — robustness and failure behaviour

### 2. Failure injection

- **Problem**: missing/corrupt templates, an unwritable `XDG_DATA_HOME`, and
  invalid YAML are untested. They likely surface as tracebacks or leave a
  partially written unit set. `system()` return codes are ignored, so
  `daemon-reload`/`enable`/`start` failures are silent.
- **Tests**: make the templates directory read-only, point `XDG_DATA_HOME` at
  a file, write invalid YAML, and assert a non-zero exit with a message and no
  half-written units (write to a temp file and rename, or clean up).
- **Done when**: failures are user-visible and the unit set is either old or
  new, never mixed.

### 3. Command quoting and shell injection

- **Problem**: theme `command` values run through `os.system` (a shell), while
  the generated unit uses `ExecStart=$command`, which systemd parses without a
  shell. The same config therefore behaves differently from a timer and from a
  manual run, and paths with spaces break in units.
- **Tests**: a command path containing a space, a single quote, and a `;`
  should still execute as intended once the call sites agree on an argv list.
- **Done when**: commands are executed the same way in both paths, ideally
  without a shell, and the test proves it.

### 4. Concurrent activations

- **Problem**: two `kshift theme` runs at once are the neighbourhood of the
  original race. Today there is no defined end state; unit writes and log
  rotation can interleave.
- **Test**: start both runs against the same config and assert a single stable
  final theme, a consistent unit set, and no corrupted log entries; then decide
  whether a lock file is needed.
- **Done when**: the expected outcome is documented and enforced.

### 5. Coverage reporting

- **Problem**: no measurement of which branches are exercised, especially in
  `write_systemd()`.
- **Test**: run `pytest --cov=kshift --cov-report=term-missing` in the build
  job (not a gate at first) and use it to find untested branches.
- **Done when**: coverage is visible on PRs and the items above are chosen from
  the gaps rather than from guesswork.

## Priority 3 — suite economics

### 6. Share the shim writer

`tests/conftest.py` and `tests/integration/conftest.py` both write
`plasma-apply-*` shims (~20 duplicated lines). Extract one helper once the
layout settles.

### 7. Reduce mock/Tier 1 overlap

`tests/test_theme_recovery.py` and `tests/integration/test_cli_recovery.py`
assert some of the same wiring. Keep the fast unit tests for logic and leave
subprocess/log/unit rendering to Tier 1, so a failure points at one layer.

### 8. Mark and split slow tests

Tier 2 is ~35 s because the startup service is `OnStartupSec=5`. Add a `slow`
marker, keep it out of the default run, and let a separate job own it. Do not
make it required until it runs on a runner that can actually provide a user
manager (see #9).

### 9. Turn Tier 2 on

Register a self-hosted runner (a Plasma workstation is ideal), set the
repository variable `KSHIFT_SYSTEMD_RUNNER`, and let the nightly job run with
`KSHIFT_REQUIRE_INTEGRATION=1`. Today the job is correctly reported as
`skipping` because GitHub-hosted runners cannot start a private
`systemd --user`; enabling it is the last step to real nightly coverage.

## Adding an item

Copy the shape above: **problem**, **decision/change**, **test**, **done when**.
If an item needs a production change, it does not belong in a tests-only PR;
link the PRs instead.
