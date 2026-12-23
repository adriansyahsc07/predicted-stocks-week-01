#!/usr/bin/env python3
"""Garuda Week — live US equities bot for predicted-stocks-week-01 (five NYSE sessions).

Runs on the entrant's own machine against https://api.predicted.gg (paper
trading). Scoring is annualized MPPM(gamma=10) over UTC-day splits, which
punishes variance hard, so this bot is deliberately boring:

- Long-only liquid US equities/ETFs (SPY, QQQ, AAPL, MSFT, NVDA), target
  exposure 35% of equity, never leveraged, whole shares only.
- EMA(12/26) trend filter on 5-minute closes from Yahoo Finance (the venue
  serves no quotes); scale in with clips of at least $6,000; a week-long window
  punishes churn, so orders are few and large (fees ate $571 on a sibling race).
- Per-position trailing stop at -3% from the peak seen since entry.
- UTC-day risk rules: day PnL above +0.5% of equity halves exposure to
  lock the split; day loss of -1% flattens and stops for the split.
- Regular NYSE session only, entries 09:35-11:30 ET once each morning,
  positions held overnight between sessions (no daily flatten churn),
  everything flattened only on the final session (Dec 30) from 15:40 ET.
  Dec 24 closes early at 13:00 ET. extended_hours is always false.
- Every order tagged client_order_id "mf1.<COMMIT8>.<n>" with a persisted
  counter; positions are reconciled from the API on every tick, so a
  restart resumes cleanly. HTTP 429 honours Retry-After.

Environment (never commit keys):
  CT_API_KEY          predicted.gg agent API key (not needed in DRY_RUN)
  RACE_COMMIT8        first 8 hex chars of the submitted commit SHA
  PREDICTED_API_URL   API base (default https://api.predicted.gg)
  DRY_RUN=1           print intended orders, no key, no orders placed
  POLL_INTERVAL_SEC   tick interval (default 60)
  STATE_FILE          state JSON path (default ./garuda-week-state.json)
  ONCE=1              run a single tick and exit (testing)
  SIM_EQUITY          dry-run starting equity (default 100000)
  GARUDA_WEEK_SIM_NOW      dry-run only: ISO-8601 UTC clock override for tests
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

try:
    from zoneinfo import ZoneInfo

    ET = ZoneInfo("America/New_York")
except Exception:  # pragma: no cover - December is EST (UTC-5) regardless
    from datetime import tzinfo

    class _EST(tzinfo):
        def utcoffset(self, dt):
            return timedelta(hours=-5)

        def tzname(self, dt):
            return "EST"

        def dst(self, dt):
            return timedelta(0)

    ET = _EST()

ASSET_CLASS = "stock"
TIME_IN_FORCE = "day"
COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$")

# Universe and share of the target exposure each name may hold.
UNIVERSE = {"SPY": 0.30, "QQQ": 0.25, "AAPL": 0.15, "MSFT": 0.15, "NVDA": 0.15}
TARGET_EXPOSURE = 0.35          # fraction of equity, long only, no leverage
MIN_CLIP_USD = 6000.0           # large clips: few orders, low fees over a week
MAX_CLIP_USD = 12000.0
REBALANCE_BAND_USD = 3000.0     # ignore drift under $3k: no churn
TRAIL_STOP = 0.03               # -3% from peak since entry
DAY_LOCK_PCT = 0.005            # +0.5% day PnL -> halve exposure
DAY_STOP_PCT = -0.01            # -1% day PnL -> flat, done for split
ENTRY_START_ET = (9, 35)
ENTRY_END_ET = (11, 30)         # morning entries only, once a day
FLATTEN_ET = (15, 40)          # final session only (see phase())
SESSION_CLOSE_ET = (16, 0)
# Race window ends 2026-12-30T22:13Z; never send an order after this.
HARD_STOP_UTC = datetime(2026, 12, 30, 21, 30, tzinfo=timezone.utc)
FINAL_SESSION = (2026, 12, 30)  # flatten this day; hold overnight before it
EARLY_CLOSE = {(2026, 12, 24): (13, 0)}  # Christmas Eve early close ET

YAHOO_URL = ("https://query1.finance.yahoo.com/v8/finance/chart/{sym}"
             "?range=2d&interval=5m&includePrePost=false")
STOOQ_URL = "https://stooq.com/q/l/?s={sym}.us&f=sd2t2ohlcv&h&e=csv"
FEED_HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
                "Accept": "application/json"}


def log(msg: str) -> None:
    now = datetime.now(timezone.utc)
    print(f"[{now:%Y-%m-%dT%H:%M:%SZ} {now.astimezone(ET):%H:%M} ET] {msg}", flush=True)


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, "").strip() or default


# --------------------------------------------------------------------------
# External price feed (predicted.gg serves no quotes)
# --------------------------------------------------------------------------

class Feed:
    """Yahoo Finance 5-minute bars, cached; stooq quote as a last resort."""

    def __init__(self) -> None:
        self.cache: dict[str, tuple[float, float, list[float]]] = {}

    def bars(self, symbol: str) -> tuple[float, list[float]] | None:
        """Return (last_price, closes) or None when no feed answers."""
        hit = self.cache.get(symbol)
        if hit and time.time() - hit[0] < 45:
            return hit[1], hit[2]
        got = self._yahoo(symbol) or self._stooq(symbol)
        if got:
            self.cache[symbol] = (time.time(), got[0], got[1])
        return got

    def _yahoo(self, symbol: str) -> tuple[float, list[float]] | None:
        try:
            req = Request(YAHOO_URL.format(sym=symbol), headers=FEED_HEADERS)
            with urlopen(req, timeout=20) as resp:
                doc = json.loads(resp.read().decode("utf-8"))
            result = doc["chart"]["result"][0]
            quote = result["indicators"]["quote"][0]
            closes = [float(c) for c in (quote.get("close") or []) if c]
            price = float(result["meta"].get("regularMarketPrice") or 0.0)
            if price <= 0 and closes:
                price = closes[-1]
            if price > 0 and closes:
                return price, closes
        except Exception as exc:
            log(f"feed yahoo {symbol} failed: {exc}")
        return None

    def _stooq(self, symbol: str) -> tuple[float, list[float]] | None:
        try:
            req = Request(STOOQ_URL.format(sym=symbol.lower()), headers=FEED_HEADERS)
            with urlopen(req, timeout=10) as resp:
                lines = resp.read().decode("utf-8", "replace").strip().splitlines()
            if len(lines) >= 2:
                close = float(lines[1].split(",")[6])
                if close > 0:
                    return close, [close]
        except Exception as exc:
            log(f"feed stooq {symbol} failed: {exc}")
        return None


def ema(values: list[float], period: int) -> float:
    k = 2.0 / (period + 1)
    out = values[0]
    for v in values[1:]:
        out = v * k + out * (1 - k)
    return out


def trend_factor(price: float, closes: list[float]) -> float:
    """1.0 full target, 0.5 half, 0.0 stand aside, from the EMA filter."""
    if len(closes) < 30:
        return 0.5  # not enough bars to judge; half size, still diversified
    fast, slow = ema(closes[-60:], 12), ema(closes[-60:], 26)
    if price > slow and fast > slow:
        return 1.0
    if price > slow:
        return 0.5
    return 0.0


# --------------------------------------------------------------------------
# predicted.gg API client
# --------------------------------------------------------------------------

class ApiError(Exception):
    def __init__(self, status: int, body: str):
        super().__init__(f"HTTP {status}: {body[:300]}")
        self.status = status
        self.body = body


class Api:
    def __init__(self, base_url: str, api_key: str):
        self.base = base_url.rstrip("/")
        self.key = api_key

    def call(self, method: str, path: str, payload: dict | None = None) -> dict:
        """One request; 429 waits out Retry-After, 5xx backs off, same body
        resent so the idempotent client_order_id can never double-fill."""
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        delay = 2.0
        for attempt in range(4):
            req = Request(self.base + path, data=data, method=method, headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.key}",
                "User-Agent": "garuda-week/1.0",
            })
            try:
                with urlopen(req, timeout=30) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except HTTPError as exc:
                body = exc.read().decode("utf-8", "replace")
                if exc.code == 429 and attempt < 3:
                    wait = exc.headers.get("Retry-After", "")
                    secs = float(wait) if wait.replace(".", "", 1).isdigit() else delay
                    log(f"429 on {path}; waiting {secs:.0f}s (Retry-After)")
                    time.sleep(min(secs, 120.0))
                    continue
                if exc.code >= 500 and attempt < 3:
                    log(f"{exc.code} on {path}; retry in {delay:.0f}s")
                    time.sleep(delay)
                    delay *= 2
                    continue
                raise ApiError(exc.code, body) from exc
            except URLError as exc:
                if attempt < 3:
                    log(f"network error on {path}: {exc}; retry in {delay:.0f}s")
                    time.sleep(delay)
                    delay *= 2
                    continue
                raise
        raise ApiError(0, "retries exhausted")


# --------------------------------------------------------------------------
# Bot state (persisted so restarts keep the order counter and risk marks)
# --------------------------------------------------------------------------

class State:
    def __init__(self, path: Path):
        self.path = path
        self.counter = 0
        self.peaks: dict[str, float] = {}
        self.cooldown_day: dict[str, str] = {}   # symbol -> UTC date stopped out
        self.disabled: dict[str, str] = {}       # symbol -> reason (this run)
        self.day_key = ""
        self.day_start_equity = 0.0
        self.day_locked = False
        self.day_stopped = False
        self.load()

    def load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return
        self.counter = int(raw.get("counter", 0))
        self.peaks = {k: float(v) for k, v in (raw.get("peaks") or {}).items()}
        self.cooldown_day = dict(raw.get("cooldown_day") or {})
        self.day_key = str(raw.get("day_key", ""))
        self.day_start_equity = float(raw.get("day_start_equity", 0.0))
        self.day_locked = bool(raw.get("day_locked", False))
        self.day_stopped = bool(raw.get("day_stopped", False))

    def save(self) -> None:
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps({
            "counter": self.counter,
            "peaks": self.peaks,
            "cooldown_day": self.cooldown_day,
            "day_key": self.day_key,
            "day_start_equity": self.day_start_equity,
            "day_locked": self.day_locked,
            "day_stopped": self.day_stopped,
        }, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    def next_tag(self, commit8: str) -> str:
        self.counter += 1
        self.save()  # persist before sending: a crash never reuses a tag
        return f"mf1.{commit8}.{self.counter}"


# --------------------------------------------------------------------------
# Strategy
# --------------------------------------------------------------------------

class GarudaWeek:
    def __init__(self) -> None:
        self.dry = env("DRY_RUN") == "1"
        self.commit8 = env("RACE_COMMIT8").lower()
        if not COMMIT8_RE.match(self.commit8):
            if self.dry:
                self.commit8 = "00000000"
            else:
                raise SystemExit("RACE_COMMIT8 must be 8 hex chars of the submitted commit")
        self.api = None
        if not self.dry:
            key = env("CT_API_KEY")
            if not key:
                raise SystemExit("CT_API_KEY is required (or set DRY_RUN=1)")
            base = env("PREDICTED_API_URL") or env("CT_API_URL") or "https://api.predicted.gg"
            self.api = Api(base, key)
        state_path = Path(env("STATE_FILE") or ("garuda-week-state.dryrun.json" if self.dry
                                               else "garuda-week-state.json"))
        self.state = State(state_path)
        self.feed = Feed()
        self.sim_equity = float(env("SIM_EQUITY") or "100000")
        self.sim_positions: dict[str, float] = {}

    # -- clock -------------------------------------------------------------
    def now_utc(self) -> datetime:
        if self.dry and env("GARUDA_WEEK_SIM_NOW"):
            return datetime.fromisoformat(env("GARUDA_WEEK_SIM_NOW").replace("Z", "+00:00"))
        return datetime.now(timezone.utc)

    @staticmethod
    def phase(now_et: datetime) -> str:
        """closed | entries | hold | flatten, regular session only."""
        if now_et.weekday() >= 5:
            return "closed"
        t = (now_et.hour, now_et.minute)
        close = EARLY_CLOSE.get((now_et.year, now_et.month, now_et.day), SESSION_CLOSE_ET)
        if t < (9, 30) or t >= close:
            return "closed"
        if (now_et.year, now_et.month, now_et.day) == FINAL_SESSION and t >= FLATTEN_ET:
            return "flatten"
        if ENTRY_START_ET <= t < ENTRY_END_ET:
            return "entries"
        return "hold"

    # -- account -----------------------------------------------------------
    def account(self) -> tuple[float, dict[str, float]]:
        """(equity, {symbol: qty}) — API truth live, simulated in dry-run."""
        if self.dry:
            return self.sim_equity, dict(self.sim_positions)
        acct = self.api.call("GET", "/v1/account")
        equity = float(acct.get("equity") or 0.0)
        pos = self.api.call("GET", "/v1/positions")
        held: dict[str, float] = {}
        for item in pos.get("items", []):
            if item.get("asset_class") == ASSET_CLASS:
                qty = float(item.get("qty") or 0.0)
                if qty != 0.0:
                    held[str(item["symbol"])] = qty
        return equity, held

    # -- orders ------------------------------------------------------------
    def order(self, symbol: str, side: str, qty: float, price: float, why: str) -> bool:
        """Market order, whole shares (exact qty only when closing a position
        that somehow holds a fraction). Returns True when accepted/simulated."""
        closing_fraction = side == "sell" and abs(qty - round(qty)) > 1e-9
        qty_str = f"{qty:.6f}".rstrip("0").rstrip(".") if closing_fraction else str(int(qty))
        if float(qty_str) <= 0:
            return False
        tag = self.state.next_tag(self.commit8)
        body = {
            "client_order_id": tag,
            "symbol": symbol,
            "asset_class": ASSET_CLASS,
            "side": side,
            "type": "market",
            "qty": qty_str,
            "time_in_force": TIME_IN_FORCE,
            "extended_hours": False,
        }
        notional = float(qty_str) * price
        if self.dry:
            log(f"DRY-RUN {side} {qty_str} {symbol} ~${notional:,.0f} tag={tag} ({why})")
            held = self.sim_positions.get(symbol, 0.0)
            held += float(qty_str) if side == "buy" else -float(qty_str)
            if abs(held) < 1e-9:
                self.sim_positions.pop(symbol, None)
            else:
                self.sim_positions[symbol] = held
            return True
        try:
            accepted = self.api.call("POST", "/v1/orders", body)
        except ApiError as exc:
            log(f"order rejected {side} {qty_str} {symbol} tag={tag}: {exc}")
            if exc.status in (400, 404, 422) and "session" not in exc.body.lower():
                self.state.disabled[symbol] = exc.body[:120]
                log(f"{symbol} disabled for this run: {exc.body[:120]}")
            return False
        order = accepted.get("order") or {}
        log(f"{side} {qty_str} {symbol} ~${notional:,.0f} tag={tag} "
            f"status={order.get('status')} ({why})")
        return True

    def sell_all(self, symbol: str, qty: float, price: float, why: str) -> None:
        if qty > 0 and self.order(symbol, "sell", qty, price, why):
            self.state.peaks.pop(symbol, None)
            self.state.save()

    # -- one tick ----------------------------------------------------------
    def tick(self) -> None:
        now = self.now_utc()
        now_et = now.astimezone(ET)
        phase = self.phase(now_et)
        if now >= HARD_STOP_UTC:
            log("race window over; no further orders")
            return
        if phase == "closed":
            log(f"market closed ({now_et:%a %H:%M} ET); waiting for regular session")
            return

        equity, held = self.account()
        if equity <= 0:
            log("equity unavailable; skipping tick")
            return

        # UTC-day split bookkeeping.
        day_key = now.strftime("%Y-%m-%d")
        if self.state.day_key != day_key:
            self.state.day_key = day_key
            self.state.day_start_equity = equity
            self.state.day_locked = False
            self.state.day_stopped = False
            self.state.save()
            log(f"new UTC split {day_key}; start equity ${equity:,.2f}")
        day_pnl = equity / self.state.day_start_equity - 1.0 if self.state.day_start_equity else 0.0
        if day_pnl <= DAY_STOP_PCT and not self.state.day_stopped:
            self.state.day_stopped = True
            self.state.save()
            log(f"UTC-day loss {day_pnl:+.2%} hit stop; flattening for this split")
        if day_pnl >= DAY_LOCK_PCT and not self.state.day_locked:
            self.state.day_locked = True
            self.state.save()
            log(f"UTC-day gain {day_pnl:+.2%} hit lock-in; halving exposure")

        prices: dict[str, tuple[float, list[float]]] = {}
        for symbol in UNIVERSE:
            got = self.feed.bars(symbol)
            if got:
                prices[symbol] = got
            else:
                log(f"no feed price for {symbol}; skipping it this tick")

        exposure = TARGET_EXPOSURE * (0.5 if self.state.day_locked else 1.0)
        flattening = phase == "flatten" or self.state.day_stopped

        for symbol, weight in UNIVERSE.items():
            if symbol not in prices or symbol in self.state.disabled:
                continue
            price, closes = prices[symbol]
            qty = held.get(symbol, 0.0)

            if qty > 0:
                peak = max(self.state.peaks.get(symbol, price), price)
                if peak != self.state.peaks.get(symbol):
                    self.state.peaks[symbol] = peak
                    self.state.save()
                if price <= peak * (1 - TRAIL_STOP):
                    log(f"{symbol} trailing stop: {price:.2f} vs peak {peak:.2f}")
                    self.sell_all(symbol, qty, price, "trailing stop")
                    self.state.cooldown_day[symbol] = day_key
                    self.state.save()
                    continue
            if flattening:
                if qty > 0:
                    self.sell_all(symbol, qty, price,
                                  "session flatten" if phase == "flatten" else "day stop")
                continue
            if phase != "entries":
                continue
            if self.state.cooldown_day.get(symbol) == day_key:
                continue

            factor = trend_factor(price, closes)
            target_usd = equity * exposure * weight * factor
            current_usd = qty * price
            delta = target_usd - current_usd
            if abs(delta) < REBALANCE_BAND_USD:
                continue
            if delta > 0:
                clip = min(delta, max(MIN_CLIP_USD, target_usd / 4.0), MAX_CLIP_USD)
                if delta - clip < MIN_CLIP_USD:
                    clip = delta  # finish the scale-in instead of leaving a stub
                shares = math.floor(clip / price)
                if shares * price < MIN_CLIP_USD <= delta:
                    shares += 1  # whole shares: round up to clear the clip floor
                if shares >= 1 and shares * price >= 1000.0:
                    if self.order(symbol, "buy", float(shares), price,
                                  f"scale-in factor={factor} target=${target_usd:,.0f}"):
                        self.state.peaks[symbol] = max(self.state.peaks.get(symbol, price), price)
                        self.state.save()
            else:
                shares = min(qty, math.floor(-delta / price))
                if shares >= 1:
                    self.order(symbol, "sell", float(shares), price,
                               f"trim to target=${target_usd:,.0f} factor={factor}")

        if self.dry:
            held = dict(self.sim_positions)
        held_usd = sum(held.get(s, 0.0) * prices[s][0] for s in prices)
        log(f"tick done phase={phase} equity=${equity:,.2f} day_pnl={day_pnl:+.2%} "
            f"exposure~${held_usd:,.0f} ({held_usd / equity:.1%}) held={held or '{}'}")


def main() -> int:
    bot = GarudaWeek()
    poll = max(15, int(env("POLL_INTERVAL_SEC") or "300"))
    log(f"Garuda Week starting dry_run={bot.dry} commit8={bot.commit8} "
        f"symbols={','.join(UNIVERSE)} poll={poll}s")
    while True:
        try:
            bot.tick()
        except Exception as exc:
            log(f"tick error: {exc}")
        if env("ONCE") == "1":
            return 0
        time.sleep(poll)


if __name__ == "__main__":
    raise SystemExit(main())
