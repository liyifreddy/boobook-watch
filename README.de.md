# 🦉 boobook-watch

<p align="center">
  <img src="docs/img/boobook-banner.jpg" width="100%"
       alt="Ein kleiner australischer Boobook-Kauz wacht nachts über eine Reihe GPU-Schränke, Roboter reichen Kisten von Schrank zu Schrank weiter">
</p>

**Unbeaufsichtigte GPU-Jobketten laufen über Nacht weiter – und wenn sie stehen bleiben, weiß es jemand.**

🌐 [English](README.md) · [中文](README.zh-CN.md) · **Deutsch**

[![test](https://github.com/liyifreddy/boobook-watch/actions/workflows/test.yml/badge.svg)](https://github.com/liyifreddy/boobook-watch/actions/workflows/test.yml) [![PyPI](https://img.shields.io/pypi/v/boobook-watch)](https://pypi.org/project/boobook-watch/)

> Schnittstellen können sich noch ändern.
> Maßgeblich ist die englische Fassung.

boobook-watch ist für kleine Teams, die GPU-Maschinen mieten und mehrstufige Jobs (Daten erzeugen → trainieren →
evaluieren) laufen lassen, während niemand zuschaut. Ein einziges Ziel: **Eine Maschine darf nie unbemerkt leer
stehen und trotzdem Geld kosten.** Es nutzt nur die Python-Standardbibliothek (`pip install` installiert sonst nichts; auf
einer GPU-Maschine kopiert `boobook up` das Paket), standardmäßig wird nichts nach außen geschickt, und kein
Dienst muss erreichbar sein.

Entstanden ist es in einem mehrwöchigen Projekt, in dem Dutzende gemietete GPU-Maschinen rund um die Uhr
Evaluations- und Datenerzeugungsketten fuhren; die Regeln weiter unten zu übrig gebliebenen Prozessen, Neustarts, abgelehnten Plänen und
zur Bedienung stammen aus diesem Lauf.

## ✨ Was es kann

![Links ohne Kauz: ein Roboter schläft, ein gestürzter liegt allein, eine leere Maschine kostet in der Ecke weiter Geld. Rechts mit Kauz: der Gestürzte steht wieder, die Kisten wandern weiter, der leere Schrank ist aus](docs/img/boobook-before-after.jpg)

![Die sechs Funktionen](docs/img/boobook-features.de.jpg)

<!-- features:start (generated from docs/img/captions.json) -->

**Kern** (immer an):

- **Staffel** – Ein Schritt fertig, dann der nächste. [how-it-works.md](docs/how-it-works.md)
- **Selbsthilfe** – Absturz: nochmal, aufräumen, ausweichen. [recovery.md](docs/recovery.md)
- **Rundgang** – Eine Tafel für alle Maschinen. [patrol.md](docs/patrol.md) · [steward.md](docs/steward.md)

**Optional** (je ein Schalter, standardmäßig aus):

- **Kartencheck** – Neue Maschinen zuerst prüfen. [plan-schema.md](docs/plan-schema.md#intake-card-admission)
- **Fremde auf der Karte** – Sehen, wer sonst die GPU nutzt. [noise.md](docs/noise.md) · [snapshot.md](docs/snapshot.md)
- **Feierabend** – Pünktlich stoppen, per Flagge abschalten. [release.md](docs/release.md) · [config.md](docs/config.md#optional-deadlines-release-outside-jobs-patrol-checks-all-off-by-default)

<!-- features:end -->

Ausführlich (englisch): [docs/features-detail.md](docs/features-detail.md).

## 🧭 Einsatzformen

| Form | Einstieg | Wo es läuft |
|---|---|---|
| Erste Konfiguration | `boobook init [DIR]` (Assistent), `boobook doctor` | dein Rechner (übernimmt `display_tz` von dort) |
| Watchdog | `boobook box [--config C] start PLAN.json` | GPU-Maschine (Linux) |
| Starten + registrieren in einem Schritt | `boobook up HOST PLAN.json` (`HOST` = `local` für diesen Rechner) | dein Rechner |
| Rundgang | `boobook patrol` | dein Rechner (Linux / WSL / macOS) |
| Rundgang über Relay | `boobook relay round` (cron) | ein immer laufender kleiner Rechner |
| Tafel | `patrol_out/board.md`, `boobook board FILE [--timeline]` | überall |
| Snapshot | `boobook snapshot --out RUN/machine.json` | GPU-Maschine |
| Kartencheck | `boobook intake` | dein Rechner → GPU-Maschine |
| Auf das Ende einer Kette warten | `scripts/chain_done.sh WATCH_HOME CHAIN` | GPU-Maschine |

**Halte dein Deployment von diesem Code getrennt.** Deine `boobook.json`, die Expect-Datei (was laufen *soll*),
die Host-Liste und die Ausgabe des Rundgangs enthalten echte Maschinennamen: Leg sie in ein eigenes Verzeichnis
und zeige mit `--config` darauf. `examples/` enthält dieselben Dateien mit erfundenen Namen; der Datenschutztest
(`tests/test_privacy_scan.py`) durchsucht diesen Baum und muss grün bleiben.

## 🚀 Start in fünf Minuten (eine Linux-GPU-Maschine, ohne ssh)

```bash
pip install boobook-watch                 # Python ≥ 3.9, sonst wird nichts installiert
                                          # (aus einem Checkout dieses Repos: pip install .)
boobook init                              # erkennt GPU, Platten und Zeitzone, stellt ≤ 4 Fragen,
                                          # schreibt ~/boobook-deploy/ mit Konfiguration und einem Demo-Plan aus zwei Schritten
boobook up local ~/boobook-deploy/plans/hello.json   # startet den Watchdog und registriert die Kette als erwartet
boobook patrol                            # liest die Maschine und schreibt die Tafel; Exit-Code 0 / 1 / 2
cat ~/boobook-deploy/patrol_out/board.md  # die Kette während sie läuft, nach etwa zwei Minuten ALL_DONE
```

Was gerade passiert ist: Der Watchdog hat Schritt 1 ausgeführt, auf sein *Done-Flag* gewartet, geprüft, dass die
GPU frei ist, Schritt 2 ausgeführt und `ALL_DONE` geschrieben. Jetzt absichtlich kaputt machen – `boobook box stop
--chain hello`, oder ein Done-Flag löschen und neu starten – und den Rundgang laufen lassen: Die Tafel sagt, was
passiert ist und was du tun musst. Eine mit `box stop` angehaltene Kette gilt als von Hand gestoppt: Der
Rundgang erwartet sie nicht mehr (Details: [docs/operating.md](docs/operating.md)). Zeilen beendeter Ketten
entfernt `boobook expect prune` (vorher Sicherungskopie); `boobook doctor --host H` prüft das Deployment auf
einer Maschine ([docs/operating.md](docs/operating.md)). `boobook doctor` zeigt, was auf diesem Rechner geht (WSL und Container können
keine GPU-Prozesse auflisten).

**Eigene Jobs:** `plans/hello.json` kopieren, die Befehle in `cmd` eintragen und jeden mit
`&& touch "$BOOBOOK_DONE"` beenden (Exit-Code 0 allein zählt nicht als fertig).
**Mehr Maschinen:** ihre ssh-Aliase (die `Host`-Namen aus deiner eigenen `~/.ssh/config`; das Werkzeug speichert
keine Adressen, Ports oder Schlüssel) in `~/boobook-deploy/hosts.tsv` eintragen und `boobook up <alias> PLAN`
benutzen.
**Dein Rechner schläft nachts:** siehe `docs/relay.md` (fortgeschritten).
Jeder Befehl ist `boobook <command>`; die älteren Namen `boobook-<command>` funktionieren weiter.

## 🧪 Fehlerfälle auf einem Rechner ausprobieren

Übrig gebliebener Prozess, untätiger Schritt, Ausweichplan: `docs/try-local.md`.

## ⚙️ Konfiguration

Eine JSON-Datei (`docs/config.md`); Planformat in `docs/plan-schema.md`. Meldungen auf Englisch oder Chinesisch
(`lang`). Rauschboden und Tabelle freier Karten: `docs/noise.md`.
Optional, standardmäßig aus: Fristen, Freigabe per Markierung, externe Jobs einmal fortsetzen, zusätzliche
Rundgangsprüfungen (`docs/config.md`, „Optional: deadlines, release, outside jobs, patrol checks“).

**Zeit:** Du wählst eine IANA-Zone (`display_tz`; `boobook init` übernimmt die deines Rechners). Jede Maschine
zeigt und liest Zeiten in dieser Zone: `boobook-up` kopiert sie auf die Maschine, Zeiten ohne Offset
(`plan_end: "08:30"`) werden darin gelesen und einmal als absolute Zeit gespeichert, Dateien speichern
Epochensekunden oder ISO 8601 mit Offset, und eine Maschine, deren Uhr in einer anderen Zone läuft, meldet das
einmal in ihren Ereignissen.

## 🔔 Meldungen

Standard: nur Dateien (`events.log`, `status.json`, die Tafel). Optionale Kanäle, alle standardmäßig aus und
erst nach der Deduplizierung beliefert: Datei, E-Mail, wandb, Webhook (`docs/notify/`). Warum wir standardmäßig nichts
verschicken: `docs/design.md`, „Alerts“.

## 🛠️ Betrieb

Wie eine Kette aufgehängt, übergeben und beobachtet wird: `docs/how-it-works.md`. Betriebsregeln:
`docs/operating.md`. `boobook-done` und der optionale Agent-Steward: `docs/operating.md`, `docs/steward.md`.

Fünf Gewohnheiten aus dem langen Lauf und die eine Grenze, die kein Werkzeug auf der Maschine beheben kann:
`docs/operating.md`.

## Plattformen und Agenten

| Plattform | Rundgang (dein Rechner) | Watchdog (GPU-Maschine) |
|---|---|---|
| Linux | 🟡 Testsuite in der CI grün (Ubuntu, Python 3.9–3.13) | ✅ 2026-11: mehrtägige Läufe auf gemieteten Linux-GPU-Maschinen (Container), per ssh gestartet |
| WSL2 | ✅ 2026-11: entfernte GPU-Maschinen per ssh aus WSL2 überwacht | ✅ 2026-11: lokaler GPU-Test (eine Consumer-GPU); WSL kann keine GPU-Prozesse auflisten, `doctor` sagt das |
| macOS | 🟡 nur POSIX (ssh, flock); nicht getestet, keine CI | ❌ lokales `up` nur unter Linux |
| Natives Windows | ❌ benötigt `fcntl` und POSIX-Prozessgruppen; nutze WSL2 | ❌ ebenso |

✅ getestet (Nachweis) · 🟡 abgeleitet (Begründung) · ❌ nicht unterstützt · ❔ nicht getestet. „CI“ bedeutet einen von GitHub gehosteten Runner, kein echtes Gerät dieser Art.

boobook selbst hängt von keinem Code-Agenten ab. Der optionale Steward führt einen konfigurierten Befehl aus (Beispiele für `opencode run` und `claude -p` in [docs/steward.md](docs/steward.md)); welche Agenten tatsächlich als Steward liefen: ❔.

## ✅ Tests

```bash
python3 -m unittest discover -s tests -t tests
bash tests/selftest_1111/run_all.sh   # Selbsttests für Neustart / Vorprüfung / Absturz-Wiederholung (Meldungen auf Chinesisch)
python3 tools/privacy_scan.py         # muss 0 Funde melden, bevor irgendetwas veröffentlicht wird
```
Die Tests laufen offline auf einem Linux-Rechner, brauchen keine GPU und nutzen die Beispielkonfiguration; ssh /
scp werden durch Attrappen ersetzt. Sie halten die Designgrenzen fest: Die Sonde liest nur, das Relay vertraut nur
Endzuständen, der Relay-Schlüssel verweigert alles außer der Sonde, übrig gebliebene Prozesse werden beseitigt,
und der Baum enthält keine privaten Daten.

**Was die lokalen Tests nicht abdecken:** echtes `nvidia-smi`, echtes ssh / scp, PID-Namensräume in Containern,
Abschaltungen durch den Anbieter und einen Relay-Rundgang übers Netz. **Bisher auf echten Maschinen ausprobiert:** zwei
gemietete Container-Maschinen mit je einer GPU (eine NVIDIA L40S, eine L40). Auf der ersten lief eine per ssh mit
`boobook up` gestartete Kette aus zwei Schritten bis ALL_DONE, `boobook box stop` stoppte eine Kette innerhalb einer
Runde, die Tafel des Rundgangs über ssh und ihre Tabelle freier Karten passten zur Maschine, GPU-Speicher unter Host-PIDs,
die der Container nicht sieht, wurde als nicht zugeordnet angezeigt, und der Kartencheck bestand 4/4; auf der zweiten
bestanden der Hardware-Teil des Kartenchecks und ein 60-Sekunden-CUDA-Lasttest. Noch nicht ausprobiert: ein Relay-Rundgang übers
Netz, eine Abschaltung durch den Anbieter, viele Maschinen zugleich. Bevor du dem Release eine ganze Flotte
anvertraust, lass eine vollständige Kette auf einer deiner Maschinen und einen Relay-Rundgang dagegen laufen.

## ⚠️ Grenzen

- Watchdog: nur Linux (`fcntl`, `/proc`, `setsid`). Rundgang: jedes POSIX-System mit ssh.
- GPU-Auslesen: NVIDIA (`nvidia-smi`) oder keins; andere Hersteller brauchen ein Backend.
- In Containern können GPU-PIDs zum Namensraum des Hosts gehören; solcher Speicher erscheint als „nicht
  zugeordnet“ und zählt nicht als Konkurrenz, solange eine deiner Ketten diese Karte bewacht. GPU-Speicher wird
  pro Karte beurteilt.
- Abschalten kann es eine Maschine nur, wenn du ihm einen Befehl gibst (`on_chain_end`).
- Die Module Kartencheck und Rauschboden haben unabhängige Code-Reviews hinter sich; auf echten Maschinen lief der
  Kartencheck auf den beiden Maschinen oben, der Rauschboden sah nur eine Karte, auf der er keine Basislinie setzen
  konnte (markiert als „unseen“).

## Verwandte Werkzeuge

Vier kleine Werkzeuge aus demselben Arbeitsablauf. Jedes funktioniert für sich allein.

- [wombat-gate](https://github.com/liyifreddy/wombat-gate): reiht Git-Commits von Agenten ein, die sich einen Arbeitsbaum teilen; jeder Commit ist auf benannte Pfade beschränkt.
- [dingo-pack](https://github.com/liyifreddy/dingo-pack): lässt schwere Jobs auf einer Maschine unter Speichergrenzen zu und meldet Prozesse, die im Kernel hängen.
- [boobook-watch](https://github.com/liyifreddy/boobook-watch) (dieses Repo): hält unbeaufsichtigte GPU-Jobketten auf gemieteten Maschinen am Laufen und sagt Bescheid, wenn eine stehen bleibt.
- [shepherd-dispatch](https://github.com/liyifreddy/shepherd-dispatch): führt mehrere CLI-Coding-Agenten in tmux von einem Operator-Agenten aus, mit Posteingang und Fortsetzen nach Neustarts.

## 📄 Lizenz

MIT, siehe [LICENSE](LICENSE).
