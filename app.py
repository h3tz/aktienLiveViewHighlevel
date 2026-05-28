#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Depot-Tracker (Live)
====================
Selbst-gehosteter Web-Server fuer dein Wertpapier-Depot.

Neu in dieser Version:
  * Auto-Refresh alle 5 Minuten (serverseitig, laeuft auch ohne offenen Browser):
    holt Live-Kurse und speichert einen Verlaufs-Snapshot.
  * Verlaufs-Graph: Entwicklung von Rendite (%) bzw. Gewinn (EUR),
    Gesamtdepot + einzelne Positionen, Zeitbereiche Stunden/Tage/Wochen/Monate.

Start:
    pip install -r requirements.txt
    python app.py
    -> http://127.0.0.1:5000
"""

import os
import time
import threading
import sqlite3
from datetime import datetime, date
from contextlib import closing

from flask import (
    Flask, g, request, redirect, url_for, jsonify,
    render_template_string, flash
)

# ---------------------------------------------------------------------------
# Konfiguration
# ---------------------------------------------------------------------------
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "depot.db")
REFRESH_SECONDS = 300          # Auto-Refresh-Intervall (5 Minuten)

app = Flask(__name__)
app.secret_key = "depot-tracker-local"

try:
    import yfinance as yf
    HAS_YF = True
except Exception:
    HAS_YF = False

# Zeitbereiche fuer den Graph: window = sichtbares Zeitfenster (s),
# bucket = Zusammenfassung (s); 0 = alle Punkte (roh).
RANGES = {
    "hours":  {"window": 24 * 3600,            "bucket": 0},
    "days":   {"window": 30 * 24 * 3600,       "bucket": 3600},      # stuendlich
    "weeks":  {"window": 16 * 7 * 24 * 3600,   "bucket": 24 * 3600}, # taeglich
    "months": {"window": 24 * 30 * 24 * 3600,  "bucket": 24 * 3600}, # taeglich
}


# ---------------------------------------------------------------------------
# Datenbank
# ---------------------------------------------------------------------------
def connect():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    return c


def get_db():
    if "db" not in g:
        g.db = connect()
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    fresh = not os.path.exists(DB_PATH)
    with closing(connect()) as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS positions (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            name          TEXT    NOT NULL,
            kind          TEXT    NOT NULL DEFAULT 'ETF',
            isin          TEXT,
            ticker        TEXT,
            shares        REAL    NOT NULL,
            buy_price     REAL    NOT NULL,
            current_price REAL    NOT NULL,
            updated_at    TEXT
        );
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY, value TEXT
        );
        CREATE TABLE IF NOT EXISTS history (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            ts          TEXT NOT NULL,
            position_id INTEGER,          -- NULL = Gesamtdepot
            label       TEXT,
            value       REAL, cost REAL, gain REAL, pct REAL
        );
        CREATE INDEX IF NOT EXISTS idx_history_ts ON history(ts);
        """)
        db.commit()

        if db.execute("SELECT COUNT(*) c FROM settings").fetchone()["c"] == 0:
            db.executemany(
                "INSERT INTO settings(key,value) VALUES(?,?)",
                [("goal_amount", "300000"), ("goal_date", "2027-02-01"), ("currency", "EUR")]
            )
            db.commit()

        if fresh:
            now = datetime.now().isoformat(timespec="seconds")
            seed = [
                ("ELI LILLY",                   "Aktie", "US5324571083", "LLY",     3,         926.540000, 929.700000),
                ("iShares III Core MSCI World", "ETF",   "IE00B4L5Y983", "EUNL.DE", 798.17925, 112.177371, 122.860000),
                ("KraneShares Global Hum.Emb.", "ETF",   "",             "",        175,       28.624343,  28.120000),
                ("Xtrackers MSCI World Swap 1C","ETF",   "LU0274208692", "XDWD.DE", 855.15788, 120.449747, 131.760000),
            ]
            db.executemany("""
                INSERT INTO positions
                  (name,kind,isin,ticker,shares,buy_price,current_price,updated_at)
                VALUES (?,?,?,?,?,?,?,?)
            """, [(n, k, i, t, s, b, c, now) for (n, k, i, t, s, b, c) in seed])
            db.commit()


