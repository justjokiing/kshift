# Integration test backlog

Everything the #32 review found that is **not** in the harness yet. The harness
is deliberately scoped to tests and CI; items that need a product decision or a
production change are listed here with the smallest test that would prove them
and the change that has to land first.

Use this list when planning work: an item is done when the named test exists,
fails against the old behaviour, and passes against the new one.

## Completed

- **Remove the cross-theme `After=` from the timer template** — timers no longer
  order themselves after other themes' services, existing units are rewritten
  on the next run, and `test_generated_units_pass_verify` is no longer an
  `xfail`. Tier 2 asserts that timers and services can restart in one
  transaction.

## Priority 1 — product decisions required

### 1. Decide what the log parser does after rotation

- **Problem**: `parse_theme_logs()` reads only the current `kshift.log`. The
  rotating handler keeps one backup, so an event that rotated into
  `kshift.log.1` between the timer catch-up and the recheck is invisible and
  the selector silently loses the "last applied" hint. Rotation is also not
  safe with several kshift processes writing at once.
- **Decision**: either read `kshift.log.1` as a fallback when the current file
  has no matching event, or replace the log-as-state with a small atomic state
  file (`last-theme` written via a temp file and rename). The latter also fixes
  the multi-process rotation hazard; the former is a smaller change.
- **Test**: rotate with a small `RotatingFileHandler`, write only the backup,
  and assert the chosen behaviour. Add a truncated-final-line case either way.
- **Done when**: the behaviour is explicit and tested, not accidental.

### 2. Pick a DST policy for the selector

- **Problem**: `_select_current_theme` compares wall-clock minutes for "today"
  and "yesterday". A DST transition moves real elapsed time by an hour, so the
  previous day's occurrence can look an hour early or late. systemd handles the
  nonexistent/repeated hour for `OnCalendar`, but the selector is naive.
- **Decision**: wall-clock is almost certainly right for theme switching
  ("20:00 means evening"), so this is mostly a documented policy plus tests.
  If real elapsed time is intended instead, compare `zoneinfo`-aware datetimes.
- **Test**: pass an explicit `reference_time` across a spring-forward and a
  fall-back boundary (the selector already accepts one) and assert the chosen
  behaviour. No `libfaketime` needed.
- **Done when**: the policy is in the docstring and covered by two tests.

### 3. Support, or explicitly reject, mixed calendar/daytime configs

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

### 4. Failure injection

- **Problem**: missing/corrupt templates, an unwritable `XDG_DATA_HOME`, and
  invalid YAML are untested. They likely surface as tracebacks or leave a
  partially written unit set. `system()` return codes are ignored, so
  `daemon-reload`/`enable`/`start` failures are silent.
- **Tests**: make the templates directory read-only, point `XDG_DATA_HOME` at
  a file, write invalid YAML, and assert a non-zero exit with a message and no
  half-written units (write to a temp file and rename, or clean up).
- **Done when**: failures are user-visible and the unit set is either old or
  new, never mixed.

### 5. Command quoting and shell injection

- **Problem**: theme `command` values run through `os.system` (a shell), while
  the generated unit uses `ExecStart=$command`, which systemd parses without a
  shell. The same config therefore behaves differently from a timer and from a
  manual run, and paths with spaces break in units.
- **Tests**: a command path containing a space, a single quote, and a `;`
  should still execute as intended once the call sites agree on an argv list.
- **Done when**: commands are executed the same way in both paths, ideally
  without a shell, and the test proves it.

### 6. Concurrent activations

- **Problem**: two `kshift theme` runs at once are the neighbourhood of the
  original race. Today there is no defined end state; unit writes and log
  rotation can interleave.
- **Test**: start both runs against the same config and assert a single stable
  final theme, a consistent unit set, and no corrupted log entries; then decide
  whether a lock file is needed.
- **Done when**: the expected outcome is documented and enforced.

### 7. Coverage reporting

- **Problem**: no measurement of which branches are exercised, especially in
  `write_systemd()`.
- **Test**: run `pytest --cov=kshift --cov-report=term-missing` in the build
  job (not a gate at first) and use it to find untested branches.
- **Done when**: coverage is visible on PRs and the items above are chosen from
  the gaps rather than from guesswork.

## Priority 3 — suite economics

### 8. Share the shim writer

`tests/conftest.py` and `tests/integration/conftest.py` both write
`plasma-apply-*` shims (~20 duplicated lines). Extract one helper once the
layout settles.

### 9. Reduce mock/Tier 1 overlap

`tests/test_theme_recovery.py` and `tests/integration/test_cli_recovery.py`
assert some of the same wiring. Keep the fast unit tests for logic and leave
subprocess/log/unit rendering to Tier 1, so a failure points at one layer.

### 10. Mark and split slow tests

Tier 2 is ~35 s because the startup service is `OnStartupSec=5`. Add a `slow`
marker, keep it out of the default run, and let a separate job own it. Do not
make it required until it runs on a runner that can actually provide a user
manager (see #11).

### 11. Turn Tier 2 on

Register a self-hosted runner (a Plasma workstation is ideal), set the
repository variable `KSHIFT_SYSTEMD_RUNNER`, and let the nightly job run with
`KSHIFT_REQUIRE_INTEGRATION=1`. Today the job is correctly reported as
`skipping` because GitHub-hosted runners cannot start a private
`systemd --user`; enabling it is the last step to real nightly coverage.

## Adding an item

Copy the shape above: **problem**, **decision/change**, **test**, **done when**.
If an item needs a production change, it does not belong in a tests-only PR;
link the PRs instead.
