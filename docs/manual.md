# The HomeGym manual

The full reference. [The README](../README.md) is the short way in: what HomeGym
is, how to install it and how to start a session.

HomeGym is a spoken interval timer for strength training. It reads a workout
from a JSON workout file that you edit in a page in your browser (or from an
Excel workbook of your own), announces each exercise out loud, waits out that
exercise's interval, and then announces the next one. Because intervals are long
and stretching does not tire the muscles, it also puts spoken stretching
instructions into the rests, until the stretches drawn for the session are
done, without shortening the rest.

Everything the session needs is settled beforehand; during a session the
program only tells, it never asks.

The commands here are written for **PowerShell**, run from the project folder,
the `HomeGym` folder you cloned.

## The first start

```powershell
# Print tonight's session and exit: no speech, nothing recorded.
uv run python -m homegym --plan-only

# Train: the program speaks, and a page opens that shows the session.
uv run python -m homegym
```

Both work in a fresh clone, with no settings to make. A session reads your
*workout file*, `user/workouts.json`: the folder `user` is inside the HomeGym
folder, not your Windows user folder. `Install HomeGym`, or the first session, makes the folder and
the file from [`examples/example_workouts.json`](../examples/example_workouts.json) and
says so; from then on it is yours. `--plan-only` writes nothing: before the
first session it shows the plan from the example. You can also double-click
**`Start workout`** and **`Edit workouts`** in the project folder, or use the
icon that **`Install HomeGym`** makes.

### Your own workouts

The workouts live in that one JSON workout file, and you edit it in a page in
your browser. The example it starts as is a complete one: three exercise
sets, a pool of exercises and of stretches with their usual times, and stretch
sets. Open the editor:

```powershell
uv run python -m homegym.edit
```

The `Edit workouts` launcher opens the editor too, or its page again when it is
open already. (When sessions read a workbook, the launcher opens that workbook
in Excel instead.) The editor runs until you click the **✕** at the top right of
its page, close its window or press Ctrl+C there. It too makes
`user/workouts.json` from the example when it is not there yet.

On the *Workout now* tab you pick an exercise set and a stretch set; the other
tabs hold the sets and the pools. The pick saves itself when you change it.
Each set, each pool and *Settings* has a
disk top right, orange when it has unsaved changes; it saves the whole file
and keeps the old one as a backup next to it.

### The `user` folder

Everything of your own lies in `user/`, inside the HomeGym folder (not your
Windows user folder): `workouts.json` and its backups, your settings
(`settings.json`) and your training log (`session_log.sqlite3`). Git ignores
the whole folder, and nothing under `examples/` is yours.

If you used the program before the `user` folder came, see *Moving files from an
older version*, last in this manual.

### Start a session with your file

Each of these starts a session with your pick:

- **Start workout** on the *Workout now* tab of the editor. It saves first,
  and runs with no console window; the page that shows the session still
  opens.
- **`Start workout`** in the project folder, or **`Start workout silent`** (the
  `.vbs` file) for no console window. What the silent one prints goes to
  `last_silent_workout.log`, and a message box says so when `uv` is missing.
  A session with no window is stopped on its page, so it does not start when
  another program has the page's port: a message says so. `Start workout`
  runs without the page then; stop it with Ctrl+C in its window.
- `uv run python -m homegym`

Add `--plan-only` to the command to read the plan without training.

### If you have a workbook already

Nothing changes by itself for a workbook you already train from. Two cases:

- **`WORKBOOK_PATH` is set in your `.env`** (and `WORKOUTS_PATH` is not):
  sessions keep reading that workbook, and `Edit workouts` keeps opening it
  in Excel. At startup the session says so, and names the line that switches
  to the workout file. To switch, make the workout file from the workbook
  once (the workbook is only read, never saved), then add the line to `.env`:

  ```powershell
  uv run python -m homegym.import_xlsx my_workouts.xlsx --per-week 3
  ```

  If you have a workout file already, such as the one `Install HomeGym` makes
  from the example, the import stops and says so. Add `--overwrite` to replace
  that file; the old one is kept beside it as a backup. Then add this line:

  ```
  WORKOUTS_PATH=user/workouts.json
  ```

  With a training log in the project folder from before, the file is made
  there, and the line is the one the session names. Until you do this, the
  editor does not make the workout file from the example, so the import can
  still write it.
