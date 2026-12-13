"""Bot IBS - paper trading (wirtualne transakcje, ZADNYCH prawdziwych zlecen).

Dziala 24/7 (tryb --loop) albo jednorazowo (--once). Co minute w trakcie sesji w USA (15:30-22:00 w Polsce),
poza sesja co 15 minut. W trakcie sesji blokuje uspienie komputera. Druga kopia bota nie wystartuje.
W kazdym przebiegu:
  - pobiera notowania SPY, QQQ, IWM (Yahoo Finance, opoznienie do ~15 min),
  - liczy biezacy IBS = (cena - minimum dnia) / (maksimum dnia - minimum dnia) i zapisuje status.json.
O 15:50 czasu nowojorskiego (21:50 w Polsce, 10 minut przed zamknieciem) podejmuje decyzje:
  - brak pozycji i IBS < 0,2  -> wirtualny ZAKUP po biezacej cenie,
  - pozycja otwarta poprzedniej sesji -> wirtualna SPRZEDAZ po biezacej cenie.
Po zamknieciu zapisuje oficjalne zamkniecie i oficjalny IBS, zeby sprawdzic, czy decyzja z 15:50
zgadzala sie z sygnalem z backtestu (blad sledzenia).

Tryby: --cloud (GitHub Actions: jedno uruchomienie dziennie, to ono sklada wirtualne transakcje),
       --monitor (Twoj komputer: tylko podglad rynku co minute w podglad.json, bez transakcji),
       --loop (stary tryb lokalny z transakcjami), --once (jeden przebieg).

Kapital wirtualny 100 000, po 1/3 na kazdy rynek, bez dzwigni. Koszt 0,02% na strone, jak w backteście.
Pliki: journal.csv (transakcje), signals.csv (sygnaly dzienne), status.json (stan na zywo), state.json, bot.log.
"""
import argparse, csv, json, logging, time, datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import yfinance as yf

HERE = Path(__file__).resolve().parent
TICKERS = {"SPY": "S&P 500 (SPY)", "QQQ": "Nasdaq 100 (QQQ)", "IWM": "Russell 2000 (IWM)"}
NY, PL = ZoneInfo("America/New_York"), ZoneInfo("Europe/Warsaw")
THR, COST, START_CAPITAL = 0.2, 0.0002, 100_000.0
DECIDE_AT = dt.time(15, 50)   # czas NY
OPEN_T, CLOSE_T = dt.time(9, 30), dt.time(16, 0)
STATE, JOURNAL, SIGNALS, STATUS = HERE / "state.json", HERE / "journal.csv", HERE / "signals.csv", HERE / "status.json"
J_FIELDS = ["instrument", "ticker", "entry_date", "entry_time_pl", "entry_price", "entry_ibs", "exit_date", "exit_time_pl",
            "exit_price", "shares", "ret_pct", "pnl", "bucket_after"]
S_FIELDS = ["date", "instrument", "ticker", "ibs_1550", "price_1550", "decision", "official_close", "official_ibs", "official_signal", "match"]

