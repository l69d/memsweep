# memsweep

A **Claude-aware** terminal memory monitor that shows you what's eating your RAM
and safely reclaims the idle stuff — built for small-RAM Macs running lots of
[Claude Code](https://claude.com/claude-code) sessions, Chrome, and an editor.

```
┌ memsweep ───────────── RAM 7.4/8.0G  swap 5.9G ▲ ┐
│ PRESSURE ████████████████████░ 91%  compr 3.0G  │
├──────────────────────────────────────────────────┤
│  PID    MEM    CPU  IDLE  WHAT                     │
│ ▸86304  198M   16%   —    claude job c05c1033 *me  │
│  4005   122M    0%  18m   claude job 6aef16e0      │
│  893    246M    8%   —    Chrome — gmail           │
│  64181   74M    0%   2h   claude v2.1.162 (stale)  │
├──────────────────────────────────────────────────┤
│ space select · k kill · u unpin+close · a reap · q │
└──────────────────────────────────────────────────┘
```

## Why not just use Activity Monitor / htop?

Because for the most common offender on a dev Mac — **idle Claude Code
background jobs** — killing the process doesn't work. Claude Code keeps *pinned*
jobs alive: a supervisor process **auto-respawns any pinned job you kill**, often
heavier than before. So `kill -9` just makes things worse.

memsweep knows this. To close a pinned job it **unpins it first**
(removes its id from `~/.claude/jobs/pins.json`, with a backup) and *then*
terminates it, so it stays closed. It also:

- groups processes the way you think about them (Claude jobs / Chrome / each app / other);
- shows real **swap + memory-compressor** pressure (the numbers that actually explain a slow Mac), not just a RAM bar;
- detects **idle** processes (sampled CPU + an idle clock) and **stale** Claude runtimes left over from old versions;
- never touches what it shouldn't — your current session, the job supervisor, and anything in the resource guard's exempt list are **protected** and unkillable from the UI.

## Install

```bash
git clone https://github.com/l69d/memsweep.git
cd memsweep
pip install -e .        # installs the `memsweep` command + deps (psutil, textual)
```

Requires Python ≥ 3.10. Built and tested on macOS; the core works on Linux too
(the Claude-job and compressor features are best-effort there).

## Usage

```bash
memsweep                 # launch the interactive TUI
memsweep --report        # one-shot text snapshot, no TUI
memsweep --reap          # close idle processes/jobs (asks first)
memsweep --reap --dry-run   # show what it would close, change nothing
memsweep --reap -y --idle-min 30   # no prompt; idle = inactive ≥ 30 min
memsweep --json          # machine-readable snapshot (for scripts / dashboards)
```

### TUI keys

| key | action |
|-----|--------|
| `space` | select / deselect the row under the cursor |
| `k` | terminate selected (or row under cursor) |
| `u` | unpin + close the Claude **job** under the cursor |
| `a` | reap **all** idle items (with confirmation) |
| `i` | toggle idle-only view |
| `r` | refresh now |
| `q` | quit |

Protected rows are marked `🔒` and can't be selected or killed.

## Safety model

memsweep will **never** signal:

- this process and its ancestry (your current shell/session);
- the Claude Code job **supervisor** (the launcher parenting your job runtimes);
- any PID listed in `~/.claude/resource-guard.exempt`;
- the process tree of your *current* Claude session's job.

Destructive actions are confirmed in the UI, `pins.json` is **backed up** before
any edit, and `--reap --dry-run` lets you preview everything first.

## How "idle" is decided

A process is reapable when it's not protected, holds ≥ 20 MB, and either:

- has been below the CPU threshold for ≥ `--idle-min` minutes, **or**
- is a Claude job whose status is `done` / `blocked` / `failed` (a finished job
  still resident in RAM is idle by definition), **or**
- is a **stale** Claude runtime from an older-than-newest installed version.

## Development

```bash
pip install -e ".[dev]"
pytest -q
```

The parsing, classification, pins, and safety logic are unit-tested without
needing a live system; there's also a headless Textual mount test.

## License

MIT © Karthik Gowda