- **`WORKOUTS_PATH` is set:** it always wins over `WORKBOOK_PATH`, so
  sessions read the file it names, as before. A file it names that is missing
  is an error: no example is copied there.

*The workout file* below has more on the import. The two examples,
`examples/example_workouts.json` and `examples/example_workouts.xlsx`, hold the
same workouts. Only the workout file says how often each stretch should come,
so the stretches in their plans can differ.

### Times for next time: + and −

In the page that shows the session, a line can carry a small **+** and **−**.
A click changes the time the *next* session gets for that line, never the
session that is running: its countdown and finish time stay as they are. One
click is 1 second; quick clicks go 5, 5, then 10 seconds each. The line then
says by how much, and where the time lands:

- a row with a time of its own in the exercise set or stretch set: that row;
- otherwise the default in *Exercises* or *Stretches*, so every set that uses
  it follows;
- an exercise that is not in *Exercises* at all: its own row in the set, which
  then gets a time; nothing is added to *Exercises*.

A row with `//` or `&&` in its name has no buttons. Neither has the last
exercise: nothing comes after it, so more `Time` does not make it last longer.
The times are saved once,
when the session is over: at the end, on **cancel workout**, on Ctrl+C, or after
an error; a hard kill loses them. They go through the same checks as a save in
the editor, with a backup of the file as it was. A time you changed in the
editor meanwhile is left as you made it, and a row that cannot be told apart
for sure is left too. The session's last lines say what was saved and what was
not. You can read them when you start the session from PowerShell; the window of
`Start workout` closes as soon as the session is over. The editor says it too,
at once or the next time you open it, until you press **OK**: the session leaves
the message in `last_session.json` in the project folder. When the training could
not be recorded, the same message says so, why, and what to do; when no editor comes
up, a message box or the black window says it. Only the workout file is
written: a session that reads the workbook shows no buttons, only a faint line
that they need the workout file, and a `--speed` preview saves nothing.

### Weekly frequency

Each row of a stretch set can say a *frequency* f: about how many times a
week that stretch should come, and at most about that often: f = 2 means at
most 2 times in any 7 days, f = 0.5 at most once in 14. With N sessions a
week (read from your session log; 1 while there is none), each session draws
the stretch with the chance f / N times tonight's stretch scale, and never
above 1. A row with no frequency has no limit, and its chance is 1 times the
same scale.

## While a session runs

**A session view opens by itself.** When a workout starts, a page opens on its
own in your web browser showing what is running now and what comes next, with
buttons to go back or on, pause, restart or cancel. You can ignore it and just
listen — the workout speaks for itself — but it is there if you want to glance at it.
What you have done over time is in the editor, under *Stats* → **Training history**.

**Then back to the editor.** When the session is over, or you click **cancel
workout**, the page goes on to the editor, which is started when it is not
running. With the page closed, no editor is opened.

**One workout at a time.** A second `Start workout` while one is starting or
running, also from the editor, is refused with *A workout is already starting
or running*. The guard is a lock the running session holds in the project folder
(`session_log.sqlite3.lock`), or next to the log when `SESSION_LOG_PATH` names
one outside the project folder and `user/`;
Windows lets go of it when the session ends,
also after a crash, so it never stays stuck. `--plan-only` and a `--speed`
preview take no lock.

**The first run downloads once.** The very first time you double-click `Install
HomeGym`, or start the program another way, it reaches the internet **once** to
fetch the Python interpreter and the pieces it needs to run, so that first start
takes a little longer and needs a working connection. Every run after that works offline, and
nothing about you or your training is sent anywhere. Only after an update may
the next start need the internet again, when the new version needs new pieces.

## More commands

From the project folder. Speech uses the PC's own text-to-speech.

```sh
# Run the workout without stretches, whatever stretch set is picked.
uv run python -m homegym --no-stretches

# The same plan every time, for comparing: fix the stretch draw.
uv run python -m homegym --plan-only --seed 1

# Run the test suite (silent).
uv run pytest
```

A session reads a workbook only when you tell it to: `WORKBOOK_PATH` names one
and `WORKOUTS_PATH` is not set, or `WORKOUTS_PATH` names a file that does not
end in `.json` (see *If you have a workbook already*). The next section
describes such a workbook;
[`examples/example_workouts.xlsx`](../examples/example_workouts.xlsx) is one to
look at: it shows default values, a time of its own on a row, a marker, and
`//` and `&&` in a name.

## The Excel workbook

