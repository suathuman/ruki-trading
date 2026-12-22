# RUKI

[![CI](https://github.com/suathuman/ruki-trading/actions/workflows/ci.yml/badge.svg)](https://github.com/suathuman/ruki-trading/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white)
![Lint: ruff](https://img.shields.io/badge/lint-ruff-D7FF64)

Ein ereignisgesteuertes Forschungssystem für Aktienmärkte. RUKI prüft Handelsideen mit Backtests und Placebo-Vergleichen, bevor sie handeln dürfen. Ein Risikomodul am Ende der Kette kann jede Order stoppen.

Seit dem 6. September 2026 läuft RUKI auf einem Demokonto mit virtuellem Geld. In dieser Phase wird die Technik geprüft (Verbindung, Wiederaufbau nach Abbrüchen, Abgleich mit dem Broker), nicht der Gewinn.

Projektseite: https://suathuman.ch/projekte/ruki/ · Türkische Dokumentation: [README.tr.md](README.tr.md) · Spezifikation (Türkisch): [ruki-proje-spesifikasyonu.md](ruki-proje-spesifikasyonu.md)

## Drei Regeln, im Code erzwungen

1. Das Risikomodul steht am Ende der Kette und hat ein absolutes Vetorecht. Eine Position entsteht nur über `RiskDecision.approved`; einen anderen Codeweg gibt es nicht.
2. Was das System selbst lernt oder vorschlägt, geht nie direkt in Betrieb: zuerst Backtest, dann statistische Schwelle, dann Schattenbetrieb.
3. Derselbe `evaluate()`-Code läuft im Backtest, im Testbetrieb und im echten Betrieb.

Dazu ein Not-Aus, der einen Absturz übersteht: Der Kill-Switch-Zustand liegt in einer Datei, der Bot liest sie bei jedem Durchlauf, und nur `scripts/control.py --reset "Notiz"` schaltet ihn wieder frei. Eine unlesbare Datei sperrt neue Einstiege, schließt aber keine Positionen. Ebenso überstehen Eigenkapital, Höchststand und Tages-/Wochenverluste einen Neustart, Gewinne und Verluste werden in die Kontowährung umgerechnet, und offene Verluste senken das Eigenkapital, das die Risikoprüfung sieht.

## Welche Strategie handeln darf, entscheidet die Messung

Gemessen wird gegen zufällig gewählte Einstiege unter denselben Bedingungen (Placebo). Begründung und Messwerte stehen als Kommentar in [`config/demo.yaml`](config/demo.yaml).

| Strategie | t gegen Placebo | Entscheid |
| --- | ---: | --- |
| Trendausbruch | −4,40 (15 Min.) / −2,36 (Tagesdaten 2018–2026) | abgeschaltet |
| Mean Reversion | −2,58 (15 Min.) / +6,22 (Tagesdaten) | eingeschaltet, Gewinn liegt fast ganz im Extrembereich, Hebel begrenzt |
| Kursdrift nach Quartalszahlen | +2,13 | eingeschaltet |
| Insiderkäufe mehrerer Personen | +2,06 | eingeschaltet als Kandidat; Bonferroni-Korrektur für 8 Signale nicht bestanden |

Auf dieser Seite stehen bewusst keine Renditezahlen. Was im Demobetrieb verdient oder verloren wird, ist keine Messung.

## Qualitätssicherung

- **3231 Tests** (pytest), ohne Netzwerk, Datenbank oder Broker-Zugang lauffähig. Testabdeckung 98 % (Orchestrator 98 %), in der CI mit einer Untergrenze von 70 % erzwungen.
- **CI bei jedem Push:** Lint (ruff), Typprüfung (mypy für `core`, `risk`, `execution` sowie die Forschungs- und Berichtsmodule), Tests mit Abdeckungsgrenze und eine Sicherheitsprüfung der Abhängigkeiten (pip-audit). Alle Schritte blockieren.
- **Fehler im Live-Pfad werden zuerst mit einem fehlschlagenden Test belegt** und erst dann behoben; jede Korrektur wird unabhängig gegengelesen. Beispiele aus dem [CHANGELOG](CHANGELOG.md): eine Order mit unklarem Ergebnis (Timeout, HTTP 5xx) wird nicht erneut gesendet, sondern als offen markiert, damit keine Position doppelt entsteht; ein vom Broker abgelehnter Schließauftrag wird nicht mehr als geschlossen verbucht.
- Zugangsdaten liegen nur in `.env` (nie im Repository); Laufzeitdaten des Demokontos werden nicht veröffentlicht. Siehe [SECURITY.md](SECURITY.md).

## Aufbau

- `src/` Datenanbindung, Signale, Strategien, Risikomodul, Orchestrator
- `scripts/` Daten laden, Backtests, Ereignisstudien (`run_event_study.py`, `run_pead_study.py`), Messung gegen Placebo (`measure_edge.py`)
- `tests/` 2653 Testfunktionen in 120 Dateien, darunter ein Test gegen Blick in die Zukunft
- `config/` Grundkonfiguration und Umgebungen (`demo`, `paper`, `live`)
- `docs/ARCHITECTURE.md` Architekturüberblick (englisch): Prozesse, Tick-Schleife, Live-Pfad, Datenfluss, Sicherheitsmechanismen

Technik: Python 3.12, PostgreSQL, Redis, Docker.

## Ausprobieren

```bash
python3.12 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
cp .env.example .env
docker compose up -d postgres redis
.venv/bin/alembic upgrade head
.venv/bin/python scripts/download_history.py --years 6
.venv/bin/python scripts/run_backtest.py --start 2021-01-01
.venv/bin/pytest
```

Für Daten der US-Börsenaufsicht SEC verlangt EDGAR einen User-Agent mit Kontaktadresse: `EDGAR_USER_AGENT` in `.env` setzen. Marktdaten und Laufzeitdaten (`data/`, `logs/`) sind nicht im Repository.

## Hinweis

Forschungs- und Lernprojekt. Keine Anlageberatung. Entwickelt mit Unterstützung von KI-Werkzeugen, vor allem Claude Code.

## Lizenz

Alle Rechte vorbehalten, siehe [LICENSE](LICENSE). Der Code ist zum Lesen und als Referenz veröffentlicht; jede andere Nutzung braucht eine schriftliche Erlaubnis.
