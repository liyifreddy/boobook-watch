# Compute noise floor and the free-card table

Both are off by default (`noise.enabled`, `board.gpu_table`). Off, nothing changes.

## Who is on the card

The process list from `nvidia-smi` alone is not enough: on WSL and in many containers it lists **no GPU process at
all**, even while a foreign job holds memory and compute. So each watched card is checked two ways:

1. **Process list.** A listed process is *ours* when it is in the step's process group or carries this chain's
   `BOOBOOK_CHAIN` environment tag (children started with `setsid` keep the tag); *confirmed other* when it is
   visible on the machine and not ours; *unknown* when its PID is not visible here.
2. **Memory reconciliation.** `residual = used − noise.card_floor_mb − memory of all listed processes`.
   If `residual > noise.foreign_mem_mb`:
   - our step's processes were listed (or none of ours runs there) → **foreign** load: a yellow interval
     (`reasons[].kind = "foreign"`), the episodes it overlaps are marked;
   - our step runs on the card but nothing of it is listed → **unseen**: we cannot tell our memory from theirs.
     The interval has `kind = "unseen"`; overlapping episodes go to `unobserved`, never to `clean`, and the
     baseline built from them is `limited`.

Why these thresholds: `card_floor_mb` 500 covers the driver/context memory of an idle server card (desktop cards
idle near 1.9 GB: set ~2000). `foreign_mem_mb` 1024 is the smallest foreign job worth naming (a CUDA context alone is
a few hundred MB) and matches the "≥ 1 GB" rule used by hand on shared machines.

## Times nobody looked

A `gap` record is written when the watchdog was down (`watchdog down`), when nvidia-smi failed (`probe failed`) and
when two samples are further apart than `noise.gap_s` (default 3 × tick; `no samples`). `marks()` puts every episode
overlapping a gap into `unobserved`.

`marks()` result: `marked` (overlaps a foreign / slow interval) · `unobserved` (overlaps only gaps or unseen
intervals) · `unmatched` · `unknown_timing` · `clean`.

## Slow

The slow window and the baseline are per step and phase: a chain whose steps run different work is not compared
against another step's baseline.

## pmon

Per-process SM sampling (`nvidia-smi pmon`) is **not implemented**: the observation is recorded as `"off"`.
`require_pmon: true` only takes effect once pmon is sampled; it does not make every baseline `limited`.

## Free-card table (`board.gpu_table`)

One line per card from the probe's single sample (not an average): utilisation · memory · our chain/step (tagged
processes and running chains watching the card) · foreign load (listed processes not ours + unlisted residual
memory; or utilisation above `board.busy_util` with nothing of ours; a listed PID this machine cannot see is shown
as "unidentified", and counts as our step when one of our chains watches the card) · bad card. Bad cards come from the machine's
intake credential (`bad_gpus`; the probe data key `bad_gpus` or a chain status `intake.bad_gpus`). The last line is the
free-card count; bad cards never count as free.