A workbook is the other place your workouts can live, instead of the workout
file. All the content is then in **one workbook**. The required sheets are
`exercises` and `stretches`; the optional `default_values` sheet keeps reusable
defaults in one place. These sheets hold *blocks* laid out side by side, one
blank column between each. A block reads the same way from the top:

- **Row 1 — field names** (`Name`, `Time`, `Probability`, `Effort`), plus a
  pointer label in column A. Fields are found by name, so column order does not
  matter and a stray space or capital letter is forgiven.
- **Row 2 — the block heading**, plus the pointer value in column A. The heading
  is a pure label used to select the block; it is never announced.
- **Row 3 onward — one entry per row.** A block's entries end at the first row
  with an empty `Name` cell.

Column A of each sheet carries a **pointer**: the label in row 1 and, directly
beneath it in row 2, the heading of the block to use for the next run. Choosing
tonight's workout means editing those two pointer cells. Writing `none` in the
stretch pointer runs a session with no stretches.

### An exercise block (a workout)

One row per exercise. `Name` is read aloud verbatim; `Time` is the whole
interval from this exercise being announced until the next one is. The last
exercise has no next one, so it lasts only its exercise time: 1 minute, unless
the exercise says otherwise, or its `Time` when that is shorter. To give it more,
set *Wait before stretches* on it in *Exercises* (in a workbook, `Exercise time`
on the `default_values` sheet).
A blank `Time` falls back to the `exercises` block on the `default_values`
sheet, then to the 5-minute global fallback — so a workout can be written as
bare names.

| Name                                                         | Time     |
|--------------------------------------------------------------|----------|
| Change into training clothes and put on training music \_x\_ |          |
| Squats                                                       |          |
| Pause \_x\_                                                  | 00:00:20 |
| Hip lifts                                                    |          |

Getting ready and a pause are ordinary exercises too: the program says the name
and waits. The `_no_stretching_before_this_` marker (see
`STRETCH_MARKERS` below) says stretching may begin in that exercise's rest
period; it is stripped before the name is announced.

Use `_x_` or `_nostretch_` after an exercise name when that exercise's own rest
period should stay silent, even though later rest periods may still receive
stretches. It is stripped before speech, display, logging, and default lookup.

Use `_no_stretches_before_this_` when all rest periods before that exercise
should stay stretch-free, and `_no_stretches_after_this_` when that exercise's
rest period and every later rest period should stay stretch-free. These markers
all start and end with `_`. Shorter aliases work too: before-markers include
`_nostretchpriorthis_`, `_nostretchprior_`, `_nopri_`, `_noprior_`, `_no_prior_`,
`_no_stretch_prior_`, `__no_stretch_prior__`, `_no_stretches_prior_`,
`_no_stretch_before_`, and `_no_stretches_before_`; after-markers include
`_nostretchafterthis_`, `_nostretchafter_`, `_noafter_`, `_no_after_`,
`_no_stretch_after_`, and `_no_stretches_after_`.

The **`default_values`** sheet is never run as a workout. It holds reusable
lookup blocks. The `exercises` block gives each movement its usual interval and,
optionally, how long the movement itself takes:

| Name   | Time     | Exercise time |
|--------|----------|---------------|
| Pause  | 00:01:10 | 00:00:10      |
| Squats | 00:00:20 | 00:00:20      |

### A stretch block (a pool to draw from)

One row per stretch. `Time` falls back to the `stretches` block on the
`default_values` sheet; if neither place has a time, startup fails loudly.
`Probability` and `Effort` also fall back to that block. If both cells are blank,
`Probability` means 1 (always included) and `Effort` means 2 (ordinary). A
probability above 1 also means 1 — handy when a mirror block divides the
source column (`=D3/3`), so the source can hold 3 and the mirror lands on
exactly 1. Negative values are an error.

| Name             | Time     | Probability | Effort |
|------------------|----------|-------------|--------|
| stretch left hip | 00:01:20 |             |        |
| neck rolls       | 00:00:40 | 0.5         | 1      |
| couch stretch    | 00:02:00 | 1           | 4      |

`Probability` decides *whether* a stretch takes part in a given run; `Effort`
(1 restful … 4 genuinely hard) decides *where* it lands — heavier stretches land
earlier while you are fresh.

The `default_values` sheet may also contain a reserved `settings` block with
`Name` and `Value` columns. The program accepts the block but does not use it:
settings are set as *Configuration* below says.

