# -*- coding: utf-8 -*-
"""grid_core.py — ЕДИНЫЙ движок лимиточных сеток VAL/VAH (T-Invest, боевой).

Один алгоритм для СБЕР / ГАЗ / Si: лимитки на биржу, биржевой стоп после филла,
факт-цены из операций, TP-лесенка по ATR, margin gate, killswitch, рестарт-лок.
Отличия сеток — ТОЛЬКО в конфиге, который передаёт лаунчер в run(cfg).
"""
import argparse

import ssl

import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[2]
MOEX_SSL_CTX = ssl.create_default_context(
    cafile=str(REPO_ROOT / "vendor" / "certs" / "ru_ca_bundle.pem"))

sys.path.insert(0, str(REPO_ROOT / "vendor"))
import tinvest_api as ta  # noqa: E402

# лог и stdout обязаны переживать '₽' (v3 падал в cp866 → state не сохранялся)
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

CFG = {}
NAME = "GRID"
HERE = os.path.dirname(os.path.abspath(__file__))
STATE = ""
TICKER = ""
FIGI_HARD = ""
LOTS_PER_LEVEL = 1
MAX_LEVELS = 4
PRICE_DEC = 1
STEP_ATR = 0.5
TP_LADDER = (1.0, 1.5, 2.0)
SL_ATR = 1.5
FETCH_BUDGET_S = 150
MULT = 1.0
HANG_DAYS = 6
SHOCK_P90_WIN = 180
EMA_FAST, EMA_SLOW = 20, 50
MAX_RECYCLES = 3
MARGIN_GATE_K = 1.25
GO_LOTS = MAX_LEVELS * LOTS_PER_LEVEL
LOG = ""
KILLSWITCH = ""
ACCOUNT_ID = ""
GO_INIT = 0.0


def configure(cfg):
    """Единый движок сеток: всё, чем сетки различаются, — только в конфиге.

    Лаунчер (sberf/gazf/si_grid_live.py) передаёт словарь:
    name, here, state, log, killswitch, ticker, figi_hard, price_dec,
    lots_per_level, max_levels, step_atr, tp_ladder, sl_atr, mult, go_init,
    account_id, margin_gate_k, max_recycles.
    """
    global CFG, NAME, HERE, STATE, LOG, KILLSWITCH, TICKER, FIGI_HARD
    global PRICE_DEC, LOTS_PER_LEVEL, MAX_LEVELS, STEP_ATR, TP_LADDER, SL_ATR
    global MULT, MAX_RECYCLES, MARGIN_GATE_K, ACCOUNT_ID, GO_LOTS, GO_INIT
    CFG = dict(cfg)
    NAME = CFG["name"]
    HERE = CFG["here"].replace("\\", "/")
    STATE = CFG["state"].replace("\\", "/")
    LOG = (CFG.get("log") or os.path.join(HERE, "grid_live.log")).replace("\\", "/")
    KILLSWITCH = (CFG.get("killswitch") or os.path.join(HERE, "killswitch.txt")).replace("\\", "/")
    TICKER = CFG["ticker"]
    FIGI_HARD = CFG["figi_hard"]
    PRICE_DEC = int(CFG.get("price_dec", 1))
    LOTS_PER_LEVEL = int(CFG["lots_per_level"])
    MAX_LEVELS = int(CFG["max_levels"])
    STEP_ATR = float(CFG.get("step_atr", 0.5))
    TP_LADDER = tuple(CFG.get("tp_ladder", (1.0, 1.5, 2.0)))
    SL_ATR = float(CFG.get("sl_atr", 1.5))
    MULT = float(CFG.get("mult", 1.0))
    MAX_RECYCLES = int(CFG.get("max_recycles", 3))
    MARGIN_GATE_K = float(CFG.get("margin_gate_k", 1.25))
    ACCOUNT_ID = str(CFG.get("account_id", "") or "")
    GO_INIT = float(CFG.get("go_init", 0.0))
    GO_LOTS = MAX_LEVELS * LOTS_PER_LEVEL


def _secrets():
    """Секреты: переменные окружения или secrets.local.json (не в git)."""
    p = os.environ.get("GRID_SECRETS") or str(REPO_ROOT / "secrets.local.json")
    if os.path.exists(p):
        try:
            return json.load(open(p, encoding="utf-8"))
        except Exception as e:
            log(f"secrets: не читается {p}: {e}")
    return {}


def _secret(name):
    return os.environ.get(name) or _secrets().get(name) or ""


def _tg_token():
    return _secret("TG_BOT_TOKEN")


def tg_send(text, retry=1):
    token, chat = _tg_token(), _secret("TG_CHAT_ID")
    if not token or not chat:
        log("tg_send: TG_BOT_TOKEN / TG_CHAT_ID не заданы — сообщение не отправлено")
        return False
    try:
        import urllib.parse
        import urllib.request
        data = urllib.parse.urlencode({"chat_id": chat, "text": text,
                                       "disable_web_page_preview": "true"}).encode()
        req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data)
        d = json.load(urllib.request.urlopen(req, timeout=20))
        return bool(d.get("ok"))
    except Exception as e:
        log(f"tg_send error: {e}")
        if retry > 0:
            time.sleep(3)
            return tg_send(text, retry=retry - 1)
        return False