logging.basicConfig(filename=HERE / "bot.log", level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", encoding="utf-8")
log = logging.getLogger("ibs")


def load_state():
    if STATE.exists():
        return json.loads(STATE.read_text(encoding="utf-8"))
    return {"started": dt.date.today().isoformat(), "cash": {t: START_CAPITAL / 3 for t in TICKERS},
            "positions": {}, "decided": {}, "reconciled": {}}


def save_json(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def append_csv(path, fields, row):
    new = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if new:
            w.writeheader()
        w.writerow(row)


def intraday(t):
    """Swiece 1-min z dzisiejszej (lub ostatniej) sesji w czasie NY."""
    d = yf.download(t, period="5d", interval="1m", progress=False, auto_adjust=False, prepost=False)
    if isinstance(d.columns, pd.MultiIndex):
        d.columns = d.columns.get_level_values(0)
    d = d.dropna()
    d.index = d.index.tz_convert(NY)
    return d


def daily(t):
    d = yf.download(t, period="1mo", interval="1d", progress=False, auto_adjust=False)
    if isinstance(d.columns, pd.MultiIndex):
        d.columns = d.columns.get_level_values(0)
    return d.dropna()


def ibs(h, l, c):
    return None if h <= l else (c - l) / (h - l)


def tick(st, trade=True):
    """trade=False: tylko podglad rynku (status), bez decyzji, bez zmian stanu i dziennika."""
    now = dt.datetime.now(NY)
    status = {"updated_pl": dt.datetime.now(PL).strftime("%Y-%m-%d %H:%M"), "market_open": False, "rows": []}
    for t, name in TICKERS.items():
        try:
            m = intraday(t)
        except Exception as e:  # siec, Yahoo
            log.warning("blad pobierania %s: %s", t, e)
            continue
        if m.empty:
            continue
        day = m.index[-1].date()
        s = m[m.index.date == day]
        s = s[(s.index.time >= OPEN_T) & (s.index.time < CLOSE_T)]
        if s.empty:
            continue
        hi, lo, px = float(s.High.max()), float(s.Low.min()), float(s.Close.iloc[-1])
        cur = ibs(hi, lo, px)
        live = day == now.date() and OPEN_T <= now.time() < CLOSE_T
        status["market_open"] |= live
        pos = st["positions"].get(t)
        status["rows"].append(dict(instrument=name, ticker=t, session=str(day), last_bar_ny=s.index[-1].strftime("%H:%M"),
                                   price=round(px, 2), day_high=round(hi, 2), day_low=round(lo, 2),
                                   ibs=None if cur is None else round(cur, 3), signal_now=cur is not None and cur < THR,
                                   position="otwarta" if pos else "brak", entry_price=pos["entry_price"] if pos else None))
        key = f"{t}|{day}"
        # decyzja o 15:50 NY (raz na sesje); po starcie po 15:50 tez - ale tylko przed zamknieciem
        if trade and live and now.time() >= DECIDE_AT and key not in st["decided"]:
            decision = "brak"
            if pos and pos["entry_date"] != str(day):
                ret = px / pos["entry_price"] - 1 - 2 * COST
                pnl = pos["shares"] * pos["entry_price"] * ret
                st["cash"][t] = st["cash"][t] + pos["shares"] * pos["entry_price"] + pnl
                append_csv(JOURNAL, J_FIELDS, dict(instrument=name, ticker=t, entry_date=pos["entry_date"], entry_time_pl=pos["entry_time_pl"],
                                                   entry_price=pos["entry_price"], entry_ibs=pos["entry_ibs"], exit_date=str(day),
                                                   exit_time_pl=dt.datetime.now(PL).strftime("%H:%M"), exit_price=round(px, 2),
                                                   shares=pos["shares"], ret_pct=round(ret * 100, 3), pnl=round(pnl, 2),
                                                   bucket_after=round(st["cash"][t], 2)))
                del st["positions"][t]
                pos, decision = None, "sprzedaz"
                log.info("SPRZEDAZ %s po %.2f, wynik %.3f%%", t, px, ret * 100)
            if pos is None and cur is not None and cur < THR and decision == "brak":
                cash = st["cash"][t]
                shares = round(cash / px, 4)
                st["cash"][t] = cash - shares * px
                st["positions"][t] = dict(entry_date=str(day), entry_time_pl=dt.datetime.now(PL).strftime("%H:%M"),
                                          entry_price=round(px, 2), entry_ibs=round(cur, 3), shares=shares)
                decision = "zakup"
                log.info("ZAKUP %s po %.2f, IBS %.3f", t, px, cur)
            elif decision == "sprzedaz" and cur is not None and cur < THR:
                # ta sama sesja: sprzedaz i ponowny sygnal -> backtest trzymalby dalej; kupujemy ponownie
                cash = st["cash"][t]; shares = round(cash / px, 4); st["cash"][t] = cash - shares * px
                st["positions"][t] = dict(entry_date=str(day), entry_time_pl=dt.datetime.now(PL).strftime("%H:%M"),
                                          entry_price=round(px, 2), entry_ibs=round(cur, 3), shares=shares)
                decision = "sprzedaz i zakup"
            st["decided"][key] = dict(ibs=None if cur is None else round(cur, 3), price=round(px, 2), decision=decision)
    # rozliczenie po zamknieciu: oficjalny IBS z sesji, w ktorej zapadla decyzja
    for key, dec in (list(st["decided"].items()) if trade else []):
        if key in st["reconciled"]:
            continue
        t, day = key.split("|")
        if day == str(now.date()) and now.time() < dt.time(16, 30):
            continue
        try:
            d = daily(t)
        except Exception as e:
            log.warning("blad danych dziennych %s: %s", t, e); continue
        row = d[d.index.date == dt.date.fromisoformat(day)]
        if row.empty:
            continue
        r = row.iloc[-1]
        oi = ibs(float(r.High), float(r.Low), float(r.Close))
        osig = oi is not None and oi < THR
        lsig = dec["ibs"] is not None and dec["ibs"] < THR
        append_csv(SIGNALS, S_FIELDS, dict(date=day, instrument=TICKERS[t], ticker=t, ibs_1550=dec["ibs"], price_1550=dec["price"],
                                           decision=dec["decision"], official_close=round(float(r.Close), 2),
                                           official_ibs=None if oi is None else round(oi, 3), official_signal="tak" if osig else "nie",
                                           match="pominięto" if dec["decision"] == "pominięto" else ("tak" if osig == lsig else "nie")))
        st["reconciled"][key] = True
    eq = sum(st["cash"].values())
    for t, p in st["positions"].items():
        last = next((r["price"] for r in status["rows"] if r["ticker"] == t), p["entry_price"])
        eq += p["shares"] * last
    status.update(equity=round(eq, 2), start_capital=START_CAPITAL, started=st["started"], open_positions=len(st["positions"]))
    if not trade:
        save_json(HERE / "podglad.json", status)  # podglad lokalny, poza repozytorium
        return status
    save_json(STATUS, status)
    save_json(STATE, st)
    export(status)
    return status


def read_csv(path):
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def export(status):
    """Pliki dla panelu: kazdy to {rows, meta}. Panel odswieza je raz dziennie."""
    out = HERE / "panel"
    out.mkdir(exist_ok=True)
    meta = [dict(label="paper_ibs.py", value=Path(__file__).read_text(encoding="utf-8"), type="code", lang="python"),
            dict(label="Dane", value="Yahoo Finance, swiece 1-min (opoznienie do ~15 min). Wirtualne transakcje, bez zlecen u brokera."),
            dict(label="Zapisano", value=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"))]
    summary = [dict(started=status["started"], updated_pl=status["updated_pl"], market_open=status["market_open"],
                    equity=status["equity"], start_capital=status["start_capital"],
                    return_pct=round((status["equity"] / status["start_capital"] - 1) * 100, 3),
                    open_positions=status["open_positions"], closed_trades=len(read_csv(JOURNAL)))]
    for name, rows in (("paper_summary", summary), ("paper_live", status["rows"]),
                       ("paper_journal", read_csv(JOURNAL)), ("paper_signals", read_csv(SIGNALS))):
        save_json(out / f"{name}.json", dict(rows=rows, meta=meta))


def sleep_seconds():
    now = dt.datetime.now(NY)
    if now.weekday() < 5 and dt.time(9, 25) <= now.time() < dt.time(16, 40):
        return 60 - now.second + 5  # w trakcie sesji: co minute, wyrownane do zegara
    return 900  # poza sesja: co 15 min (rozliczenia po zamknieciu i status)


def in_session():
    now = dt.datetime.now(NY)
    return now.weekday() < 5 and dt.time(9, 25) <= now.time() < dt.time(16, 40)


def keep_awake(on):
    """W trakcie sesji nie pozwala Windowsowi usnac (ekran moze gasnac). Dziala tylko, dopoki dziala bot."""
    try:
        import ctypes
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0))
    except Exception:
        pass


def cloud(st):
    """Jedno uruchomienie w chmurze (GitHub Actions) w dzien sesyjny.
    Start ok. 15:20 NY; bot sprawdza rynek co minute, o 15:50 decyduje, po decyzjach konczy.
    Uruchomienie poza oknem 15:00-16:05 NY tylko rozlicza poprzednie dni.
    Jesli decyzja z dzisiejszej sesji nie zapadla (np. opoznienie GitHuba), zapisuje dzien jako 'pominięto'."""
    now = dt.datetime.now(NY)
    window = now.weekday() < 5 and dt.time(15, 0) <= now.time() < dt.time(16, 5)
    log.info("chmura: start %s NY, okno decyzji: %s", now.strftime("%Y-%m-%d %H:%M"), "tak" if window else "nie")
    status = tick(st)
    while window:
        today = str(dt.datetime.now(NY).date())
        if all(f"{t}|{today}" in st["decided"] for t in TICKERS):
            log.info("chmura: decyzje podjete, koniec")
            break
        if dt.datetime.now(NY).time() >= dt.time(16, 5):
            break
        time.sleep(max(20, 60 - dt.datetime.now(NY).second + 2))
        status = tick(st)
    today = str(dt.datetime.now(NY).date())
    for r in status.get("rows", []):  # sesja dzis byla, a decyzji brak -> pominieto
        key = f"{r['ticker']}|{r['session']}"
        if window and r["session"] == today and key not in st["decided"] and dt.datetime.now(NY).time() >= dt.time(16, 0):
            st["decided"][key] = dict(ibs=None, price=None, decision="pominięto")
            log.warning("chmura: pominieto decyzje %s", key)
    save_json(STATE, st)


def single_instance():
    """Druga kopia bota konczy sie od razu, zeby nie dublowac transakcji."""
    import os
    if os.name != "nt":
        return True
    import msvcrt
    f = open(HERE / "bot.lock", "w")
    try:
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        return None
    return f


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--loop", action="store_true", help="dzialaj 24/7")
    ap.add_argument("--once", action="store_true", help="jeden przebieg")
    ap.add_argument("--cloud", action="store_true", help="jedno uruchomienie w chmurze (GitHub Actions)")
    ap.add_argument("--monitor", action="store_true", help="tylko podglad rynku, bez transakcji (transakcje robi chmura)")
    a = ap.parse_args()
    if a.cloud:
        h = logging.StreamHandler(); h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(h)
        cloud(load_state())
        return
    lock = single_instance()
    if lock is None:
        print("Bot juz dziala - druga kopia nie zostanie uruchomiona.")
        log.info("proba drugiego uruchomienia - pominieta")
        return
    st = load_state()
    if a.monitor:
        log.info("start podgladu (bez transakcji - transakcje robi GitHub Actions)")
        while True:
            try:
                tick(st, trade=False)
            except Exception:
                log.exception("blad w podgladzie")
            time.sleep(max(30, sleep_seconds()))
    if not a.loop:
        print(json.dumps(tick(st), ensure_ascii=False, indent=1))
        return
    log.info("start petli 24/7")
    awake = None
    while True:
        s = in_session()
        if s != awake:
            keep_awake(s); awake = s
            log.info("sesja w USA %s", "trwa - analiza co minute, blokada uspienia wlaczona" if s else "zamknieta - sprawdzanie co 15 min")
        try:
            tick(st)
        except Exception:
            log.exception("blad w przebiegu")
        time.sleep(max(30, sleep_seconds()))


if __name__ == "__main__":
    main()