### Alternatives and pairs in one cell

Any name cell in a workout or stretch block may hold a small expression instead
of a single name. `&&` binds tighter than `//`, so `a && b // c` picks between
«both a and b» and «c».

| Cell | Meaning |
|------|---------|
| `arms forwards // arms backwards` | one of the two is picked, 50/50 |
| `A 0.5 // B 0.3 // C` | 50 % / 30 %, and C takes the remaining 20 % |
| `A 50% // B 30% // C` | the same, in the percent spelling |
| `hip left && hip right` | **both** are scheduled, each with the row's `Time` |
| `hip left && hip right // couch rest` | 50 %: both hip items; 50 %: the rest item |
| `foam roller on calf [left side // right side]` | shorthand: one of «… calf left side» / «… calf right side» |
| `foam roller on calf [left side && right side]` | shorthand: **both** spliced names |
| `shoulders, [military press 0.7 // stand straight]` | «shoulders, military press» 70 %, «… stand straight» 30 % |

A bracket group splices the shared text into every variant, so you write the
common part once; `stretch [left // right] hip` works mid-name too. A `//`
item may end in a probability (`0.7` or `70%`), exactly like a spelled-out
alternative. One group per cell, no nesting — anything fancier is written in
the spelled-out `//` / `&&` form, which brackets are pure shorthand for.

The pick happens when the plan is built, and only the chosen names are spoken,
shown, and logged. On a stretch row, `Probability` rolls once for the whole row —
a `&&` pair is included together or not at all — while a blank `Time` lets each
part find its own default. A probability token is only read at the very end of
an alternative, and only as a dot-decimal in (0, 1) or a percentage — names like
`rows, round 3` or `incline 30 deg` can never be misread. Malformed expressions
(probabilities past 1, an empty alternative, …) stop startup with the sheet,
block, column and row.

## The workout file

The JSON workout file holds the same content as a workbook, and the editor
edits it. If you have a workbook already, import it once instead of starting
from the example file. A session reads `user/workouts.json` by itself, unless
`WORKBOOK_PATH` is set (see *If you have a workbook already*):

```sh
# Write the workout file from the workbook (the workbook is only read, never saved).
uv run python -m homegym.import_xlsx my_workouts.xlsx --per-week 3

# Check an import: same content, same plans for seeds 1-10, stable bytes.
uv run python -m homegym.import_xlsx my_workouts.xlsx --verify --per-week 3
```

`--per-week` is how many sessions you train a week. It is needed until the
program has a session log of your own to read that from; see below.

The file to write can be named after the workbook. Left out, it is
`WORKOUTS_PATH` when it is set, else `user/workouts.json`. It must end in
`.json`. An existing file
is replaced only with `--overwrite`, and the old one is kept as a
`workouts.backup-<time>.json` next to it.

An exercise set row whose time is the same as its Exercises default (a plain
name, the same whole seconds) is written without one, so it inherits the
default and follows it when you change it; the import lists these rows.

The import lists everything it does not carry over (sheets the program never
reads, cells outside every block), so you can check that none of it is needed.

The file (schema 4) holds what the workbook holds, in the words the editor
uses: each workout becomes an *exercise set* and each stretch pool a *stretch
set*, and the default values of every exercise and every stretch are the
*pools*. The order of the sets in the file is the order you see them in.
A stretch in the pool has a default time and effort, and nothing about how
often: each row of a stretch set says its own **frequency**, about how many
times a week it should come (`2` twice a week, `0.25` about once a month, `0`
never). A row without one comes every session.

The frequency is weighed against how often you train. N, your sessions a week,
is read from the session log: sessions in the last 28 days, a restart within
3 hours counted once, never below 1. A row with frequency f comes with the
chance f / N in a session, and once it has come ⌈f⌉ times in the last
7·⌈f⌉/f days it waits; when the rests are too short for all, the stretches
furthest behind come first. So a stretch you skipped turns up again soon, and
one you did often waits its turn.

The import turns each probability p into the frequency f = p × N, with N from
your session log on the day you import (or `--per-week N`), and prints N and
what each probability became. When the log is missing or cannot be read, the
import stops and asks for `--per-week N`; a log with no session yet gives
N = 1, with a warning. A probability of 1, or none, becomes no
frequency. On that day every stretch has the chance it had in the workbook, so
the plans are the same, and `--verify` checks that; later the history decides
too. `tonight` is your last pick, kept until you pick again:

