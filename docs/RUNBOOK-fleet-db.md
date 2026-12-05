# Runbook: copy, back up and recover the controller database

The controller database is `master/controller/fleet.db` in the ai-fleet checkout (`store.py:7`; the `FLEET_DB`
environment variable can move it). All commands below run on the master node from `~/ai-fleet`. The controller
opens the database in WAL mode with a 10 s busy timeout (`store.py:168,173`), so `fleet.db`, `fleet.db-wal` and
`fleet.db-shm` are one unit. These commands are written from the repo; this document does not run them.

Set these once per shell:

```bash
cd ~/ai-fleet
DB=master/controller/fleet.db
DATE=$(date +%F)
```

Verified in this checkout on 2026-12-06: the launchd label, the DB path, WAL mode, the API endpoint, and the
`tasks`, `events` and `plan_items` tables. UNVERIFIED: the cause of the 2026-12-05 damage (step 9), and whether the
installed plist on a given machine matches `master/setup.sh`; check with `launchctl list | grep ai-fleet`.

## 1. When to use this runbook

Use it when any of these is true:

- The controller log (`~/Library/Logs/ai-fleet-controller.log`) or a command prints
  `database disk image is malformed`.
- A command prints `disk I/O error` against the database.
- `PRAGMA integrity_check;` does not return exactly `ok`.
- You are about to move, copy, restore or replace `fleet.db` by hand for any other reason.

## 2. Stop the controller

The launchd label is `local.ai-fleet.controller` (`master/setup.sh:179,183`; `docs/HANDOVER.md:206`). Stop it and
confirm the process is gone before touching any file:

```bash
launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/local.ai-fleet.controller.plist
pgrep -fl 'controller.py'
```

`pgrep` must print nothing. `bootout` returns before the job is fully gone, so if a line remains, wait a few
seconds and run `pgrep -fl 'controller.py'` again. Do not continue while a process is listed. If the line is a
shell that mentions `controller.py` but is not `uv run --script .../controller.py`, check it with
`ps -p <pid> -o command=` before treating it as the controller.

Do not copy, rename, delete or replace the database while the controller is running.

## 3. Copy or back up the database

Method A is only for a stopped controller; Method B may also run while the controller is serving.

