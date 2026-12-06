# Spec: controller shutdown that always ends, and the idle CPU spin

Status: draft for the owner's approval. Asked for on 2026-12-06 ("Yes, spec it"). Written against main `c3b821b`.
Work item: `session-audit-2026-12-05`. Nothing is built until the owner approves.

## 1. Problem

Two defects showed up during the controller restart on 2026-12-06 (about 18:10 SAST).

**S. Shutdown never finished.** The old controller (Python pid 85528) was sent SIGINT, then SIGTERM 20 seconds
later, and was still running 15 seconds after that. It had to be killed with SIGKILL. While it lived it held
`fleet.db.lock`, so every new copy launchd started printed "another controller holds ...; exiting" and exited 3.
The fleet had no controller until the kill.

**C. The controller burns a CPU core while idle.** The new controller (Python pid 77302) used 2 min 55 s of CPU in
its first 5 min 43 s, reading 73 to 97% at each check, while its log shows only 49 requests in that time. The old
process showed the same. The load is a background loop, not requests.

## 2. Facts checked

Checked in the code or on the live process:

- `serve()` (`master/controller/controller.py:3017-3031`) runs `uvicorn.Server(uvicorn.Config(app))` with no
  graceful-shutdown timeout. In uvicorn 0.54.0 `timeout_graceful_shutdown` defaults to `None` (`config.py:236`), so
  shutdown waits for open connections with no limit (`server.py:315-318`).
- `handle_exit` (`server.py:351-356`) sets `force_exit` only on a second SIGINT. One SIGINT followed by one SIGTERM,
  which is what was sent, never forces the exit.
- The dashboard's event stream `GET /api/events` (`master/controller/tasks.py:881-897`) loops until the client
  disconnects. It has no shutdown check, so each open dashboard tab keeps one connection open through shutdown. The
  old process had two established connections when it hung.
- `wait_batch` (`controller.py:2400-2409`) and `GET /api/tasks/wait` (`tasks.py:408-435`) long-poll in 30-second
  slices up to their deadline; they hold a connection in the same way.
- The lifespan (`controller.py:566-583`) cancels its background tasks on shutdown but does not await them.
- `disk_guard.single_instance` (`disk_guard.py:29-41`) takes a non-blocking lock on `<db>.lock` and exits 3 at once
  when it is held. The lock is held for the life of the process.
- The launchd plist runs `/bin/bash -c '... exec uv run --script controller.py'`. launchd tracks `uv`; Python is its
  child. The hung Python had parent pid 1, so it had been orphaned while launchd kept starting new copies. The plist
  has `KeepAlive` and no `ExitTimeOut`.
- A 5-second `sample` of pid 77302 shows the main thread busy in Python dict and set operations, with `pread`,
  `open`, `close`, `unlink`, some `fork` and a little sqlite underneath.
- Background loops and their intervals: `leader.loop` 3 s, `tasks.poll_loop` 3 s (`FLEET_TASK_POLL_SECONDS`),
  `live.sweep_loop` 5 s, `handoff.resume_loop` 30 s, `loop()`, `pipeline_loop` and `batch_loop` 30 s,
  `disk_guard.loop` 60 s, `evaluations.worker` 0.2 s, `retention_loop` daily.
- `store.db()` (`store.py:176-178`) opens a new sqlite connection on every call.

Unverified:

- Which loop causes defect C. A guess that fits the sample: the 3-second loops do work over every task row (about
  2,650) and open a fresh connection to a 42 MB database for each read. The builder must measure before changing
  anything.
- How `uv` exited while its Python child lived (which is what orphaned it).
- Whether anything besides open connections would have kept the process alive (a lifespan step or a thread join).
  The builder reproduces the hang first.

## 3. Changes

Files: `master/controller/controller.py`, `master/controller/tasks.py` (or the `task_*` module that now holds the
events route), `master/controller/events.py`, `master/controller/disk_guard.py`, the loop that part C finds, one
new test file per part, and `master/setup.sh` only for the plist template in S5. Not `budget.py`, not
`nodes/runner.py`, not the MCP server.

### Part S: shutdown

**S1. Bounded graceful shutdown.** `serve()` passes `timeout_graceful_shutdown` (10 seconds, env
`FLEET_SHUTDOWN_SECONDS`). After it, uvicorn cancels what is left.

**S2. Streams and long-polls end on shutdown.** One process-wide shutdown flag is set when the lifespan starts to
exit (or on the first signal, whichever the builder can prove fires first). `events.changed` returns at once when
it is set. The `/api/events` generator ends, and every long-poll handler returns its normal "no change" answer.
Clients already retry: the stream sends `retry: 3000`, and `wait_tasks` re-polls.

**S3. Background tasks are awaited.** After cancelling, the lifespan awaits the tasks with a 5-second limit and
logs the name of any that did not stop.