```json
"tonight": { "exercise_set": "Legs", "stretch_set": "Whole body",
             "stretch_scale": 0.3333333333333333 }
```

`stretch_scale` multiplies the chance of every row of tonight's stretch set
before a chance above 1 is read as 1 (always), a row without a frequency too;
left out it is 1, and with `"stretch_set": "none"` it does nothing. It replaces the
workbook's mirror pools: a stretch pool made of formulas that copy another pool
with a divided probability is not imported as a set of its own, and when the
workbook points at it, `tonight` gets its source and its scale.

The stretch numbers can also be a chance per session instead of times a week:
`"stretch_unit": "session"` at the top of the file. Then each stretch set row
carries `probability` (0.3: about one session in three) instead of
`frequency`, a session draws it by that chance with no history and no cap, and
the editor's column says «Chance». Left out, the unit is `"week"`, as every
file before it. Switching the unit in the editor's Settings (the gear, under
«This workout file»; unsaved changes are saved first) converts every number
with N
(f / N one way, p × N the other, where 1 becomes blank), keeps a backup, and
lists what each number became; a row whose chance of 1 became no frequency is
named, since it has no cap. N is read from the session log; when the log
counts no session in the last 28 days, or cannot be read, the editor asks you
for it (1 to 50) rather than assume one. A number written with up to 12
digits comes back exactly after a switch there and back, whatever N is.

The file reads no stretch markers. An exercise set row carries
`"no_stretch_after": true` instead, which keeps the rest after that row free of
stretches, every `&&` part of the row included. A row without it, or with
`false`, takes stretches.

The editor ticks the last row by itself, and moves that tick along when another
row becomes last, so no stretches come when the exercises are done. Take the
tick off the last row to let them come, as long as the setting *Stretches after
the last exercise* is on: the row then says `false`, and the editor leaves it
off. A set that is only opened never changes.

The import turns the workbook's markers into these ticks with your marker settings:
`_x_` ticks its own row, a before-marker the rows above it, an after-marker its
own row and every row after it, and `_no_stretching_before_this_` the rows
above it. On a row `&&` splits, that last marker also keeps the rests inside the
row silent, which a tick cannot say, so the import lists it. A file with
schema 1 or 2 is refused. Nothing is lost by that: the workouts are in the
workbook, and importing it again with `--overwrite` gives a schema 4 file.

A schema 3 file (a probability on each stretch set row) is converted once, in
place, with what you have in it today:

```sh
uv run python -m homegym.convert_schema4
uv run python -m homegym.convert_schema4 --per-week 3
```

It turns each probability p into the frequency p × N, as the import does, with
N from your session log today (read only) or `--per-week N`, and prints N and
what each probability became. Nothing else in the file changes. It first copies
the file to `workouts.json.schema3.bak`, and refuses when that exists already
(`--overwrite-backup` replaces it). It refuses a file that is not schema 3, and
a session log it cannot read unless `--per-week` gives N. A file can be named
first; left out, it is `WORKOUTS_PATH`, else `user/workouts.json`.

[`examples/example_workouts.json`](../examples/example_workouts.json) is an example
workout file, with three exercise sets, ticked rows, and stretches with a
frequency, in pairs and with alternatives.
Your own `user/` is gitignored, and so is any `.json` file in the project
folder itself, such as a test file you open with `--path`. Such a file has its
own log and settings beside it, by its name: `test.json` gets
`test.session_log.sqlite3` and `test.settings.json`, and never uses yours.

### Editing the workout file

```sh
uv run python -m homegym.edit            # WORKOUTS_PATH, else user/workouts.json
uv run python -m homegym.edit --path test.json
```

This starts the editor on `http://127.0.0.1:8232/` (`EDITOR_PORT`) and opens
it in your browser; the **✕** at the top right of the page stops it, and so does
Ctrl+C in the window. It edits a `.json` workout file only and refuses a workbook. When `user/workouts.json` is not
there yet, it makes it from the example first, as the first session does; not
while sessions read a workbook (`WORKBOOK_PATH` alone).

**`Edit example sets`** in the project folder opens the editor on the example
file, `examples/example_workouts.json`, instead of your own: the same as
`--path examples\example_workouts.json --port 0`, so it has a port of its own
and can be open beside the editor of your own file. Your own workout file is
not touched, and no session starts from it: **Start workout** there is refused,
since a session reads your own file. What it saves changes the example itself,
which a first start copies and git tracks, so a later `git pull` that brings a
new example stops until you put yours away; the backups and the settings it
leaves beside it are gitignored.

