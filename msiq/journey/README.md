# msiq project — preserved journey

Everything from the first "analyze my folder" message through v4, the converter,
the cmus-style player, and the final segfault debug — saved so it survives
reinstalls and can be resumed with the same context.

## What's in here

- `conversation.md` — the **entire conversation** in readable Markdown (your messages,
  assistant replies, and the auto-compaction summary), with timestamps.
- `tool_log.md` — compact index of every tool invocation.
- `metrics.md` — fidelity progression v1→v4, the `.msiq` format spec, key techniques.
- `opencode-session.db` — self-contained SQLite backup of the OpenCode session DB
  (checkpointed, so it includes the WAL state).
- `source/` — final `msiq_encode.py`, `convert_tui.py`, `tui.py`, and `tui_legacy.py`.
- `songs/` — the Pump It progression: `pump_it.msiq`, `pump_it_daw.msiq`, v2, v3, v4.

## How to resume with this same AI

Open a new OpenCode session in `/home/arch/msiq` and say:

> Read `~/msiq/journey/README.md`, `~/msiq/journey/metrics.md`, and
> `~/msiq/journey/conversation.md`, then continue this project as the same
> assistant with the same style, knowledge, and history.

That restores the full context in any future model/session.

## How to restore the exact OpenCode session (optional)

1. Quit OpenCode completely.
2. Back up current `~/.local/share/opencode/opencode.db*` somewhere safe.
3. Copy `journey/opencode-session.db` to `~/.local/share/opencode/opencode.db`
   and delete `opencode.db-wal` and `opencode.db-shm` in that directory.
4. Launch OpenCode; session `ses_d39a671f5ffeWlzqYmxA8iQn0r` (`clever-moon`) will
   be there with the entire message history intact.

Session details: model `opencode/big-pickle`, date 2026-12-30 11:48,
message counts: assistant=210, compaction=1, idle=18, synthetic=2, user=18, tool calls: 199.

## Tip

Keep this `journey` folder (or a copy) on an external drive or cloud —
`~/.local/share/opencode` can be wiped by a reinstall, while plain Markdown lives forever.