**S4. A hard deadline.** If the process is still alive 20 seconds after the first SIGTERM or SIGINT, it logs
`shutdown deadline passed; forcing exit` with the names of the tasks and the count of connections still open, then
calls `os._exit(1)`. A second SIGTERM forces the exit at once, the same as a second SIGINT. sqlite in WAL mode is
safe against a process exit; the builder confirms no other state is written outside the database at exit.

**S5. launchd tracks the server, and waits long enough.** In the plist template: keep the `exec` chain so one
process is tracked, and set `ExitTimeOut` to 30 so launchd's own SIGKILL comes after S4's deadline. The builder
finds out from the `uv` source or docs whether `uv run` replaces itself with Python or stays as a parent that
forwards signals, and states it in the report; if `uv` stays as a parent, the plist starts the environment's Python
directly. The task changes only the template in the repo (`master/setup.sh`, which builds the plist). That file has
uncommitted owner edits in the main checkout on 2026-12-06: the owner commits or drops them before the S merge, or
S5 is left out of the build and done later. Installing the plist on this Mac is the owner's step.

**S6. Start-up waits for a dying controller.** `single_instance` retries the lock for up to 25 seconds (once a
second) before it exits 3, and logs `waiting for the previous controller to exit` once. A restart then needs one
launchd start, not a string of failed ones.

### Part C: idle CPU

**C1. Measure first.** Each background loop records how long each pass takes and how many passes it has run. The
totals are logged once a minute as one line (`loops: leader 20 passes 41.2s, poll 20 passes 3.1s, ...`) and
returned by a read-only route, `GET /api/loops` (the controller has no health route today). This stays in the
  product.

**C2. Find and fix the cause.** Using C1 on a copy of the live database's shape (a fixture with about 2,700 tasks,
most of them finished; never the owner's `fleet.db`), the builder names the loop and the code path, reports it, and
fixes that path only. Likely shapes of the fix: skip finished tasks in the query instead of in Python, reuse one
connection per pass, cache a value that is recomputed for every task. No interval is raised to hide the cost unless
the report shows the work itself cannot be made cheaper.

**C3. A guard against regressions.** A pass of any loop that takes longer than its own interval is logged as
`slow loop: <name> took <n>s`, at most once a minute per loop.

## 4. Acceptance tests

Part S (`tests/test_controller_shutdown.py`, controller started as a subprocess on a temporary database and free
ports):

1. With one `/api/events` stream open and one long-poll waiting, SIGTERM makes the process exit within 12 seconds
   with exit code 0. The stream ends cleanly and the long-poll gets a normal answer.
2. With a background task patched to ignore cancellation, SIGTERM makes the process exit within 22 seconds, and
   the log holds the `shutdown deadline passed` line naming that task.
3. SIGINT followed by SIGTERM exits at once on the second signal.
4. A second controller started on the same database while the first is shutting down waits, takes the lock when
   the first exits, and answers `GET /api/loops`. With the first one not shutting down, the second exits 3 after about
   25 seconds.
5. After every case the lock file is free and the database opens with `PRAGMA integrity_check` returning `ok`.
6. The plist template has `ExitTimeOut` 30 and a single exec chain (text check only; nothing is installed).

Part C (`tests/test_controller_idle_cpu.py`):

7. With the 2,700-task fixture and no requests, the controller process uses less than 10% of one core averaged
   over 60 seconds after a 30-second warm-up. The same test run against `c3b821b` fails (the builder shows this
   once, as proof that the fixture reproduces the defect).
8. `GET /api/loops` returns a pass count and total seconds for every background loop.
9. A loop patched to take longer than its interval produces one `slow loop` line per minute, not one per pass.

Both files run one file per process, as the gate does. The existing suite stays green.

After the merge and the owner's install, one live check: restart the controller with `launchctl kickstart -k` while
a dashboard tab is open. Expected: one start, no "another controller holds" line, back within 30 seconds, and CPU
under 10% five minutes later.

## 5. Pipeline

- Two build tasks, one per part, in parallel (different files apart from `controller.py`'s lifespan; part C goes
  second at merge time and rebases). Tests first in each task. Gate `fleet-gate`.
- Builder: Sonnet, or Opus if Sonnet is not available. Not DeepSeek: neither part is bounded, and both start with
  a diagnosis.
- Review: one reviewer per part, not the builder's model. Part S changes signal handling and process exit, so its
  review asks for proof of S4 and S5 from the uvicorn and `uv` sources.
- No fleet task installs a plist, restarts launchd services or touches the owner's `fleet.db`.

## 6. Open questions for the owner

1. Deadlines: 10 s graceful, 20 s hard, 30 s launchd, 25 s start-up wait. Change any?
2. S4 uses `os._exit` as the last resort. Accept, or prefer leaving the final kill to launchd only?
3. S5 touches `master/setup.sh`, which holds your uncommitted edits: commit them first, or leave S5 out?
4. S5 may replace `uv run` in the plist with the environment's Python. Accept if the builder shows `uv` stays as a
   parent?
5. Part C's target of under 10% of one core when idle: right level?

## 7. Not in this spec

A change of web server, moving loops out of the controller process, the dashboard, `budget.py`, `nodes/runner.py`.