The `Edit workouts` launcher opens the editor, or its page again when it is
open already; never a second editor. When sessions read a workbook, the launcher
opens that workbook in Excel instead, and the page that shows a session has two
more buttons: **configure workouts with Excel** and **view history**, the
training history described below. The first only works from that page itself:
each click carries the session's own token, as + and − do. An editor that a
session or the HomeGym icon starts has no window: the **✕** stops it, and it
stops by itself 20 minutes after its last page is closed. What it prints goes to
`last_editor.log`.

With two HomeGym folders on one PC, each has its own workouts, but only one can
have its editor open at a time. While the editor of one is open, the icon,
`Edit workouts` and `Install HomeGym` of the other say which folder that is, and
do not open it. Stop it with the **✕** on its page first.

The **✕** stops all of HomeGym: the editor, and a workout that runs, which is
cancelled and saves its times first. In an editor beside the main one, such as `Edit example sets`,
it stops that editor only.

The pick on *Workout now* (the two sets and the scale) saves itself when you
change it, and alone: your other unsaved changes stay unsaved. It never
writes over a file that changed since the page loaded it, and a pick the saved
file does not fit (a set that is not saved yet) is not saved either: the page
then says why, and *Workout now* gets a disk until the pick is saved.

Each set, each pool, the order of each list of sets and
*Settings* has a disk (Ctrl+S on the open page), and a set with unsaved
changes has a dot in the list. The file is one document: a disk saves all of
it, and says beside it what else goes along («also saves: …»). Each save checks the whole file the
way a session reads it, refuses when the file changed since the page loaded
it, keeps the old file as `workouts.backup-<time>.json` next to it, and
replaces it in one step. The editor only listens on this machine, and it
never talks to a running session: changes apply from the next session.

**Start workout** on the *Workout now* tab names what is unsaved and asks,
saves first, with the same checks as a disk, and then starts a session with no
window, as the `Start workout silent` launcher does; what it prints goes to
`last_silent_workout.log`. Nothing starts when the save is refused. The button
is off while a session runs, and the editor never stops one. It starts a session only when that session reads
the file in the editor: `user/workouts.json`, or the file `WORKOUTS_PATH`
names.

The round graph button, left of the «?», opens **Stats**: the days you trained in
the last 28 days, the sessions of each week, and how often you train. When
the stretch numbers are times a week, how often each stretch comes is worked out
from that number. **Training history**, at the bottom, opens a page with every
session in the log, the exercises you finished each week, and how often you did
each one. Both pages only read the training log.

The gear, far right, opens **Settings**: the voice (picked from the voices
installed on the PC), the speech rate, the total duration of an exercise and the
wait before stretches when nothing else says, and whether stretches may continue
after the last exercise. **Hear it**, beside the voice, says one sentence with
the voice and the speech rate as they stand on the page, before you save them;
it does not play while a session runs. A disk writes the settings to
`settings.json` in the same folder as the workout file, with the same checks and
a backup
(`settings.backup-<time>.json`); see *Configuration* below. The workout file
itself holds pools and sets only. **Download workout file** on that page gives
you a copy of the workout file as it was last saved, for example to give to a
friend: your settings and your training log are not in it.

## Configuration

Program settings live in `src/homegym/settings.py`. Every default
works on a stock Windows machine. To override a value for one machine, copy
[`.env.example`](../.env.example) to `.env` and uncomment the relevant line — `.env`
is never committed. Nothing here is needed to start: a fresh clone runs with no
`.env`. Training content belongs in the workout file; only program behavior
belongs here.