def get_setting(key, default=None):
    row = get_db().execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key, value):
    db = get_db()
    db.execute("INSERT INTO settings(key,value) VALUES(?,?) "
               "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))
    db.commit()


# ---------------------------------------------------------------------------
# Berechnung / Snapshots / Kursabruf (eigene Verbindung -> threadsafe)
# ---------------------------------------------------------------------------
def _metrics(shares, buy, cur):
    cost = shares * buy
    val = shares * cur
    gain = val - cost
    pct = (gain / cost * 100) if cost else 0.0
    return cost, val, gain, pct


def load_positions(db=None):
    db = db or get_db()
    rows = db.execute("SELECT * FROM positions ORDER BY kind DESC, name").fetchall()
    out = []
    for r in rows:
        cost, val, gain, pct = _metrics(r["shares"], r["buy_price"], r["current_price"])
        out.append({**dict(r), "cost": cost, "value": val, "gain": gain, "pct": pct})
    return out


def portfolio_summary(positions):
    cost = sum(p["cost"] for p in positions)
    value = sum(p["value"] for p in positions)
    gain = value - cost
    pct = (gain / cost * 100) if cost else 0.0
    return {"cost": cost, "value": value, "gain": gain, "pct": pct}


def refresh_prices(db=None):
    """Holt Live-Kurse fuer Positionen mit Yahoo-Ticker. Gibt (ok, fail) zurueck."""
    if not HAS_YF:
        return 0, 0
    own = db is None
    db = db or connect()
    ok = fail = 0
    try:
        for r in db.execute("SELECT id,ticker FROM positions WHERE ticker != ''").fetchall():
            try:
                fi = yf.Ticker(r["ticker"]).fast_info
                price = fi.get("last_price") or fi.get("lastPrice")
                price = float(price) if price else 0.0
                if price > 0:
                    db.execute("UPDATE positions SET current_price=?, updated_at=? WHERE id=?",
                               (price, datetime.now().isoformat(timespec="seconds"), r["id"]))
                    ok += 1
                else:
                    fail += 1
            except Exception:
                fail += 1
        db.commit()
    finally:
        if own:
            db.close()
    return ok, fail


def record_snapshot(db=None):
    """Schreibt fuer jede Position + Gesamtdepot eine Verlaufszeile mit gleichem Zeitstempel."""
    own = db is None
    db = db or connect()
    try:
        ts = datetime.now().isoformat(timespec="seconds")
        rows = db.execute("SELECT * FROM positions").fetchall()
        tc = tv = 0.0
        for r in rows:
            cost, val, gain, pct = _metrics(r["shares"], r["buy_price"], r["current_price"])
            tc += cost; tv += val
            db.execute("INSERT INTO history(ts,position_id,label,value,cost,gain,pct) "
                       "VALUES(?,?,?,?,?,?,?)", (ts, r["id"], r["name"], val, cost, gain, pct))
        tg = tv - tc
        tp = (tg / tc * 100) if tc else 0.0
        db.execute("INSERT INTO history(ts,position_id,label,value,cost,gain,pct) "
                   "VALUES(?,?,?,?,?,?,?)", (ts, None, "Gesamt", tv, tc, tg, tp))
        db.commit()
    finally:
        if own:
            db.close()


# ---------------------------------------------------------------------------
# Hintergrund-Thread: alle REFRESH_SECONDS Kurse holen + Snapshot
# ---------------------------------------------------------------------------
_bg_started = False
_bg_lock = threading.Lock()


def _background_loop():
    while True:
        try:
            refresh_prices()
            record_snapshot()
        except Exception as e:
            print("[bg] Fehler:", e)
        time.sleep(REFRESH_SECONDS)


def start_background():
    global _bg_started
    with _bg_lock:
        if _bg_started:
            return
        _bg_started = True
    threading.Thread(target=_background_loop, daemon=True).start()
    print(f"[bg] Auto-Refresh aktiv: alle {REFRESH_SECONDS // 60} Minuten")


# ---------------------------------------------------------------------------
# Formatierung (deutsch: 1.234,56)
# ---------------------------------------------------------------------------
def _de(n, dec=2):
    return f"{n:,.{dec}f}".replace(",", "X").replace(".", ",").replace("X", ".")

@app.template_filter("eur")
def f_eur(n): return _de(n, 2) + " €"
@app.template_filter("num")
def f_num(n, dec=2): return _de(n, dec)
@app.template_filter("pct")
def f_pct(n): return ("+" if n >= 0 else "") + _de(n, 2) + " %"
@app.template_filter("signed")
def f_signed(n): return ("+" if n >= 0 else "") + _de(n, 2) + " €"


# ---------------------------------------------------------------------------
# Routen: Seite
# ---------------------------------------------------------------------------
@app.route("/")
def index():
    positions = load_positions()
    summary = portfolio_summary(positions)
    for p in positions:
        p["weight"] = (p["value"] / summary["value"] * 100) if summary["value"] else 0

    goal_amount = float(get_setting("goal_amount", "0") or 0)
    goal_date = get_setting("goal_date", "")
    saved = summary["value"]
    remaining = max(goal_amount - saved, 0)
    progress = (saved / goal_amount * 100) if goal_amount else 0
    days_left = None
    if goal_date:
        try:
            days_left = (date.fromisoformat(goal_date) - date.today()).days
        except ValueError:
            pass

    return render_template_string(
        TEMPLATE, positions=positions, summary=summary,
        goal_amount=goal_amount, goal_date=goal_date, saved=saved,
        remaining=remaining, progress=min(progress, 100), progress_raw=progress,
        days_left=days_left, has_yf=HAS_YF,
        refresh_min=REFRESH_SECONDS // 60,
        now=datetime.now().strftime("%d.%m.%Y %H:%M:%S"))


# ---------------------------------------------------------------------------
# Routen: CRUD
# ---------------------------------------------------------------------------
def _f(name, default=""):
    return request.form.get(name, default).strip()

def _num(name):
    if name == "goal_amount":
        return float(request.form[name].replace(".", "").replace(",", "."))
    return float(request.form[name].replace(",", "."))


@app.route("/add", methods=["POST"])
def add():
    try:
        get_db().execute("""INSERT INTO positions
            (name,kind,isin,ticker,shares,buy_price,current_price,updated_at)
            VALUES (?,?,?,?,?,?,?,?)""",
            (_f("name"), _f("kind", "ETF"), _f("isin"), _f("ticker"),
             _num("shares"), _num("buy_price"), _num("current_price"),
             datetime.now().isoformat(timespec="seconds")))
        get_db().commit()
        record_snapshot(get_db())
        flash(f"„{_f('name')}“ hinzugefügt.", "ok")
    except (KeyError, ValueError):
        flash("Eingabe unvollständig oder ungültig.", "err")
    return redirect(url_for("index"))


@app.route("/update/<int:pid>", methods=["POST"])
def update(pid):
    try:
        get_db().execute("""UPDATE positions SET
            name=?,kind=?,isin=?,ticker=?,shares=?,buy_price=?,current_price=?,updated_at=?
            WHERE id=?""",
            (_f("name"), _f("kind", "ETF"), _f("isin"), _f("ticker"),
             _num("shares"), _num("buy_price"), _num("current_price"),
             datetime.now().isoformat(timespec="seconds"), pid))
        get_db().commit()
        flash("Position aktualisiert.", "ok")
    except (KeyError, ValueError):
        flash("Aktualisierung fehlgeschlagen.", "err")
    return redirect(url_for("index"))


@app.route("/delete/<int:pid>", methods=["POST"])
def delete(pid):
    get_db().execute("DELETE FROM positions WHERE id=?", (pid,))
    get_db().commit()
    flash("Position gelöscht.", "ok")
    return redirect(url_for("index"))


@app.route("/goal", methods=["POST"])
def goal():
    try:
        set_setting("goal_amount", _num("goal_amount"))
        set_setting("goal_date", _f("goal_date"))
        flash("Sparziel gespeichert.", "ok")
    except (KeyError, ValueError):
        flash("Sparziel ungültig.", "err")
    return redirect(url_for("index"))


# ---------------------------------------------------------------------------
# Routen: JSON-APIs (fuer Live-Aktualisierung ohne Seitenneuladen)
# ---------------------------------------------------------------------------
@app.route("/api/tick", methods=["POST"])
def api_tick():
    """Sofort-Aktualisierung: Kurse holen + Snapshot schreiben."""
    ok, fail = refresh_prices(get_db())
    record_snapshot(get_db())
    return jsonify({"ok": True, "fetched": ok, "failed": fail, "has_yf": HAS_YF})


@app.route("/api/state")
def api_state():
    positions = load_positions()
    summary = portfolio_summary(positions)
    for p in positions:
        p["weight"] = (p["value"] / summary["value"] * 100) if summary["value"] else 0
    saved = summary["value"]
    goal_amount = float(get_setting("goal_amount", "0") or 0)
    progress = (saved / goal_amount * 100) if goal_amount else 0

    last = get_db().execute("SELECT MAX(ts) m FROM history").fetchone()["m"]
    next_in = REFRESH_SECONDS
    if last:
        elapsed = datetime.now().timestamp() - datetime.fromisoformat(last).timestamp()
        next_in = max(0, int(REFRESH_SECONDS - elapsed))

    return jsonify({
        "stand": datetime.now().strftime("%H:%M:%S"),
        "next_in": next_in,
        "summary": {
            "value": f_eur(summary["value"]), "cost": f_eur(summary["cost"]),
            "gain": f_signed(summary["gain"]), "pct": f_pct(summary["pct"]),
            "gain_pos": summary["gain"] >= 0, "pct_pos": summary["pct"] >= 0,
        },
        "goal": {
            "saved": f_eur(saved), "remaining": f_eur(max(goal_amount - saved, 0)),
            "progress": min(progress, 100), "progress_txt": _de(progress, 1) + " %",
        },
        "positions": [{
            "id": p["id"], "kurs": f_eur(p["current_price"]), "value": f_eur(p["value"]),
            "gain": f_signed(p["gain"]), "pct": f_pct(p["pct"]),
            "weight": _de(p["weight"], 1) + " %",
            "gain_pos": p["gain"] >= 0,
        } for p in positions],
    })


@app.route("/api/history")
def api_history():
    range_key = request.args.get("range", "hours")
    metric = request.args.get("metric", "pct")  # 'pct' oder 'gain'
    if metric not in ("pct", "gain"):
        metric = "pct"
    cfg = RANGES.get(range_key, RANGES["hours"])
    cutoff = datetime.now().timestamp() - cfg["window"]

    rows = get_db().execute(
        "SELECT ts,position_id,label,gain,pct FROM history ORDER BY ts").fetchall()

    snaps, label_by_key, key_order = {}, {}, []
    for r in rows:
        e = datetime.fromisoformat(r["ts"]).timestamp()
        if e < cutoff:
            continue
        key = "total" if r["position_id"] is None else str(r["position_id"])
        snaps.setdefault(r["ts"], {})[key] = r[metric]
        if key not in label_by_key and key != "total":
            key_order.append(key)
        label_by_key[key] = r["label"]

    ts_sorted = sorted(snaps.keys())
    bucket = cfg["bucket"]
    if bucket > 0 and ts_sorted:
        chosen = {}
        for ts in ts_sorted:
            b = int(datetime.fromisoformat(ts).timestamp() // bucket)
            chosen[b] = ts                      # letzter Punkt je Bucket
        ts_sorted = [chosen[b] for b in sorted(chosen)]

    def fmt(ts):
        dt = datetime.fromisoformat(ts)
        if range_key == "hours":
            return dt.strftime("%H:%M")
        if range_key == "days":
            return dt.strftime("%d.%m %H:%M")
        return dt.strftime("%d.%m.%y")

    keys = (["total"] if "total" in label_by_key else []) + key_order
    series = []
    for k in keys:
        data = [round(snaps[ts][k], 2) if k in snaps[ts] else None for ts in ts_sorted]
        if any(v is not None for v in data):
            series.append({"key": k, "name": label_by_key.get(k, k), "data": data})

    return jsonify({"labels": [fmt(t) for t in ts_sorted], "series": series, "metric": metric})


# ---------------------------------------------------------------------------
# Template
# ---------------------------------------------------------------------------
TEMPLATE = r"""
<!DOCTYPE html><html lang="de"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Depot-Tracker</title>
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js"></script>
<style>
  :root{--bg:#0b0f17;--card:#141b27;--card2:#1b2433;--line:#26303f;--txt:#e6edf5;
    --mut:#8a97a8;--acc:#00d4aa;--acc2:#38bdf8;--green:#34d399;--red:#f87171;--amber:#f59e0b}
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--txt);
    font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;line-height:1.45}
  .wrap{max-width:1100px;margin:0 auto;padding:24px 18px 64px}
  h1{font-size:24px;margin:0 0 2px}.sub{color:var(--mut);font-size:13px}
  .bartop{display:flex;justify-content:space-between;align-items:center;margin-bottom:18px;gap:10px;flex-wrap:wrap}
  .live{display:inline-flex;align-items:center;gap:7px;font-size:12px;color:var(--mut)}
  .dot{width:8px;height:8px;border-radius:50%;background:var(--green);box-shadow:0 0 0 0 rgba(52,211,153,.6);animation:pulse 2s infinite}
  @keyframes pulse{0%{box-shadow:0 0 0 0 rgba(52,211,153,.5)}70%{box-shadow:0 0 0 8px rgba(52,211,153,0)}100%{box-shadow:0 0 0 0 rgba(52,211,153,0)}}
  .cards{display:grid;grid-template-columns:repeat(4,1fr);gap:14px;margin-bottom:22px}
  .card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px}
  .card .lbl{color:var(--mut);font-size:12px;text-transform:uppercase;letter-spacing:.6px}
  .card .val{font-size:26px;font-weight:600;margin-top:6px}
  .green{color:var(--green)}.red{color:var(--red)}.mut{color:var(--mut)}
  .goal,.panel,.chartbox{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:18px;margin-bottom:22px}
  .bar{height:12px;background:var(--card2);border-radius:8px;overflow:hidden;margin:10px 0 8px}
  .bar>span{display:block;height:100%;background:linear-gradient(90deg,var(--acc),var(--acc2));border-radius:8px;transition:width .4s}
  .goal .row{display:flex;justify-content:space-between;font-size:13px;color:var(--mut);flex-wrap:wrap;gap:6px}
  table{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);border-radius:14px;overflow:hidden;margin-bottom:8px}
  th,td{padding:11px 12px;text-align:right;font-size:14px;border-bottom:1px solid var(--line)}
  th{color:var(--mut);font-weight:500;font-size:12px;text-transform:uppercase;letter-spacing:.4px}
  td:first-child,th:first-child{text-align:left}tr:last-child td{border-bottom:none}
  .grp td{background:var(--card2);color:var(--mut);font-weight:600;text-transform:uppercase;font-size:12px;letter-spacing:.5px}
  .name{font-weight:600}.isin{color:var(--mut);font-size:11px}
  .tot td{font-weight:700;background:var(--card2);font-size:15px}
  .btn{background:var(--acc);color:#04221c;border:none;padding:9px 16px;border-radius:9px;font-weight:600;cursor:pointer;font-size:14px}
  .btn.ghost{background:transparent;color:var(--txt);border:1px solid var(--line)}
  .btn.sm{padding:5px 10px;font-size:12px}.btn.danger{background:transparent;color:var(--red);border:1px solid #3a2330}
  .btn.on{background:var(--acc2);color:#04221c;border-color:var(--acc2)}
  .actions{display:flex;gap:6px;justify-content:flex-end}
  details.edit summary{list-style:none;cursor:pointer}details.edit summary::-webkit-details-marker{display:none}
  .panel h3,.chartbox h3{margin:0 0 14px;font-size:16px}
  .form-grid{display:grid;grid-template-columns:2fr 1fr 1.4fr 1fr 1fr 1fr auto;gap:10px;align-items:end}
  label{display:block;font-size:11px;color:var(--mut);margin-bottom:4px;text-transform:uppercase;letter-spacing:.4px}
  input,select{width:100%;background:var(--bg);border:1px solid var(--line);color:var(--txt);padding:9px 10px;border-radius:8px;font-size:14px}
  input:focus,select:focus{outline:none;border-color:var(--acc)}
  .flash{padding:11px 14px;border-radius:10px;margin-bottom:14px;font-size:14px}
  .flash.ok{background:#0e2a23;color:var(--green);border:1px solid #1d4a3c}
  .flash.err{background:#2a1417;color:var(--red);border:1px solid #4a1d24}
  .editrow td{background:#0e1521;padding:14px}
  .editform{display:grid;grid-template-columns:2fr 1fr 1.4fr 1fr .8fr 1fr 1fr auto;gap:8px;align-items:end}
  .ctrls{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:12px}
  .seg{display:flex;gap:6px;flex-wrap:wrap}
  .canvas-wrap{position:relative;height:340px}
  @media(max-width:900px){.cards{grid-template-columns:repeat(2,1fr)}.form-grid,.editform{grid-template-columns:1fr 1fr}table{font-size:12px}th,td{padding:8px}.canvas-wrap{height:280px}}
</style></head><body><div class="wrap">

  <div class="bartop">
    <div>
      <h1>📈 Depot-Tracker</h1>
      <div class="sub">Stand <span id="stand">{{ now }}</span> · {{ positions|length }} Positionen</div>
    </div>
    <div style="display:flex;align-items:center;gap:14px;flex-wrap:wrap">
      <span class="live"><span class="dot"></span>Auto-Refresh alle {{ refresh_min }} Min · nächste in <b id="countdown">–:––</b></span>
      <button class="btn ghost" id="btnRefresh" type="button">⟳ Jetzt aktualisieren</button>
    </div>
  </div>

  {% with msgs = get_flashed_messages(with_categories=true) %}
    {% for cat,msg in msgs %}<div class="flash {{ cat }}">{{ msg }}</div>{% endfor %}
  {% endwith %}

  <div class="cards">
    <div class="card"><div class="lbl">Gesamtwert</div><div class="val" id="s-value">{{ summary.value|eur }}</div></div>
    <div class="card"><div class="lbl">Einstandswert</div><div class="val mut" id="s-cost">{{ summary.cost|eur }}</div></div>
    <div class="card"><div class="lbl">Gewinn / Verlust</div><div class="val {{ 'green' if summary.gain>=0 else 'red' }}" id="s-gain">{{ summary.gain|signed }}</div></div>
    <div class="card"><div class="lbl">Rendite</div><div class="val {{ 'green' if summary.pct>=0 else 'red' }}" id="s-pct">{{ summary.pct|pct }}</div></div>
  </div>

  <!-- Verlaufs-Graph -->
  <div class="chartbox">
    <h3>📊 Verlauf</h3>
    <div class="ctrls">
      <div class="seg" id="rangeSeg">
        <button class="btn ghost sm" data-range="hours">Stunden</button>
        <button class="btn ghost sm" data-range="days">Tage</button>
        <button class="btn ghost sm" data-range="weeks">Wochen</button>
        <button class="btn ghost sm" data-range="months">Monate</button>
      </div>
      <div class="seg" id="metricSeg">
        <button class="btn ghost sm" data-metric="pct">Rendite&nbsp;%</button>
        <button class="btn ghost sm" data-metric="gain">Gewinn&nbsp;€</button>
      </div>
    </div>
    <div class="canvas-wrap"><canvas id="chart"></canvas></div>
    <div class="sub" id="chartHint" style="margin-top:8px">Tipp: Einträge in der Legende anklicken, um einzelne Positionen aus-/einzublenden.</div>
  </div>

  <!-- Sparziel -->
  <div class="goal">
    <div class="row"><b style="color:var(--txt)">🎯 Sparziel</b>
      <span><b id="g-progress" style="color:var(--txt)">{{ progress_raw|num(1) }} %</b> erreicht{% if days_left is not none %} · noch {{ days_left }} Tage{% endif %}</span></div>
    <div class="bar"><span id="g-bar" style="width:{{ progress }}%"></span></div>
    <div class="row">
      <span>Schon gespart: <b id="g-saved" style="color:var(--txt)">{{ saved|eur }}</b></span>
      <span>Noch zu sparen: <b id="g-remaining" style="color:var(--txt)">{{ remaining|eur }}</b></span>
      <span>Ziel: <b style="color:var(--txt)">{{ goal_amount|eur }}</b>{% if goal_date %} bis {{ goal_date }}{% endif %}</span></div>
    <details class="edit" style="margin-top:10px">
      <summary class="mut" style="font-size:12px">Sparziel ändern</summary>
      <form method="post" action="{{ url_for('goal') }}" style="display:flex;gap:10px;margin-top:8px;flex-wrap:wrap">
        <div><label>Zielbetrag (€)</label><input name="goal_amount" value="{{ goal_amount|num(0) }}"></div>
        <div><label>Zieldatum</label><input type="date" name="goal_date" value="{{ goal_date }}"></div>
        <div style="align-self:end"><button class="btn sm">Speichern</button></div>
      </form></details>
  </div>

  <!-- Positionen -->
  <table><thead><tr>
    <th>Wertpapier</th><th>Stücke</th><th>Einstand</th><th>Kurs</th>
    <th>Wert</th><th>G/V</th><th>%</th><th>Anteil</th><th></th>
  </tr></thead><tbody>
    {% set ns = namespace(last='') %}
    {% for p in positions %}
      {% if p.kind != ns.last %}{% set ns.last = p.kind %}<tr class="grp"><td colspan="9">{{ p.kind }}s</td></tr>{% endif %}
      <tr>
        <td><span class="name">{{ p.name }}</span>{% if p.isin %}<br><span class="isin">{{ p.isin }}{% if p.ticker %} · {{ p.ticker }}{% endif %}</span>{% endif %}</td>
        <td>{{ p.shares|num(4 if (p.shares % 1 != 0) else 0) }}</td>
        <td>{{ p.buy_price|eur }}</td>
        <td id="kurs-{{ p.id }}">{{ p.current_price|eur }}</td>
        <td id="val-{{ p.id }}">{{ p.value|eur }}</td>
        <td id="gv-{{ p.id }}" class="{{ 'green' if p.gain>=0 else 'red' }}">{{ p.gain|signed }}</td>
        <td id="pct-{{ p.id }}" class="{{ 'green' if p.pct>=0 else 'red' }}">{{ p.pct|pct }}</td>
        <td id="w-{{ p.id }}" class="mut">{{ p.weight|num(1) }} %</td>
        <td><div class="actions">
          <details class="edit"><summary class="btn ghost sm">✎</summary></details>
          <form method="post" action="{{ url_for('delete', pid=p.id) }}" onsubmit="return confirm('Position löschen?')">
            <button class="btn danger sm">✕</button></form>
        </div></td>
      </tr>
      <tr class="editrow" style="display:none">
        <td colspan="9"><form method="post" action="{{ url_for('update', pid=p.id) }}" class="editform">
          <div><label>Name</label><input name="name" value="{{ p.name }}"></div>
          <div><label>Art</label><select name="kind"><option {{ 'selected' if p.kind=='ETF' }}>ETF</option><option {{ 'selected' if p.kind=='Aktie' }}>Aktie</option></select></div>
          <div><label>ISIN</label><input name="isin" value="{{ p.isin or '' }}"></div>
          <div><label>Ticker</label><input name="ticker" value="{{ p.ticker or '' }}"></div>
          <div><label>Stücke</label><input name="shares" value="{{ p.shares|num(4) }}"></div>
          <div><label>Einstand €</label><input name="buy_price" value="{{ p.buy_price|num(4) }}"></div>
          <div><label>Kurs €</label><input name="current_price" value="{{ p.current_price|num(4) }}"></div>
          <div style="align-self:end"><button class="btn sm">Speichern</button></div>
        </form></td>
      </tr>
    {% endfor %}
    <tr class="tot"><td>Gesamt</td><td></td><td></td><td></td>
      <td id="t-value">{{ summary.value|eur }}</td>
      <td id="t-gain" class="{{ 'green' if summary.gain>=0 else 'red' }}">{{ summary.gain|signed }}</td>
      <td id="t-pct" class="{{ 'green' if summary.pct>=0 else 'red' }}">{{ summary.pct|pct }}</td>
      <td></td><td></td></tr>
  </tbody></table>

  <!-- Neue Position -->
  <div class="panel"><h3>➕ Position hinzufügen</h3>
    <form method="post" action="{{ url_for('add') }}" class="form-grid">
      <div><label>Name</label><input name="name" placeholder="z. B. iShares Core MSCI World" required></div>
      <div><label>Art</label><select name="kind"><option>ETF</option><option>Aktie</option></select></div>
      <div><label>ISIN (optional)</label><input name="isin" placeholder="IE00B4L5Y983"></div>
      <div><label>Ticker (optional)</label><input name="ticker" placeholder="EUNL.DE"></div>
      <div><label>Stücke</label><input name="shares" placeholder="100" required></div>
      <div><label>Einstand €</label><input name="buy_price" placeholder="112,18" required></div>
      <div style="align-self:end;display:flex;gap:8px;align-items:end">
        <div style="flex:1"><label>Kurs €</label><input name="current_price" placeholder="122,86" required></div>
        <button class="btn">+</button></div>
    </form>
    <p class="mut" style="font-size:12px;margin-top:12px">Ticker = Yahoo-Symbol (z. B. <code>LLY</code>, <code>EUNL.DE</code>, <code>XDWD.DE</code>). Mit Ticker werden Live-Kurse automatisch geholt.</p>
  </div>
</div>

<script>
// ---- Edit-Zeilen aufklappen ----
document.querySelectorAll('details.edit > summary.btn').forEach(s=>{
  s.addEventListener('click',e=>{e.preventDefault();
    const er=s.closest('tr').nextElementSibling;
    if(er&&er.classList.contains('editrow'))er.style.display=er.style.display==='none'?'table-row':'none';});
});

// ---- Chart ----
const PALETTE=['#00d4aa','#38bdf8','#f59e0b','#a78bfa','#f472b6','#34d399','#fb7185','#60a5fa','#facc15','#22d3ee'];
let chart=null;
let curRange=localStorage.getItem('dt_range')||'hours';
let curMetric=localStorage.getItem('dt_metric')||'pct';

function markSeg(){
  document.querySelectorAll('#rangeSeg [data-range]').forEach(b=>b.classList.toggle('on',b.dataset.range===curRange));
  document.querySelectorAll('#metricSeg [data-metric]').forEach(b=>b.classList.toggle('on',b.dataset.metric===curMetric));
}
async function loadHistory(){
  markSeg();
  let d;
  try{ d=await(await fetch(`/api/history?range=${curRange}&metric=${curMetric}`)).json(); }
  catch(e){ return; }
  const isPct=d.metric==='pct';
  const ds=d.series.map((s,i)=>({
    label:s.name,data:s.data,spanGaps:true,
    borderColor:PALETTE[i%PALETTE.length],
    backgroundColor:PALETTE[i%PALETTE.length],
    borderWidth:s.key==='total'?3:1.6,
    pointRadius:0,pointHoverRadius:4,tension:.25,
  }));
  const opts={
    responsive:true,maintainAspectRatio:false,
    interaction:{mode:'index',intersect:false},
    plugins:{
      legend:{labels:{color:'#e6edf5',usePointStyle:true,boxWidth:8,padding:14}},
      tooltip:{callbacks:{label:c=>`${c.dataset.label}: ${c.parsed.y==null?'–':c.parsed.y.toLocaleString('de-DE',{minimumFractionDigits:2,maximumFractionDigits:2})}${isPct?' %':' €'}`}}
    },
    scales:{
      x:{ticks:{color:'#8a97a8',maxRotation:0,autoSkip:true,maxTicksLimit:8},grid:{color:'#1b2433'}},
      y:{ticks:{color:'#8a97a8',callback:v=>v.toLocaleString('de-DE')+(isPct?' %':' €')},grid:{color:'#1b2433'}}
    }
  };
  if(chart){chart.data={labels:d.labels,datasets:ds};chart.options=opts;chart.update();}
  else{chart=new Chart(document.getElementById('chart'),{type:'line',data:{labels:d.labels,datasets:ds},options:opts});}
  document.getElementById('chartHint').textContent =
    d.labels.length? 'Tipp: Einträge in der Legende anklicken, um einzelne Positionen aus-/einzublenden.'
                   : 'Noch keine Verlaufsdaten – der erste Snapshot entsteht beim nächsten Auto-Refresh (oder „Jetzt aktualisieren“).';
}
document.getElementById('rangeSeg').addEventListener('click',e=>{
  const b=e.target.closest('[data-range]');if(!b)return;
  curRange=b.dataset.range;localStorage.setItem('dt_range',curRange);loadHistory();});
document.getElementById('metricSeg').addEventListener('click',e=>{
  const b=e.target.closest('[data-metric]');if(!b)return;
  curMetric=b.dataset.metric;localStorage.setItem('dt_metric',curMetric);loadHistory();});

// ---- Live-State / Countdown ----
let targetTs=Date.now()+{{ refresh_min }}*60*1000;
function setColored(el,pos){if(!el)return;el.classList.remove('green','red');el.classList.add(pos?'green':'red');}
async function loadState(){
  try{
    const d=await(await fetch('/api/state')).json();
    document.getElementById('stand').textContent=d.stand;
    document.getElementById('s-value').textContent=d.summary.value;
    document.getElementById('s-cost').textContent=d.summary.cost;
    const sg=document.getElementById('s-gain');sg.textContent=d.summary.gain;setColored(sg,d.summary.gain_pos);
    const sp=document.getElementById('s-pct');sp.textContent=d.summary.pct;setColored(sp,d.summary.pct_pos);
    document.getElementById('t-value').textContent=d.summary.value;
    const tg=document.getElementById('t-gain');tg.textContent=d.summary.gain;setColored(tg,d.summary.gain_pos);
    const tp=document.getElementById('t-pct');tp.textContent=d.summary.pct;setColored(tp,d.summary.pct_pos);
    document.getElementById('g-saved').textContent=d.goal.saved;
    document.getElementById('g-remaining').textContent=d.goal.remaining;
    document.getElementById('g-progress').textContent=d.goal.progress_txt;
    document.getElementById('g-bar').style.width=d.goal.progress+'%';
    d.positions.forEach(p=>{
      const set=(id,t,c)=>{const el=document.getElementById(id+p.id);if(el){el.textContent=t;if(c!==undefined)setColored(el,c);}};
      set('kurs-',p.kurs);set('val-',p.value);set('gv-',p.gain,p.gain_pos);set('pct-',p.pct,p.gain_pos);set('w-',p.weight);
    });
    targetTs=Date.now()+(d.next_in||{{ refresh_min }}*60)*1000;
  }catch(e){/* still */}
}
function tickCountdown(){
  let s=Math.max(0,Math.round((targetTs-Date.now())/1000));
  const m=Math.floor(s/60),ss=String(s%60).padStart(2,'0');
  document.getElementById('countdown').textContent=`${m}:${ss}`;
  if(s<=0){targetTs=Date.now()+15000;setTimeout(()=>{loadState();loadHistory();},2000);}
}
document.getElementById('btnRefresh').addEventListener('click',async()=>{
  const b=document.getElementById('btnRefresh');b.disabled=true;b.textContent='⟳ …';
  try{await fetch('/api/tick',{method:'POST'});}catch(e){}
  await loadState();await loadHistory();
  b.disabled=false;b.textContent='⟳ Jetzt aktualisieren';
});

// init
markSeg();loadHistory();loadState();
setInterval(tickCountdown,1000);
setInterval(loadState,30000);     // Anzeige alle 30s auffrischen
setInterval(loadHistory,60000);   // Graph alle 60s auffrischen
</script>
</body></html>
"""

# ---------------------------------------------------------------------------
init_db()
start_background()

if __name__ == "__main__":
    print("Depot-Tracker läuft auf http://127.0.0.1:5000")
    app.run(host="127.0.0.1", port=5000, debug=False)