def log(msg):
    line = f"{datetime.now():%Y-%m-%dT%H:%M:%S} | {msg}"
    try:
        print(line)
    except Exception:
        pass
    try:
        if os.path.exists(LOG) and os.path.getsize(LOG) > 200_000:
            os.replace(LOG, LOG + ".old")
    except Exception:
        pass
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def sread():
    if os.path.exists(STATE):
        return json.load(open(STATE, encoding="utf-8"))
    # Si стартует с нуля (без истории других сеток)
    base = {
        "basket": [], "pending_orders": [], "stop_order_id": None, "side": None,
        "day": None, "cooldown": False, "entry_day": None, "tp_hits": [],
        "closed": [], "recycles": 0, "levels_sent": [], "avg": None,
        "qty": 0, "last_pos_qty": 0, "go_rub": GO_INIT, "msg_days": {},
        "figi": FIGI_HARD,
    }
    return base


def swrite(s):
    json.dump(s, open(STATE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def get_api():
    token = _secret("TINVEST_TOKEN")
    if not token:
        raise RuntimeError("TINVEST_TOKEN не задан: переменная окружения или secrets.local.json")
    if not ACCOUNT_ID:
        raise RuntimeError("account_id не задан в конфиге лаунчера")
    api = ta.TInvestAPI(token=token, sandbox=False)
    api.account_id = ACCOUNT_ID
    return api


# ── данные (как v3) ──
def fetch_h1(api, days=40):
    to = datetime.now(timezone.utc)
    frm = to - timedelta(days=days)

    # Фикс 29.10.2026: get_candles ходит ~40 чанками × (30с × 3 ретрая) —
    # при сбоях сети тик висел ЧАСАМИ, и бот не мог управлять стопом
    # (стоп «пропал», позиция осталась без защиты). Жёсткий бюджет времени:
    def _load():
        return api.get_candles(TICKER, interval="60min", from_date=frm, to_date=to, limit=25000)

    import concurrent.futures
    c, budget = [], FETCH_BUDGET_S
    for attempt in range(3):
        ex = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        try:
            fut = ex.submit(_load)
            try:
                c = fut.result(timeout=budget)
            except concurrent.futures.TimeoutError:
                log(f"fetch_h1: бюджет {FETCH_BUDGET_S}с исчерпан — тик прерван")
                ex.shutdown(wait=False)
                return pd.DataFrame()
            finally:
                ex.shutdown(wait=False)
        except Exception as e:
            log(f"fetch_h1 err: {e}")
            return pd.DataFrame()
        if c:
            t_last = pd.to_datetime(c[-1]["time"])
            if t_last.tzinfo is None:
                t_last = t_last.tz_localize("UTC")
            if (datetime.now(timezone.utc) - t_last).days <= 2:
                break
        try:
            api._candles_cache.clear()
            api._candles_cache_ts.clear()
        except Exception:
            pass
        budget = max(10, FETCH_BUDGET_S // 2)
        c = []
    df = pd.DataFrame(c)
    if not len(df):
        return pd.DataFrame()
    df.index = pd.to_datetime(df.time)
    df = df.resample("1h").agg({"o": "first", "h": "max", "l": "min",
                                "c": "last", "v": "sum"}).dropna()
    df["d"] = df.index.date
    return df[["o", "h", "l", "c", "v", "d"]].astype({c: float for c in ("o", "h", "l", "c", "v")})


def day_profile(g, n_bins=20, va=0.70):
    lo, hi = float(g.l.min()), float(g.h.max())
    if hi <= lo:
        return lo, hi
    bins = np.clip(((g.l.values - lo) / (hi - lo) * n_bins).astype(int), 0, n_bins - 1)
    vol = np.bincount(bins, weights=g.v.values, minlength=n_bins)
    total = vol.sum() or 1.0
    poc = int(vol.argmax())
    acc, lo_i, hi_i = vol[poc], poc, poc
    while acc / total < va and (lo_i > 0 or hi_i < n_bins - 1):
        up = vol[hi_i + 1] if hi_i < n_bins - 1 else -1
        dn = vol[lo_i - 1] if lo_i > 0 else -1
        if up >= dn:
            hi_i += 1; acc += up
        else:
            lo_i -= 1; acc += dn
    w = (hi - lo) / n_bins
    return lo + lo_i * w, lo + (hi_i + 1) * w


def compute_context(df):
    df = df.copy()
    df["d"] = df.index.date
    prev_c = df.c.shift(1)
    tr = np.maximum(df.h - df.l, np.maximum((df.h - prev_c).abs(), (df.l - prev_c).abs()))
    df["atr"] = tr.ewm(span=14, adjust=False).mean()
    d1 = df.c.resample("1D").last().dropna()
    ema_f = d1.ewm(span=EMA_FAST, adjust=False).mean()
    ema_s = d1.ewm(span=EMA_SLOW, adjust=False).mean()
    regime = 0
    if len(d1) >= 2:
        pc, pf, ps = d1.iloc[-2], ema_f.iloc[-2], ema_s.iloc[-2]
        if pc > pf and pc > ps:
            regime = 1
        elif pc < pf and pc < ps:
            regime = -1
    d_atr = df.groupby("d").atr.last()
    shock = False
    if len(d_atr) >= 10:
        hist = d_atr.iloc[-SHOCK_P90_WIN:-1]
        shock = bool(d_atr.iloc[-1] > hist.quantile(0.9))
    days = sorted(df.d.unique())
    if len(days) < 2:
        return None
    val_y, vah_y = day_profile(df[df.d == days[-2]])
    val_t, vah_t = day_profile(df[df.d == days[-1]])
    return dict(regime=regime, shock=shock, atr=float(df.atr.iloc[-1]),
                val_y=val_y, vah_y=vah_y, val_t=val_t, vah_t=vah_t,
                day=str(days[-1]))


def bars_since(df, since_hhmm):
    day = df[df.d == df.d.max()]
    msk = (day.index + pd.Timedelta(hours=3)).strftime("%H:%M")
    return day[msk >= since_hhmm]


# ── брокерские примитивы (боевые) ──
def live_pos(api):
    """Фактическая позиция SiH7: (qty со знаком, средняя в пунктах).

    Фикс 29.10.2026: GetPositions (futures) НЕ отдаёт среднюю цену (только
    balance) — avg брали оттуда и получали 0.0 → TP мгновенно закрывал позицию,
    стоп не вставал (30035). Среднюю берём из GetPortfolio (averagePositionPricePt).

    v4.5 (09.12): qty БРАТЬ из GetPortfolio.quantity, НЕ из GetPositions.balance.
    Инцидент 09.12: balance для фьючерсов включает ВИСЯЩИЕ активные заявки —
    бот ставил 4 лимитки по 10, 2 исполнились (−20), 2 висели; balance показал
    −40 (20 исполнено + 20 в заявках) → «корзина полна» → бот сам снял лимитки
    и стоп встал на 40 при реальных −20 (риск разворота). Проверено 09.12:
    +1 висящая лимитка → balance −21 при реальной позиции −20. GetPortfolio
    quantity = чистая позиция без заявок.
    """
    figi = api.get_figi(TICKER)
    qty = 0
    avg = 0.0
    try:
        pf = api._request(ta.SERVICE_OPER, "GetPortfolio", {"accountId": api.account_id})
        for p in pf.get("positions", []):
            if p.get("figi") == figi:
                qq = p.get("quantity") or {}
                qty = int(float(qq.get("units", 0)) + float(qq.get("nano", 0)) / 1e9)
                av = p.get("averagePositionPricePt") or p.get("averagePositionPrice") or {}
                avg = float(av.get("units", 0)) + float(av.get("nano", 0)) / 1e9
                break
    except Exception as e:
        log(f"GetPortfolio err: {e}")
    # v4.6 (10.12): ФОЛБЭК НА GetPositions.balance УДАЛЁН. Инцидент 10.12: этот фолбэк
    # возвращал висящие лимитки как позицию (GetPortfolio пуст при реальной позиции 0 →
    # qty=0 → срабатывал фолбэк → balance −40 из заявок) → бот ставил стоп на 40 при
    # реальных 0 (сиротский стоп 28157; риск разворота). Единственный источник qty —
    # GetPortfolio.quantity; пустая позиция = 0, а не заявки.
    return qty, avg


def free_rub(api):
    """Свободные рубли (RUB000UTSTOM) из портфеля."""
    try:
        data = api._request(ta.SERVICE_OPER, "GetPortfolio", {"accountId": api.account_id})
        for p in data.get("positions", []):
            if p.get("figi") == "RUB000UTSTOM":
                q = p.get("quantity", {})
                return float(q.get("units", 0)) + float(q.get("nano", 0)) / 1e9
    except Exception as e:
        log(f"GetPortfolio err: {e}")
    return None


def go_from_iss():
    """ГО 1 лота SiH7 с ISS (свежее, кэш в state). v4.3 (17.11): фолбэк https→http —
    при SSL-сбое (VPN/сертификаты: утро 17.11 весь день CERTIFICATE_VERIFY_FAILED,
    ГО не обновлялось) http отдаёт тот же JSON. Провал — один лог, None."""
    import urllib.request
    last = None
    for scheme in ("https", "http"):
        try:
            u = (f"{scheme}://iss.moex.com/iss/engines/futures/markets/forts/"
                 f"securities/{TICKER}.json?iss.meta=off")
            d = json.load(urllib.request.urlopen(u, timeout=15, context=MOEX_SSL_CTX))
            row = dict(zip(d["securities"]["columns"], d["securities"]["data"][0]))
            return float(row.get("INITIALMARGIN", 0))
        except Exception as e:
            last = e
    log(f"ISS GO err: {type(last).__name__}: {last}")
    return None


def confirm_figi(api):
    """Сверка FIGI живым FindInstrument (скилл: для контракта, который бот не торговал)."""
    try:
        # v1 (10.12): instrumentKind СТРОКА ("INSTRUMENT_TYPE_FUTURES") — числовой код 1
        # в FindInstrument для SiH7 возвращал пусто (проверено 10.12). Фильтр по префиксу
        # тикера в имени ("Si" in "Si-3.27") — переносится при смене контракта.
        data = api._request(ta.SERVICE_INSTR, "FindInstrument",
                            {"query": TICKER, "instrumentKind": "INSTRUMENT_TYPE_FUTURES"})
        found = [i for i in data.get("instruments", [])
                 if i.get("ticker") == TICKER and TICKER[:2] in (i.get("name") or "").upper()]
        if found:
            return found[0].get("figi")
    except Exception as e:
        log(f"FindInstrument err: {e}")
    return FIGI_HARD


def place_limits(api, levels, side, figi=None):
    """Ставит лимитки на биржу. Возвращает список order_id + сохранённые уровни."""
    figi = figi or api.get_figi(TICKER)
    op = "Buy" if side > 0 else "Sell"
    placed = []
    for lv in levels:
        try:
            r = api.limit_order(TICKER, LOTS_PER_LEVEL, op, lv)
            placed.append({"level": lv, "order_id": r.get("order_id")})
            log(f"LIMIT {op} {TICKER} {lv:.0f} qty={LOTS_PER_LEVEL} -> {r.get('order_id')} [{r.get('status')}]")
        except Exception as e:
            log(f"limit {lv} err: {e}")
            tg_send(f"⚠️ {NAME}: не удалась лимитка {lv:.0f} {op}: {e}")
            break
    return placed


def active_order_ids(api, figi=None):
    """ID живых заявок у брокера — чтобы чистить state от исполненных."""
    try:
        ids = set()
        for o in api.get_orders():
            if figi and o.get("figi") != figi:
                continue
            ids.add(o.get("orderId"))
        return ids
    except Exception as e:
        log(f"active_order_ids err: {e}")
        return None


def cancel_orders(api, ids):
    n = 0
    for o in ids or []:
        oid = o.get("order_id") if isinstance(o, dict) else o
        if not oid:
            continue
        try:
            api.cancel_order(oid)
            n += 1
        except Exception as e:
            log(f"cancel {oid} err: {e}")
    return n


def place_sl(api, side, stop_price, qty, figi=None):
    """Биржевой STOP_LOSS на qty лотов. Сначала валидация стороны (30099-защита)."""
    figi = figi or api.get_figi(TICKER)
    try:
        px = api.get_price(TICKER)
        if side > 0 and stop_price >= (px or stop_price):
            log(f"SL VALIDATION: лонг-стоп {stop_price:.0f} ≥ рынок {px:.0f} — отказ")
            return None
        if side < 0 and stop_price <= (px or stop_price):
            log(f"SL VALIDATION: шорт-стоп {stop_price:.0f} ≤ рынок {px:.0f} — отказ")
            return None
    except Exception:
        pass
    op = "Sell" if side > 0 else "Buy"
    try:
        r = api.post_stop(TICKER, qty, op, stop_price, stop_type="STOP_LOSS")
        log(f"SL {op} {TICKER} {stop_price:.0f} qty={qty} -> {r}")
        return r.get("order_id") if r.get("placed") else None
    except Exception as e:
        log(f"post_stop err: {e}")
        tg_send(f"⚠️ {NAME}: НЕ выставлен стоп {stop_price:.0f} qty={qty}: {e}")
        return None


def sync_stop(api, s, qty, ctx):
    """Фикс 29.10.2026: стоп «пропал» с биржи бесследно, позиция осталась
    без защиты, а бот считал стоп живым. Каждый тик сверяем стоп из state
    с фактическими стопами счёта; при расхождении — алерт и восстановление."""
    sid = s.get("stop_order_id")
    if not sid or not qty:
        return
    figi = s.get("figi") or confirm_figi(api)
    try:
        d = api._request("tinkoff.public.invest.api.contract.v1.StopOrdersService",
                         "GetStopOrders", {"accountId": api.account_id})
        live = [x for x in d.get("stopOrders", []) if (x.get("figi") or "") == figi]
    except Exception as e:
        log(f"sync_stop err: {e}")
        return
    live_id = next((str(x.get("stopOrderId")) for x in live
                    if str(x.get("stopOrderId")) == str(sid)), None)
    if live_id:
        # v4.4 (09.12): стоп на месте, но объём мог устареть — лимитки входа биржа
        # отменяет (CANCELED), факт-позиция меньше, а стоп стоял на старый qty
        # (инцидент 09.12: стоп 40 при реальных −20 → риск разворота). Сверяем
        # lotsRequested с фактическим балансом брокера каждым тиком.
        side = 1 if qty > 0 else -1
        want_dir = ("STOP_ORDER_DIRECTION_BUY" if side < 0 else "STOP_ORDER_DIRECTION_SELL")
        n_cur = abs(qty)
        live_n = next((int(x.get("lotsRequested", 0) or 0) for x in live
                       if str(x.get("stopOrderId")) == str(sid) and x.get("direction") == want_dir), None)
        if live_n is not None and live_n != n_cur and n_cur > 0:
            log(f"SYNC STOP: стоп на {live_n} лот, факт-позиция {n_cur} — переставляю на {n_cur}")
            cancel_stop(api, sid)
            px = api.get_price(TICKER)
            atr = (ctx or {}).get("atr") or SL_ATR * 50
            sl_px = round(px - (1 if qty > 0 else -1) * SL_ATR * atr, PRICE_DEC)
            r = place_sl(api, 1 if qty > 0 else -1, sl_px, n_cur)
            if r:
                s["stop_order_id"] = r
                log(f"SYNC STOP: переставлен на {n_cur} лот @ {sl_px:.0f}")
        return  # стоп на месте
    if live:
        # v4.1 (09.11): принимаем живой стоп ТОЛЬКО если он защищает нашу сторону
        # и лотность; иначе чужой стоп (другой копии/переворот) — не плодим новый,
        # не принимаем вслепую: алерт. При 6 копиях «принимать первый попавшийся»
        # вело к перетаскиванию стопов и накоплению дублей.
        side = 1 if qty > 0 else -1
        want_dir = ("STOP_ORDER_DIRECTION_BUY" if side < 0 else "STOP_ORDER_DIRECTION_SELL")
        want_n = int(abs(qty))
        matching = [x for x in live
                    if (x.get("direction") or "") == want_dir
                    and int(x.get("lotsRequested", 0) or 0) == want_n]
        if matching:
            s["stop_order_id"] = matching[0].get("stopOrderId")
            log(f"SYNC STOP: {sid} → {matching[0].get('stopOrderId')} (есть на бирже, защита {want_n} лот)")
            return
        log(f"SYNC STOP: стопов {len(live)}, но ни один не защищает qty={qty} "
            f"(нужен {want_dir}/{want_n}) — вручную, НЕ ставлю новый")
        tg_send(f"⚠️ {NAME}: на бирже {len(live)} стоп(ов) {TICKER}, но ни один не защищает "
                f"позицию qty={qty} (нужно {want_n} лот {want_dir}). Проверь вручную.")
        return
    # стоп отсутствует — авария: восстанавливаем по рынку
    px = api.get_price(TICKER)
    atr = (ctx or {}).get("atr") or SL_ATR * 50
    side = 1 if qty > 0 else -1
    sl_px = round(px - side * SL_ATR * atr, PRICE_DEC)
    try:
        r = api.post_stop(TICKER, abs(qty), "Sell" if side > 0 else "Buy",
                          sl_px, stop_type="STOP_LOSS")
        if r.get("placed"):
            cancel_stop(api, sid)
            s["stop_order_id"] = r.get("order_id")
            log(f"SYNC STOP: стоп {str(sid)[:10]} пропал — восстановлен {sl_px} ({abs(qty)} лот)")
            tg_send(f"🔧 {NAME}: стоп {str(sid)[:10]} пропал с биржи — восстановлен {sl_px} ({abs(qty)} лот)")
        else:
            log(f"SYNC STOP: перестановка не удалась: {r}")
            tg_send(f"⚠️ {NAME}: стоп {str(sid)[:10]} ОТСУТСТВУЕТ на бирже, восстановить не удалось!")
    except Exception as e:
        log(f"sync_stop rest err: {e}")
        tg_send(f"⚠️ {NAME}: стоп {str(sid)[:10]} пропал, не смог восстановить: {e}")


def cancel_stop(api, stop_id):
    if not stop_id:
        return
    try:
        api._request(ta.SERVICE_STOP, "CancelStopOrder",
                     {"accountId": api.account_id, "stopOrderId": stop_id})
        log(f"SL cancelled {stop_id}")
    except Exception as e:
        log(f"cancel stop {stop_id} err: {e}")


def close_market(api, qty, side):
    """Рыночное закрытие |qty| лотов. Возвращает факт-цену из операций или None."""
    op = "Sell" if side > 0 else "Buy"
    try:
        r = api.market_order(TICKER, abs(qty), op)
        log(f"CLOSE market {op} {abs(qty)} -> {r}")
        time.sleep(1.5)
        try:
            fact = api.last_execution(TICKER, op, minutes=3)
            if fact:
                log(f"FACT {op} {abs(qty)} avg={fact.get('avg_price')}")
                return fact.get("avg_price")
        except Exception as e:
            log(f"last_execution err: {e}")
        return None
    except Exception as e:
        log(f"market close err: {e}")
        tg_send(f"⚠️ {NAME}: сбой рыночного закрытия {op} {abs(qty)}: {e}")
        return None


def killswitch_active():
    return os.path.exists(KILLSWITCH)


def entry_open(now=None):
    """v4.2 (09.11): входы (выставление лимиток) только 9:20–конец дня, пн-пт.
    Сопровождение открытых позиций (тейки/стопы/sync/hang) НЕ зависит от этого
    гейта — он режет только НОВЫЕ входы (позиция 0 → лимитки)."""
    now_ = now if now is not None else datetime.now()
    return now_.weekday() < 5 and (now_.hour > 9 or (now_.hour == 9 and now_.minute >= 20)) \
        and now_.hour < 20  # v4.3 (07.12): входы только до 20:00 — после вечернее снятие


# ── основной тик ──
def tick():
    s = sread()
    api = get_api()

    # killswitch: снять всё, закрыть, молчать
    if killswitch_active():
        try:
            qty, _ = live_pos(api)
            cancel_orders(api, s.get("pending_orders", []))
            cancel_stop(api, s.get("stop_order_id"))
            if qty:
                px = api.get_price(TICKER)
                side = 1 if qty > 0 else -1
                close_market(api, qty, side)
                log(f"KILLSWITCH: позиция {qty} закрыта (px~{px})")
            s["basket"], s["pending_orders"], s["stop_order_id"] = [], [], None
            s["side"], s["entry_day"], s["tp_hits"], s["avg"], s["qty"] = None, None, [], None, 0
            s["entry_atr"] = None
            s["cooldown"] = True
            swrite(s)
        except Exception as e:
            log(f"killswitch err: {e}")
        return

    # v4.3 (07.12): после 20:00 мск висящие лимитки входа снимаем (новые не ставятся —
    # entry_open ограничен 20:00). Сопровождение позиции (тейки/стоп/sync) — ниже, не зависит.
    now_ = datetime.now()
    if now_.hour >= 20 and s.get("pending_orders"):
        n = cancel_orders(api, s["pending_orders"])
        log(f"EOD 20:00: снято лимиток {n}")
        if n:
            tg_send(f"🌙 {NAME}: висящие лимитки сняты ({n}) — после 20:00")
        s["pending_orders"] = []
        s["levels_sent"] = []
        swrite(s)

    df = fetch_h1(api)
    if df.empty:
        log("нет данных — выход")
        return
    ctx = compute_context(df)
    if ctx is None:
        log("мало данных — выход")
        return
    last_day = str(df["d"].iloc[-1])
    today_msk = str(datetime.now().date())
    if last_day not in (today_msk, str(datetime.now().date() - timedelta(days=1))):
        log(f"SANITY: последний день данных {last_day}, ожидался {today_msk} — тик пропущен")
        return
    px = api.get_price(TICKER)
    today = ctx["day"]

    # FIGI и ГО (1 раз на запуск/смену дня)
    # v4.5 (15.12): после ролла контракта в state остаётся FIGI прошлого —
    # sync_stop искал стоп по мёртвому FIGI и переставлял его каждый тик.
    _figi_live = confirm_figi(api)
    if _figi_live and s.get("figi") != _figi_live:
        log(f"FIGI: state {s.get('figi')} -> {_figi_live}")
        s["figi"] = _figi_live
    elif s.get("figi") is None:
        s["figi"] = _figi_live
        log(f"FIGI {TICKER} = {s['figi']}")
    go = go_from_iss()
    if go:
        s["go_rub"] = go

    # фактическая позиция (источник истины)
    live = live_pos(api)
    if live is None:
        swrite(s)
        return
    qty, avg = live
    # сверка стопа с биржей (фикс 29.10.2026: стоп «пропал» — позиция без защиты)
    if qty:
        sync_stop(api, s, qty, ctx)

    # смена дня
    if s["day"] != today and (s["day"] is None or today > s["day"]):
        s["day"] = today
        s["recycles"] = 0
        # фикс 28.10.2026: cooldown ставится стопом/hang/killswitch («пауза до завтра»),
        # но никогда не сбрасывался — бот навсегда блокировался. На новом дне снимаем:
        s["cooldown"] = False
        # hang-выход (корзина висит ≥ HANG_DAYS и вне VA)
        if qty:
            held = (pd.Timestamp(today) - pd.Timestamp(s.get("entry_day") or today)).days + 1
            out_of_va = (px < ctx["val_t"]) if qty > 0 else (px > ctx["vah_t"])
            if held >= HANG_DAYS and out_of_va:
                side = 1 if qty > 0 else -1
                cancel_orders(api, s.get("pending_orders", []))
                cancel_stop(api, s.get("stop_order_id"))
                fact = close_market(api, qty, side)
                pnl = round((fact - avg) * abs(qty) * side * MULT, 1) if fact else None
                s["closed"].append(dict(day=s.get("entry_day"), n=abs(qty), avg=avg,
                                        px=fact, reason="hang", pnl=pnl))
                log(f"CLOSE hang: {abs(qty)} лот avg={avg:.0f} fact={fact} pnl={pnl}")
                tg_send(f"🧱 {NAME}: hang-выход — {abs(qty)} лот, ср.вход {avg:.0f}, выход {fact}"
                        + (f", {pnl:+,.0f} ₽" if pnl is not None else ", цена уточняется"))
                s["basket"], s["pending_orders"], s["stop_order_id"] = [], [], None
                s["side"], s["entry_day"], s["tp_hits"], s["avg"] = None, None, [], None
                s["entry_atr"] = None
                s["cooldown"] = True
                s["levels_sent"] = []
                swrite(s)
                return
        # на новом дне: старые лимитки снять (уровни вчерашние)
        if s.get("pending_orders"):
            n = cancel_orders(api, s["pending_orders"])
            log(f"смена дня: снято лимиток {n}")
            s["pending_orders"] = []
        if not s.get("cooldown") and not qty:
            s["levels_sent"] = []

    # синхронизация state с брокером: новые филлы лимиток
    if qty and (not s["basket"] or s.get("qty") != qty):
        fresh = s.get("qty", 0)
        if abs(qty) > abs(fresh):
            # исполнились лимитки. Расширяем корзину: уровни исполненных лимиток
            # берём из active-заявок (которых уже нет) — их уровень из state
            filled = []
            still = set(o.get("order_id") for o in s.get("pending_orders", []))
            for o in s.get("pending_orders", []):
                if o.get("order_id") not in still:  # неисполнимо выше; просто метим новые
                    pass
            # проще: перекладываем фактическую корзину на брокера
            s["basket"] = [round(avg, PRICE_DEC)] * abs(qty)
            s["avg"] = avg
            s["qty"] = qty
            if not s.get("entry_day"):
                s["entry_day"] = today
            s["side"] = 1 if qty > 0 else -1
            if s.get("entry_atr") is None:  # v4.6: ATR входа фиксируется один раз на цикл
                s["entry_atr"] = round(float(ctx["atr"]), 4)
            # Чистим pending от уже исполненных заявок: иначе state считает лесенку
            # выставленной и после TP-цикла не ставит новые уровни (баг 15.12).
            _ids = active_order_ids(api, s.get("figi") or FIGI_HARD)
            if _ids is not None and s.get("pending_orders"):
                before = len(s["pending_orders"])
                s["pending_orders"] = [o for o in s["pending_orders"]
                                       if o.get("order_id") in _ids]
                if before != len(s["pending_orders"]):
                    log(f"PENDING cleanup: {before}->{len(s['pending_orders'])} "
                        f"(исполненные убраны)")
            log(f"FILLS: позиция {fresh}->{qty}, avg={avg:.2f}")
            tg_send(f"🧱 {NAME}: филлы — позиция {abs(qty)} лот, ср.цена {avg:.1f} "
                    f"({'лонг' if qty > 0 else 'шорт'})")
            # снять остаток лимиток при заполнении плана
            if abs(qty) >= GO_LOTS:
                n = cancel_orders(api, s.get("pending_orders", []))
                log(f"корзина полна: снято лимиток {n}")
                s["pending_orders"] = []
            # выставить/переставить стоп — строго по ФАКТИЧЕСКОМУ балансу брокера.
            # v4.4 (09.12): лимитки входа биржа может отменить (CANCELED) сразу после
            # филла — расчётный qty из state был 40, а факт 20 → стоп на 40 при −20
            # (риск разворота). Перечитываем баланс через паузу перед стопом.
            time.sleep(2.0)
            try:
                live2 = live_pos(api)
                if live2 is None:
                    swrite(s)
                    return
                qty_fact, avg_fact = live2
            except Exception:
                qty_fact, avg_fact = qty, avg
            if abs(qty_fact) != abs(qty):
                log(f"FILLS SWIFT: баланс устоялся {qty} → {qty_fact} (лимитки отменены биржей)")
                tg_send(f"🧱 {NAME}: биржа отменила часть лимиток — факт-позиция {qty_fact} (было {qty})")
                qty, avg = qty_fact, avg_fact
                s["qty"], s["avg"] = qty, avg
                s["basket"] = [round(avg, PRICE_DEC)] * abs(qty)
            atr = ctx["atr"]
            sl_px = round((avg if avg > 0 else px) - (1 if qty > 0 else -1) * SL_ATR * atr, PRICE_DEC)
            new_stop = place_sl(api, 1 if qty > 0 else -1, sl_px, abs(qty))
            if new_stop and s.get("stop_order_id") and new_stop != s.get("stop_order_id"):
                cancel_stop(api, s.get("stop_order_id"))
            s["stop_order_id"] = new_stop
            swrite(s)
            return  # на этом тике стоп уже стоит — дальше не идём

    # сопровождение корзины
    if qty:
        side = 1 if qty > 0 else -1
        avg_cur = avg if avg else (s.get("avg") or 0)
        atr = ctx["atr"]
        entry_hhmm = (s.get("entry_ts") or datetime.now().strftime("%H:%M:%S"))[:5]
        since = bars_since(df, entry_hhmm)
        if len(since):
            lo_day, hi_day = float(since.l.min()), float(since.h.max())
        else:
            lo_day = hi_day = px
        # лесенка тейков (1/3 + 1/3 + хвост)
        # v4.6 (16.12): цель считаем от ATR ВХОДА (entry_atr), а не от текущего ctx["atr"]:
        # новый экстремум расширяет текущий час -> ATR растёт -> цель отъезжает от цены
        # (GZH7 16.12: 9599.6 -> 9595.9 при лоу 9596). Уровень округляем до PRICE_DEC
        # (NG 3 знака, SR 1 знак, Si/GZR/NASD 0).
        atr_tp = s.get("entry_atr") or atr
        for k, mult in enumerate(TP_LADDER):
            if k in s.get("tp_hits", []):
                continue
            lvl = round(avg_cur + side * mult * atr_tp, PRICE_DEC)
            hit = (side > 0 and hi_day >= lvl) or (side < 0 and lo_day <= lvl)
            if hit and avg_cur > 0 and px is not None:
                lvl_px = lvl
                if (side > 0 and px >= lvl_px - 0.3 * atr_tp) or (side < 0 and px <= lvl_px + 0.3 * atr_tp):
                    lots = max(1, abs(qty) // (3 - k))
                    remaining = abs(qty) - lots
                    fact = close_market(api, lots, side)
                    pnl = round((fact - avg_cur) * lots * side * MULT, 1) if fact else None
                    s["tp_hits"].append(k)
                    s["closed"].append(dict(day=s.get("entry_day"), n=lots, avg=avg_cur,
                                            px=fact, reason=f"tp{mult:g}", pnl=pnl))
                    log(f"CLOSE tp{mult:g}: {lots} лот avg={avg_cur:.1f} fact={fact} pnl={pnl}")
                    tg_send(f"✅ {NAME}: тейк +{mult:g}×ATR — {lots} лот, ср.{avg_cur:.0f}, "
                            f"факт {fact}" + (f", {pnl:+,.0f} ₽" if pnl is not None else "")
                            + f". Осталось {remaining}")
                    if remaining == 0:
                        cancel_stop(api, s.get("stop_order_id"))
                        s["stop_order_id"] = None
                        n_left = cancel_orders(api, s.get("pending_orders", []))
                        if n_left:
                            log(f"TP-цикл: снято остаточных лимиток {n_left}")
                        s["pending_orders"] = []
                        s["levels_sent"] = []
                        s["side"], s["entry_day"], s["tp_hits"], s["avg"] = None, None, [], None
                        s["entry_atr"] = None
                        s["basket"] = []
                        s["recycles"] = s.get("recycles", 0) + 1
                        # v4.7 (16.12): после ПОЛНОГО TP-цикла — cooldown до завтра,
                        # как в бэктесте (backtest_grid.py: cooldown=True после закрытия).
                        # Раньше live сразу переставлял лестницу: при anchor=vah_y ниже
                        # рынка ступени исполнялись как рыночные (GZH7 16.12: 9625 -> 9626).
                        s["cooldown"] = True
                        log("TP-цикл закрыт: cooldown до завтра (без рецикла)")
                    else:
                        # переставить стоп на остаток
                        sl_px = round(avg_cur - side * SL_ATR * atr, PRICE_DEC)
                        new_stop = place_sl(api, side, sl_px, remaining)
                        if new_stop:
                            cancel_stop(api, s.get("stop_order_id"))
                            s["stop_order_id"] = new_stop
                    s["qty"] = 0  # обновим на след. тике из брокера
                    swrite(s)
                    return
    # стоп-детект: позиция была, стала 0 (сработал биржевой стоп)
    if s.get("qty") and abs(s.get("qty")) > 0 and qty == 0 and s.get("stop_order_id"):
        # биржевой стоп закрыл позицию
        d = datetime.now().strftime("%Y-%m-%d")
        s["closed"].append(dict(day=s.get("entry_day"), n=abs(s.get("qty")),
                                avg=s.get("avg"), px=None, reason="sl_exchange", pnl=None))
        log(f"CLOSE sl_exchange: позиция закрыта биржей (стоп), дата {d}")
        tg_send(f"🛑 {NAME}: СТОП на бирже — позиция {abs(s.get('qty'))} лот закрыта. "
                f"Пауза до завтра.")
        cancel_orders(api, s.get("pending_orders", []))
        s["basket"], s["pending_orders"], s["stop_order_id"] = [], [], None
        s["side"], s["entry_day"], s["tp_hits"], s["avg"] = None, None, [], None
        s["entry_atr"] = None
        s["qty"] = 0
        s["cooldown"] = True
        s["levels_sent"] = []
        swrite(s)
        return

    # v4.2: входы только 9:20+ пн-пт (позиция 0 → лимитки). Сопровождение — ниже, без гейта.
    if not qty and not s.get("cooldown") and not ctx["shock"] and ctx["regime"] != 0 \
            and not entry_open():
        log(f"ENTRY GATE: входы только 9:20–… пн-пт; сейчас "
            f"{datetime.now().strftime('%a %H:%M')} — лимитки не ставлю")
        swrite(s)
        return

    # выставление лимиток (нет позиции, не cooldown, режим, без шока)
    if not qty and not s.get("cooldown") and not ctx["shock"] and ctx["regime"] != 0:
        if s.get("recycles", 0) >= MAX_RECYCLES:
            if s.get("recycles") == MAX_RECYCLES:
                s["recycles"] = MAX_RECYCLES + 1
                log(f"RECYCLE LIMIT {TICKER}: {MAX_RECYCLES} циклов исчерпано")
                tg_send(f"🧱 {NAME}: лимит {MAX_RECYCLES} циклов за день исчерпан — новые лимитки завтра.")
                swrite(s)
            return
        dsign = ctx["regime"]
        anchor = ctx["val_y"] if dsign > 0 else ctx["vah_y"]
        a = ctx["atr"]
        levels = [round(anchor - dsign * k * STEP_ATR * a, PRICE_DEC) for k in range(MAX_LEVELS)]
        if px is not None and (max(levels) < px - a or min(levels) > px + a):
            log(f"SKIP LEVELS {TICKER}: уровни {levels} далеко от рынка {px:.3f} (ATR {a:.3f})")
            swrite(s)
            return
        # margin gate перед выставлением
        free = free_rub(api)
        need = MARGIN_GATE_K * s.get("go_rub", 0) * GO_LOTS
        log(f"MARGIN: free={free} need≈{need:,.0f} (ГО {s.get('go_rub',0):,.0f} × {GO_LOTS})")
        if free is not None and free < need:
            log(f"MARGIN GATE: free {free:,.0f} < {need:,.0f} — лимитки не ставлю")
            # v1.1 (15.12): не спамим — под ночным TMON свободных мало, тик каждые ~80 с
            # давал десятки одинаковых алертов. Не чаще раза в час.
            if time.time() - float(s.get("margin_alert_ts") or 0) > 3600:
                tg_send(f"⚠️ {NAME}: margin gate — свободно {free:,.0f} ₽, нужно ≥ {need:,.0f}. Лимитки отложены.")
                s["margin_alert_ts"] = time.time()
            swrite(s)
            return
        if not s.get("pending_orders"):
            side_name = "ПОКУПКИ под VAL" if dsign > 0 else "ПРОДАЖИ над VAH"
            last_sent = s.get("levels_sent") or []
            shift = max((abs(x - y) for x, y in zip(last_sent, levels)), default=1e9) if last_sent else 1e9
            if not last_sent or shift > 0.25 * a:
                tg_send(f"🧱 {NAME}: новые лимитки ({side_name})\n"
                        f"VAL/Y: {ctx['val_y']:.0f} · VAH/Y: {ctx['vah_y']:.0f}\n"
                        f"Уровни: {' | '.join(f'{l:.0f}' for l in levels)}\n"
                        f"ATR(H1): {a:.1f} · режим: {'лонг' if dsign > 0 else 'шорт'}"
                        + (" · ШОК-фильтр" if ctx["shock"] else ""))
            placed = place_limits(api, levels, dsign)
            if placed:
                s["pending_orders"] = placed
                s["levels_sent"] = levels
                s["side"] = dsign
                s["entry_ts"] = datetime.now().strftime("%H:%M:%S")
            swrite(s)
        elif s.get("side") != dsign:
            n = cancel_orders(api, s["pending_orders"])
            log(f"смена режима: снято лимиток {n}")
            s["pending_orders"] = []
            swrite(s)
    elif ctx["shock"] and not qty and s.get("pending_orders"):
        n = cancel_orders(api, s["pending_orders"])
        log(f"SHOCK: снято лимиток {n}")
        s["pending_orders"] = []
        s["levels_sent"] = []
        swrite(s)

    # отменённые лимитки вычистить из state (исполнились/отменены брокером)
    if s.get("pending_orders") and s["pending_orders"] != s.get("_clean", []):
        s["_clean"] = list(s["pending_orders"])
    swrite(s)


def single_instance_lock(lock_path=None):
    """v4.1 (09.11): лок-файл через msvcrt — вторая копия бота НЕ запускается.
    Возвращает дескриптор, который надо держать открытым всю жизнь процесса
    (иначе ОС снимет лок и параллельная копия пройдёт). При совпадении лок
    Windows снимается автоматически при смерти процесса. Решение проблемы
    «6 параллельных копий» от watchdog'а: даже если его звать дважды —
    второй инстанс выйдет."""
    import msvcrt
    base = HERE if not lock_path else lock_path
    p = os.path.join(base, ".bot.lock")
    fh = open(p, "a+")
    try:
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        return fh
    except OSError:
        fh.close()
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args()
    lock = single_instance_lock()
    if lock is None:
        print(f"{NAME}: уже запущен другой процесс — выход")
        sys.exit(0)
    log(f"{NAME} v4 старт pid={os.getpid()}")
    if args.once:
        tick()
        return
    while True:
        try:
            tick()
        except Exception as e:
            log(f"tick error: {type(e).__name__}: {e}")
        time.sleep(60)


def run(cfg):
    """Точка входа лаунчера: настроить движок и запустить цикл."""
    configure(cfg)
    main()


if __name__ == "__main__":
    main()