| Setting (`.env` key)             | Meaning                                                                                    | Default |
|----------------------------------|--------------------------------------------------------------------------------------------|---------|
| `WORKBOOK_PATH`                  | Path to an Excel workbook to read instead of the workout file. Set, with `WORKOUTS_PATH` not set, a session reads it, and startup names the line that switches to the workout file. Relative paths resolve in the project. | `examples/example_workouts.xlsx`, read only when you set it |
| `WORKOUTS_PATH`                  | Path to the workout file (see *The workout file* above). A `.json` ending reads the workout file; any other ending reads a workbook. Wins over `WORKBOOK_PATH` when set. Relative paths resolve in the project. | `user/workouts.json`, made from the example the first time |
| `FALLBACK_INTERVAL_SECONDS`      | Interval for an exercise with no `Time` cell and no `default_values` row.                   | `300` (5 minutes) |
| `DEFAULT_EXERCISE_TIME_SECONDS`  | How long the movement takes before stretches may be announced, absent an override.          | `60` |
| `STRETCH_MARKERS`                | Comma-separated keywords marking where stretching may begin in a workout (workbook and import only; see below the table). | `_no_stretching_before_this_` |
| `NO_STRETCH_MARKERS`             | Comma-separated keywords blocking stretches only in the marked exercise's own rest period.  | `_x_,_nostretch_` |
| `NO_STRETCH_BEFORE_MARKERS`      | Keywords blocking stretches in every rest period before the marked exercise.                | see marker list above |
| `NO_STRETCH_AFTER_MARKERS`       | Keywords blocking stretches in the marked exercise's rest period and every later rest.      | see marker list above |
| `ALLOW_STRETCHES_AFTER_LAST_EXERCISE` | Whether stretches may continue after the last exercise until every realized stretch has run. A last row ticked *No stretch after* takes none, whatever this says. | `true` |
| `COLLISIONS`                     | JSON map of items that must never be announced adjacent (symmetric; write each pair once).  | `{}` (none) |
| `VOICE`                          | Speech voice, matched forgivingly by name or id; a missing name falls back to the default. See *Choosing a voice* below. | unset (machine default voice) |
| `SPEECH_RATE`                    | Words-per-minute speaking rate (positive integer).                                          | `250` |
| `SESSION_LOG_PATH`               | Path to the SQLite session-log database. Holds for the file sessions read by themselves (`WORKOUTS_PATH`, else the default) and for a workbook; any other workout file has its log beside it. Relative paths resolve in the project. | beside the workout file: `user/session_log.sqlite3`, also for a workbook |
| `WEBVIEW_PORT`                   | TCP port for the local, loopback-only session view.                                         | `8231` |
| `EDITOR_PORT`                    | TCP port for the local, loopback-only workout editor (`python -m homegym.edit`).               | `8232` |

The four marker settings (`STRETCH_MARKERS` and the three `NO_STRETCH_*_MARKERS`)
apply to a workbook and to the import only, not to a workout file. There a row
is marked with `"no_stretch_after": true`, and a marker written in a name is no
marker: `_x_` is spoken as part of the name and reported at startup as a
mistyped marker, and the rest after that row is not silent.

### `settings.json`: the settings the editor changes

Five of the settings can also be changed in the editor (the gear): the voice,
the speech rate, the two waits and stretches after the last exercise. They are
kept in `settings.json`, in the same folder as the workout file, so
`user/settings.json` (a workout file with another name, `X.json`, has
`X.settings.json`); there is no setting for where it is, and a workbook has none.

```json
{
  "fallback_interval": "5:00",
  "default_exercise_time": "1:00",
  "allow_stretches_after_last_exercise": true,
  "voice": "Microsoft Zira Desktop",
  "speech_rate": 250
}
```

Every field is optional. The order is: `.env` first, then `settings.json`, then
the default in the table above. So a value you set in `.env` wins on this
machine; startup then says so in one line, and the editor shows that field
locked. When `settings.json` gives a value that is used, startup names the
file. Without the file everything is as the table says, and nothing writes one
until you save a setting in the editor. A `settings.json` that cannot be read
stops the start with the file and the field named, and the editor does not
write over it. Your own `settings.json` is gitignored.

### Choosing a voice

By default the program names no voice and uses whatever voice Windows itself
considers the default, so it speaks on any PC without setup. To use a different
voice, pick it under the gear in the editor, where **Hear it** plays it, or set
`VOICE` in `.env` to the **name of the voice as that list has it**: the whole name,
or the part before the `" - "`, such as `Microsoft Zira Desktop`. `Microsoft Zira`, as
Windows' own pages have it, works as well, and so does the voice's id.
Capital letters and spaces around the name do not matter. When the name is not
found, the PC's own voice speaks instead. The program says so when you press
**Hear it**, and in the black window of a session; a session started from the
editor, or with no window, does not show it.

When a name cannot be spoken, the voice says so and the session goes on. When the
voice is lost altogether, the session stops as if you had pressed **cancel
workout**, and the page says why. With no window, a message box says it too.