**Method A: copy the three files together.** This is only safe when the controller is stopped. A copy of `fleet.db`
alone can miss committed transactions still in the WAL, and pairing a copied `fleet.db` with the wrong `-wal` can
corrupt the copy (https://sqlite.org/howtocorrupt.html).

```bash
DEST=~/fleet-db-backup-$DATE
mkdir -p "$DEST"
for f in "$DB" "$DB-wal" "$DB-shm"; do [ -e "$f" ] && cp "$f" "$DEST/"; done
ls -l "$DEST"
```

**Method B: use the SQLite online backup API.** This gives a consistent single-file copy and is the only method
that is safe while the controller is running (https://sqlite.org/backup.html). The destination is one complete
database; do not copy `-wal` or `-shm` beside it.

```bash
DEST=~/fleet-db-backup-$DATE
mkdir -p "$DEST"
sqlite3 "$DB" ".backup '$DEST/fleet.db'"
ls -l "$DEST/fleet.db"
```

For a routine backup on a live controller, use Method B. For a repair, run Method B after step 2. Never copy a live
database with plain `cp`.

## 4. Check the copy or the live database

```bash
sqlite3 "$DEST/fleet.db" "PRAGMA integrity_check;"
```

To check the live database instead, use `sqlite3 "$DB" "PRAGMA integrity_check;"` with the controller stopped.

- `ok` on a single line means SQLite found no structural damage in the pages it read.
- Anything else is a failure. A list of messages (for example `*** in database main *** Page 123 is never used`)
  means damage; `database disk image is malformed` is fatal and the file must be recovered (step 5).
- `integrity_check` reads the whole file and can take a while on a large database. Run it on the copy or on the
  recovered file, not on a busy live database.

If the check fails, do not use that copy. Go to step 5 against the original.

## 5. Recover into a new file

`.recover` reads what it can from a damaged database and writes SQL that rebuilds it. Write the output to a NEW
file; never recover in place.

```bash
sqlite3 "$DB" ".recover" 2>"$DB.recovered-$DATE.errors" | sqlite3 "$DB.recovered-$DATE"
ls -l "$DB.recovered-$DATE"
```

Then check the new file:

```bash
sqlite3 "$DB.recovered-$DATE" "PRAGMA integrity_check;"
```

It must return `ok`. Read `$DB.recovered-$DATE.errors` too: `.recover` drops rows it cannot parse, which is why
step 6 compares counts. A zero-byte output file means `sqlite3` could not read the source at all; stop and report.

## 6. Compare row counts before swapping

Count the rows in `tasks` (created at `store.py:25`), `events` (`store.py:51`) and `plan_items` (`store.py:86`) in
both the damaged original and the recovered file.

```bash
sqlite3 "$DB" "SELECT count(*) FROM tasks;" 2>&1
sqlite3 "$DB.recovered-$DATE" "SELECT count(*) FROM tasks;"

sqlite3 "$DB" "SELECT count(*) FROM events;" 2>&1
sqlite3 "$DB.recovered-$DATE" "SELECT count(*) FROM events;"

sqlite3 "$DB" "SELECT count(*) FROM plan_items;" 2>&1
sqlite3 "$DB.recovered-$DATE" "SELECT count(*) FROM plan_items;"
```

The same as a loop:

```bash
for t in tasks events plan_items; do
  echo "$t damaged:   $(sqlite3 "$DB" "SELECT count(*) FROM $t;" 2>&1)"
  echo "$t recovered: $(sqlite3 "$DB.recovered-$DATE" "SELECT count(*) FROM $t;")"
done
```

Write down every difference, and list the missing ids where a count is lower, before you swap:

```bash
sqlite3 "$DB" "SELECT id FROM tasks;" >"$DEST/tasks-damaged.txt" 2>&1
sqlite3 "$DB.recovered-$DATE" "SELECT id FROM tasks;" >"$DEST/tasks-recovered.txt"
diff "$DEST/tasks-damaged.txt" "$DEST/tasks-recovered.txt"
```

A recovered count below the damaged count means data loss. The owner decides whether that loss is acceptable. Do
not swap without that decision recorded.

## 7. Swap files with the controller stopped

Step 2 must still hold: `pgrep -fl 'controller.py'` prints nothing. Keep the damaged original; do not delete it.

```bash
mv "$DB" "$DB.malformed-$DATE"
rm -f "$DB-wal" "$DB-shm"
cp "$DB.recovered-$DATE" "$DB"
ls -l "$DB" "$DB.malformed-$DATE" "$DB.recovered-$DATE"
```

The `rm` removes the old database's WAL and SHM so they can never be paired with the new file. If the owner wants
the old WAL for evidence, move it aside instead of removing it, for example
`mv "$DB-wal" "$DB.malformed-$DATE-wal"`.

Keep both `fleet.db.malformed-$DATE` and `fleet.db.recovered-$DATE` until the owner says they may be released. The
new `fleet.db` must be readable and writable by the user that runs the controller.

## 8. Restart the controller and check it

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.ai-fleet.controller.plist
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8700/api/tasks
curl -s http://127.0.0.1:8700/api/tasks | head -c 300; echo
```

The first `curl` must print `200` and the second must return JSON. The `/api/tasks` route is registered at
`master/controller/tasks.py:373`. If the job is already loaded, use
`launchctl kickstart -k gui/$(id -u)/local.ai-fleet.controller` instead of `bootstrap`. Check the log
(`~/Library/Logs/ai-fleet-controller.log`) for errors after the restart, and load the console at
http://127.0.0.1:8700/app/.

## 9. What happened on 2026-12-05

Facts from `docs/AUDIT-session-2026-12-05.md` finding F3 (`:46`) and W3 (`:125`), plus the repair record.

- At about 16:55 the database went malformed after a `disk I/O error`.
- The first cause is UNVERIFIED. The disk was near full, with about 10 GiB free, so a full disk is not proven.
- Recovery used `sqlite3 .recover`; `PRAGMA integrity_check` on the result returned `ok`, and the controller served
  requests again.
- The files kept in `master/controller` are `fleet.db.malformed-2026-12-05` (the corrupt original) and
  `fleet.db.recovered-2026-12-05` (the recovery output).
- Damage: task row t-5b4b73a4 (an exited lead) is gone. Task t-3aa60313 kept its id, parent, agent, model and
  prompt, but its state is empty. Events before 16:14 may have gaps.

## 10. Do not

- Do not copy a live database with plain `cp`, and never copy `fleet.db` without its `-wal` and `-shm` while the
  controller is running. Use `.backup` instead.
- Do not swap, rename or delete the database files while the controller is running.
- Do not delete the damaged original (`fleet.db.malformed-<date>`) until the owner releases it.
- Do not use a cloud drive or a synced folder as a backup destination unless the owner names one. The database
  holds task prompts and results, including any text an agent was given.
