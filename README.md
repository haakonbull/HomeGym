```
██╗  ██╗ ██████╗ ███╗   ███╗███████╗ ██████╗ ██╗   ██╗███╗   ███╗
██║  ██║██╔═══██╗████╗ ████║██╔════╝██╔════╝ ╚██╗ ██╔╝████╗ ████║
███████║██║   ██║██╔████╔██║█████╗  ██║  ███╗ ╚████╔╝ ██╔████╔██║
██╔══██║██║   ██║██║╚██╔╝██║██╔══╝  ██║   ██║  ╚██╔╝  ██║╚██╔╝██║
██║  ██║╚██████╔╝██║ ╚═╝ ██║███████╗╚██████╔╝   ██║   ██║ ╚═╝ ██║
╚═╝  ╚═╝ ╚═════╝ ╚═╝     ╚═╝╚══════╝ ╚═════╝    ╚═╝   ╚═╝     ╚═╝

        It tells you what to do and when. You just train.
```

<p align="center">
  <img src="images/basement.jpg" alt="A painting of a home gym in an old stone basement in warm lamplight. On the right a man in a tank top, seen from behind, does a pull-up on a bar fixed to the wall. Around him are a punching bag, a wooden rowing machine, a leather bench with a towel, dumbbells, kettlebells on a shelf, a jump rope and weight plates, and a wooden staircase leads up." width="820">
</p>

A spoken interval timer for strength training at home, for Windows. It says
each exercise out loud, waits while you do it and rest, and fits short
stretches into the rests, so you never have to look at a clock.

---

# TL;DR

You choose a workout before you start. Then you put the PC where you can hear
it, and train.

- **It speaks.** Each exercise is announced when it is time for it, with the
  voice that comes with Windows.
- **It uses the rest.** Strength training needs long rests. HomeGym puts
  stretches into them until the ones drawn for the session are done, and the
  rest stays as long as you set it.
- **It never asks.** Everything is decided before the session. While you train,
  the program only tells.
- **It stays on your PC.** No account, no subscription, no cloud. After the
  first run it needs no internet.

## What a session sounds like

Take squats in the example workout, with a pause before the next exercise. It
can go like this:

| Time | You hear | You do |
| --- | --- | --- |
| 0:00 | «Squats» | The squats |
| 0:20 | «Pause» | Catch your breath |
| 0:45 | «Shoulder rolls» | Stretch for 45 seconds |
| 1:30 | «Calf raises» | On to the next one |

The stretches are drawn anew for each session, from a set you choose. Each one
can have a frequency, about how many times a week you want it, and HomeGym
reads your training log to keep to it.

# Get started

You need **Windows 10 or 11**. HomeGym runs on Windows only: it uses the
Windows voices, and it has not been made for macOS or Linux.

## 1. Install Git and uv

[Git](https://git-scm.com/) fetches the program, and
[`uv`](https://docs.astral.sh/uv/) runs it. Open PowerShell and write:

```powershell
winget install Git.Git
winget install astral-sh.uv
```

Then close PowerShell and open it again, so it finds them. You do not have to
install Python: `uv` gets a version that fits if you have none.

## 2. Get HomeGym

```powershell
cd ~
git clone https://github.com/haakonbull/HomeGym.git
```

You now have a folder named `HomeGym` in your Windows user folder,
`C:\Users\<your name>`.

## 3. Set it up

Open the folder and double-click **`Install HomeGym`**. A window opens and shows
what it does. This first run downloads what the program needs, so it can take a
minute or two and needs the internet. After that, everything runs offline.

It makes a workout file of your own from an example, checks that your PC has a
voice and that everything can be read, and puts a HomeGym icon on your own Start
menu. When it is done it says **HomeGym is ready**, or what to fix first. It does
not need an administrator, and it never changes a workout file you already have.

Double-click it again if you move the HomeGym folder, delete the folder `.venv`
in it, or if something stops working.

## 4. Train

Press the Windows key, write HomeGym and press Enter. The editor opens in your
browser: click **Start workout**. The voice starts, and a page shows the
session. To end it early, click **cancel workout** on that page. You land in the
editor, where you can change your sets or start again. The **✕** at the top right
there stops all of HomeGym. If you lose the page, open HomeGym again: while a
session runs, the icon takes you back to it.

You start from an example with three workouts of 17 to 18 minutes each, and it
starts with the one for the legs.

You can also start a session straight from the folder:

- **`Start workout`** opens a black window beside the browser. Leave it open: the
  session runs in it.
- **`Start workout silent`** (the `.vbs` file) does the same without the window.

If you keep your workouts in an Excel workbook, the icon opens the workbook. To
remove the icon, find HomeGym on the Start menu, right-click it, choose **More**
if it is there, then **Open file location**, and delete the shortcut.

# Make it yours

Open HomeGym from its icon, or double-click **`Edit workouts`** in the folder.
The editor opens as a page in your browser. The **✕** at the top right stops it,
and so does closing its black window, if it has one:

- **Workout now** is where you pick tonight's exercises and stretches, and where
  you can start the session.
- **Exercise sets** and **Stretch sets** are your workouts, and the stretches to
  draw from.
- **Exercises** and **Stretches** hold the usual time of each one, so you write
  it once.
- **The round graph** shows the days you trained, and how often you train. From
  there, **Training history** shows every session.
- **The gear** has the voice, how fast it speaks, and how long to wait before
  the stretches start.
- **The «?»** shows a short demo of how it works.

A backup of the old file is kept each time you save.

# During a session

You can leave the page alone and just listen. If you want it, it shows what is
on now, how long is left of it, what comes next and what time you will be done,
with buttons for **back**, **next**, **pause**, **restart** and
**cancel workout**. The PC stays awake until the session is over.

- **Was a rest too short?** Click the small **+** or **−** on the line. It
  changes the time for your next session, not the one you are in.

# Your files

Everything of your own lies in the folder `user` inside the HomeGym folder, not
your Windows user folder: your workouts with their backups, your settings and
your training log. Git ignores the folder, so none of it is shared when you
update or share the code. It is not backed up anywhere else either: copy
`user/` if you want to keep it safe.

# Get a new version

Stop the session and the editor first. Then, in PowerShell:

```powershell
cd ~\HomeGym
git pull
```

The next start fetches anything new the program needs. Your files in `user/` are
left alone.

If `git pull` stops because you have changed an example file, put the original
back and pull again. This throws away your changes to the examples, so copy the
file into `user` first if you want to keep them:

```powershell
git restore examples
git pull
```

# From the command line

The double-click files run these commands, and you can run them yourself in the
HomeGym folder.

```powershell
# Train.
uv run python -m homegym

# See tonight's plan only: no voice, and nothing is recorded.
uv run python -m homegym --plan-only

# Open the editor.
uv run python -m homegym.edit

# Put the icon on the Start menu, or take it away with --remove.
uv run python -m homegym.start_menu

# Run the tests (silent).
uv run pytest
```

# The manual

[`docs/manual.md`](docs/manual.md) has the rest: every setting, how the
stretches are drawn, the format of the workout file, choosing a voice, and how
to train from an Excel workbook of your own.

# License

Free to use under the [MIT License](LICENSE); runs offline after the first run,
with no accounts or paid services.