- **The voices that are there already** depend on the PC. An English one may have
  `Microsoft David Desktop` (male) and `Microsoft Zira Desktop` (female), or only
  one of them, and that is no fault. The list under the gear shows the ones the
  program can use.
- **A voice you add in Windows shows in the program too.** Windows keeps two
  lists of voices, and the program reads both. Mark (English) and Jon
  (Norwegian), for example, have been seen only in the newer one. A voice that is
  in both shows once, under its name in the older list.
- **A voice speaks its own language.** Jon is Norwegian, and what he makes of
  English names is for you to hear: press **Hear it** before you choose.
- **To add a voice** in Windows (the names of the menus differ a little between
  versions of Windows):
  1. Open **Settings → Time & language → Language & region** and add a language
     that has the text-to-speech icon.
  2. Press **Next**, tick **Text-to-speech**, and press **Install**.
  3. Stop HomeGym with the **✕** at the top right of the editor, and open the
     editor again: it reads the voices only once, and closing the tab is not
     enough.
  4. Pick the new voice in the list under the gear, and press **Hear it**. When
     a voice is listed but cannot speak, the page says so: pick another.

  On Windows 11 this needs no administrator. [Microsoft's own
  page](https://support.microsoft.com/en-us/topic/4c83a8d8-7486-42f7-8e46-2b0fdf753130)
  has the steps too.
- **When a voice you installed does not show** under the gear:
  1. Stop HomeGym with the **✕** and open the editor again, as above.
  2. Look in Windows, under **Settings → Time & language → Speech**, whether the
     voice is among the installed ones. A language can be there without its voice:
     then add **Text-to-speech** to it, as above.
  3. If Windows has it and the program does not, restart the PC and look again.
  4. If it still does not show, it is one the program cannot use, such as the
     «natural» voices of Windows' Narrator. Pick one from the list.
- **Not supported:** cloud/online neural voices (for example the Azure
  `en-US-*Neural` voices). They cost money and need a network connection, which
  breaks the offline and free-only constraints, so they are deliberately not an
  upgrade path here.

## Project layout

```
src/homegym/                    the package (run with `python -m homegym`)
user/                           your own files, made at the first start; Git ignores it
examples/example_workouts.json  the example your user/workouts.json is made from
examples/example_workouts.xlsx  the same workouts in an Excel workbook
tests/                          the test suite (`uv run pytest`)
images/                         the picture in the README
docs/manual.md                  this manual
```

## Moving files from an older version

If you used the program before the `user` folder came, your workout file, your
settings and your training log lie in the project folder itself. They are still
found there, and the program never moves them. To move them yourself:

1. Let the session end and stop the editor. A session that runs while its log
   is moved stops recording, and can leave an empty log behind.
2. Make the folder `user` and move the files into it: `session_log.sqlite3`
   (with `session_log.sqlite3-journal`, if there is one), `settings.json` and
   the backups first, `workouts.json` last.
3. If your `.env` has a `WORKOUTS_PATH` line that names the old place, change
   it to `WORKOUTS_PATH=user/workouts.json`. Do not remove it: with a
   `WORKBOOK_PATH` line there too, sessions would go back to the workbook. A
   `SESSION_LOG_PATH` line that names the old place becomes
   `SESSION_LOG_PATH=user/session_log.sqlite3`.
4. Check with `uv run python -m homegym --plan-only`.

With some of the files in each place, a session, the editor and the commands
refuse to start and name the files, rather than begin a new, empty log. To go
back, move the same files back, and put the lines back as they were.

If a start is refused because a `session_log.sqlite3` or a `settings.json` has
turned up in the project folder again after the move, something was still
running. Yours is the one in `user/`: never move the new one over it. Give the
new one another name, and start again:

```powershell
Rename-Item session_log.sqlite3 session_log.left-over.sqlite3
Rename-Item settings.json settings.left-over.json
```

A workout file you keep somewhere else, with `WORKOUTS_PATH`, has its own log
and settings beside it. If it used the log in the project before, the session
says that no history is read, and names both logs, on its page too. After that
first session the file has its own log, and the editor keeps one line about the
other, on *Workout now* and on *Stats*, for as long as both are there. To keep
that history, add
the line it shows: `SESSION_LOG_PATH=user/session_log.sqlite3`, or
`SESSION_LOG_PATH=session_log.sqlite3` while your files are in the project
folder.
