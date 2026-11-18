# Patrol: one board for every machine

Always on (it is a command you run). `boobook patrol` visits every machine in your hosts list over ssh,
read-only, compares what it finds with the expect file (what *should* be running) and writes one page,
`patrol_out/board.md`: ⛔ act now / ⚠️ look / ✅ fine; exit code 0 / 1 / 2.

- One computer watching itself: `boobook up local …` and `boobook patrol`; no ssh needed.
- Your computer is off at night: the same patrol by cron on an always-on relay with a key that can only run the
  read-only probe ([relay.md](relay.md)).
- Extra patrol checks, off by default: [config.md](config.md), "Optional: deadlines, release, outside jobs,
  patrol checks".
- **Optional agent steward** (off by default): after each round one agent command of your choice reads the board
  and a written guide and files what it says; it can ask for a small set of checked repairs
  ([steward.md](steward.md)).
