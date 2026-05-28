# 📈 Depot-Tracker

Selbst-gehosteter Web-Server zum Verwalten deines Wertpapier-Depots.
Trage Aktien & ETFs ein → bekommst **Gesamtwert, Gewinn/Verlust und Rendite**,
inkl. Sparziel-Fortschritt und optionalem Live-Kursabruf.

Beim ersten Start ist dein aktuelles ING-Depot bereits eingetragen
(Gesamtwert 218.450,00 € / +9,05 %).

## Start

```bash
pip install -r requirements.txt      # Flask (yfinance optional)
python app.py
```

Dann im Browser öffnen: **http://127.0.0.1:5000**

Die Daten liegen in `depot.db` (SQLite) im selben Ordner – die kannst du sichern
oder löschen (beim nächsten Start wird neu mit dem ING-Depot geseedet).

## Im Netzwerk / auf dem Heimserver erreichbar machen

In `app.py` ganz unten:

```python
app.run(host="0.0.0.0", port=5000)   # statt 127.0.0.1
```

Dann von anderen Geräten via `http://<server-ip>:5000` erreichbar.
Für Dauerbetrieb hinter einem richtigen WSGI-Server (gunicorn/waitress) laufen lassen:

```bash
pip install waitress
waitress-serve --listen=0.0.0.0:5000 app:app
```

## Funktionen

| Funktion | Beschreibung |
|---|---|
| **Position hinzufügen** | Name, Art (Aktie/ETF), ISIN, Ticker, Stücke, Einstandskurs, aktueller Kurs |
| **Bearbeiten** | Stift-Symbol (✎) in der Zeile klappt das Bearbeitungsformular auf |
| **Löschen** | ✕-Symbol |
| **Sparziel** | Zielbetrag + Datum; Fortschrittsbalken + verbleibende Tage |
| **Kurse aktualisieren** | holt Live-Kurse für alle Positionen mit hinterlegtem Yahoo-Ticker |

## Live-Funktionen (neu)

- **Auto-Refresh alle 5 Minuten** – serverseitig per Hintergrund-Thread. Holt die
  Live-Kurse und schreibt einen Verlaufs-Snapshot, **auch wenn kein Browser offen ist**.
  Der Button „Jetzt aktualisieren" macht das sofort. Intervall in `app.py` über
  `REFRESH_SECONDS` änderbar.
- **Verlaufs-Graph** – zeigt die Entwicklung von **Rendite (%)** oder **Gewinn (€)**,
  umschaltbar. Linien für das **Gesamtdepot** und **jede einzelne Position**;
  einzelne Linien per Klick in der Legende aus-/einblenden.
- **Zeitbereiche**: **Stunden** (24 h, alle Punkte), **Tage** (30 T, stündlich),
  **Wochen** (~16 Wo, täglich), **Monate** (~24 Mon, täglich).

Der Verlauf füllt sich ab dem ersten Start nach und nach – je länger das Tool läuft,
desto aussagekräftiger die Kurven. Die Verlaufsdaten liegen in der Tabelle `history`
in `depot.db`.

> Hinweis zum Betrieb: Bei einem WSGI-Server mit **einem** Prozess (z. B.
> `waitress-serve app:app`) läuft der Auto-Refresh genau einmal. Bei mehreren
> Worker-Prozessen (gunicorn `-w >1`) würde der Snapshot mehrfach geschrieben –
> dann mit `-w 1` starten.

## Live-Kurse (Ticker)

Hinterlegst du pro Position einen **Yahoo-Finance-Ticker**, holt der Button
„Kurse aktualisieren" den aktuellen Kurs automatisch:

| Wertpapier | Ticker |
|---|---|
| Eli Lilly | `LLY` |
| iShares Core MSCI World | `EUNL.DE` |
| Xtrackers MSCI World Swap 1C | `XDWD.DE` |

Ticker findest du auf finance.yahoo.com – deutsche Börsenplätze enden meist auf
`.DE` (Xetra) oder `.F` (Frankfurt). Ohne Ticker bleibt der Kurs einfach manuell.

> Hinweis: yfinance nutzt eine inoffizielle Yahoo-Schnittstelle – mal robust,
> mal zickig. Für ein verlässliches Depot ist der manuelle Kurs (oder der
> ING-CSV-Export) immer die Rückfallebene.

## In VSCode einchecken (pushen)

1. `depot-tracker.zip` entpacken.
2. In VSCode: **Datei → Ordner öffnen…** → den entpackten Ordner `depot-tracker` wählen.
   (Der Ordner enthält bereits ein fertiges Git-Repo mit erstem Commit auf Branch `main`
   und gesetztem Remote – VSCode erkennt das automatisch.)
3. Links auf das **Source-Control-Symbol** (Verzweigungs-Icon) klicken.
4. Oben/unten auf **„Changes synchronisieren"** bzw. den **Push-Pfeil ↑** klicken.
5. VSCode fragt einmalig nach GitHub-Anmeldung → im Browser bestätigen. Fertig.

> Falls VSCode meldet, der Branch habe keinen Upstream: „Publish Branch" wählen –
> das pusht `main` zum Remote `origin`.

Alternativ im Terminal (VSCode → Terminal → Neues Terminal):

```bash
git push -u origin main
```
