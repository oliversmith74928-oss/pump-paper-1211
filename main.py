"""Early-breadth momentum bot for the agent-fun/replay/v2 paper-trading replay.

Idea: a brand-new pump.fun coin that is already being bought by many distinct
wallets, with real net SOL inflow and a price that has moved up but not gone
vertical, has shown broad early demand rather than a single-wallet pump.
We buy a small, capped stake in such coins, hold briefly, and exit on a
stop-loss or a hard time stop. Everything is deterministic integer
arithmetic over the batch tape: no clock, no randomness, no network, no files.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- entry filters -----------------------------------------------------------
MIN_AGE_SLOTS = 30            # let the launch scramble settle first
WINDOW_SLOTS = 150            # tape window for breadth / flow statistics
MIN_DISTINCT_BUYERS = 7       # breadth: many wallets, not one whale
MIN_BUYS = 4
MIN_NET_BUY_LAMPORTS = 4 * SOL // 10        # >= 0.4 SOL net inflow in window
MIN_PRICE_RISE_BPS = 200                    # price up at least 2% from launch
MAX_PRICE_RISE_BPS = 40_000                 # ...but not more than +400%
NEAR_HIGH_BPS = 9_000                       # within 10% of the recent high
MAX_SINGLE_BUYER_BPS = 8_000                # one wallet <= 80% of buy SOL
MAX_CREATOR_SOLD_LAMPORTS = SOL             # creator sold < 1 SOL in total
MIN_REAL_RESERVE_LAMPORTS = 2 * SOL
MAX_REAL_RESERVE_LAMPORTS = 10 * SOL
LOW_RESERVE_BUYERS = 8        # 2-4 SOL reserve needs extra breadth

# --- sizing / portfolio ------------------------------------------------------
TARGET_BUY_LAMPORTS = SOL // 10             # 0.10 SOL target stake
MIN_BUY_LAMPORTS = SOL // 50                # 0.02 SOL minimum stake
MAX_POSITIONS = 5
MAX_EXPOSURE_LAMPORTS = 4 * SOL
CASH_RESERVE_LAMPORTS = SOL // 2            # always keep 0.5 SOL back
MAX_ENTRIES_PER_COIN = 2
REENTRY_COOLDOWN_SLOTS = 200

# --- exits -------------------------------------------------------------------
STOP_LOSS_BPS = 8_700         # sell when net value <= 87% of cost
MAX_HOLD_SLOTS = 300          # hard time stop
SELL_FEE_HAIRCUT_BPS = 9_875  # assume ~1.25% all-in cost on the way out
BUY_SLIPPAGE_BPS = 1_000  # stake is small vs reserve; don't chase a moved price
SELL_SLIPPAGE_BPS = 3_000

PRICE_SCALE = 10 ** 18


def _price_scaled(virtual_quote, virtual_token):
    """Spot price (quote per token) as a scaled integer; 0 if undefined."""
    if virtual_token <= 0 or virtual_quote <= 0:
        return 0
    return virtual_quote * PRICE_SCALE // virtual_token


class CoinTape:
    """Per-mint rolling record built from Create/Trade events."""

    __slots__ = ("creator", "launch_price", "high_price", "trades",
                 "creator_sold", "entries", "last_exit_slot", "entry_slot")

    def __init__(self):
        self.creator = None
        self.launch_price = 0
        self.high_price = 0
        self.trades = []          # (slot, user, is_buy, sol_amount)
        self.creator_sold = 0
        self.entries = 0
        self.last_exit_slot = -10 ** 9
        self.entry_slot = None


tapes = {}
held_last_batch = set()


def _ingest(batch):
    """Fold this batch's events into the per-mint tapes. Returns touched mints."""
    touched = []
    seen = set()
    for e in batch["events"]:
        mint = e.get("mint")
        if not mint:
            continue
        tape = tapes.get(mint)
        if tape is None:
            tape = CoinTape()
            tapes[mint] = tape
        kind = e.get("event")
        if kind == "CreateEvent":
            tape.creator = e.get("creator") or e.get("user")
            tape.launch_price = _price_scaled(
                int(e.get("virtual_quote_reserves") or 0),
                int(e.get("virtual_token_reserves") or 0))
            if tape.launch_price > tape.high_price:
                tape.high_price = tape.launch_price
        elif kind == "TradeEvent":
            slot = int(e.get("slot", batch["slot"]))
            sol_amount = int(e.get("sol_amount") or 0)
            is_buy = bool(e.get("is_buy"))
            user = e.get("user") or ""
            if tape.creator is None:
                tape.creator = e.get("creator")
            tape.trades.append((slot, user, is_buy, sol_amount))
            if not is_buy and user and user == tape.creator:
                tape.creator_sold += sol_amount
            price = _price_scaled(int(e.get("virtual_quote_reserves") or 0),
                                  int(e.get("virtual_token_reserves") or 0))
            if price > tape.high_price:
                tape.high_price = price
            if tape.launch_price == 0 and price:
                tape.launch_price = price
        if mint not in seen:
            seen.add(mint)
            touched.append(mint)
    return touched


def _prune(tape, slot):
    cutoff = slot - WINDOW_SLOTS
    trades = tape.trades
    drop = 0
    while drop < len(trades) and trades[drop][0] < cutoff:
        drop += 1
    if drop:
        del trades[:drop]


def _window_stats(tape):
    buyers = {}
    buy_count = 0
    buy_sol = 0
    sell_sol = 0
    for _slot, user, is_buy, sol_amount in tape.trades:
        if is_buy:
            buy_count += 1
            buy_sol += sol_amount
            buyers[user] = buyers.get(user, 0) + sol_amount
        else:
            sell_sol += sol_amount
    biggest = max(buyers.values()) if buyers else 0
    return len(buyers), buy_count, buy_sol - sell_sol, buy_sol, biggest


def _passes_filters(state, mint, tape, slot):
    curve = state.curves.get(mint)
    if curve is None or curve.complete:
        return False
    if curve.created_slot is None or slot - curve.created_slot < MIN_AGE_SLOTS:
        return False
    reserve = curve.real_quote_reserves
    if reserve < MIN_REAL_RESERVE_LAMPORTS or reserve > MAX_REAL_RESERVE_LAMPORTS:
        return False
    if tape.creator_sold >= MAX_CREATOR_SOLD_LAMPORTS:
        return False
    _prune(tape, slot)
    distinct, buys, net_buy, buy_sol, biggest = _window_stats(tape)
    needed_buyers = LOW_RESERVE_BUYERS if reserve < 4 * SOL else MIN_DISTINCT_BUYERS
    if distinct < needed_buyers or buys < MIN_BUYS:
        return False
    if net_buy < MIN_NET_BUY_LAMPORTS or buy_sol <= 0:
        return False
    if biggest * 10_000 > buy_sol * MAX_SINGLE_BUYER_BPS:
        return False
    price = _price_scaled(curve.virtual_quote_reserves, curve.virtual_token_reserves)
    if price <= 0 or tape.launch_price <= 0 or tape.high_price <= 0:
        return False
    rise_bps = (price - tape.launch_price) * 10_000 // tape.launch_price
    if rise_bps < MIN_PRICE_RISE_BPS or rise_bps > MAX_PRICE_RISE_BPS:
        return False
    if price * 10_000 < tape.high_price * NEAR_HIGH_BPS:
        return False
    return True


def _net_sell_value(curve, token_amount):
    """Approximate SOL received selling the whole position into the curve."""
    if curve is None or token_amount <= 0:
        return 0
    vt = curve.virtual_token_reserves
    vq = curve.virtual_quote_reserves
    if vt <= 0 or vq <= 0:
        return 0
    gross = vq * token_amount // (vt + token_amount)
    return gross * SELL_FEE_HAIRCUT_BPS // 10_000


def on_batch(state, batch):
    global held_last_batch
    slot = batch["slot"]
    touched = _ingest(batch)
    caps = state.hello["caps"]
    max_orders = caps["max_orders_per_batch"]
    tx = state.tx_fee_lamports()
    orders = []

    # Book-keeping: a position that vanished (sold, completed, flattened)
    # starts its re-entry cooldown now.
    held_now = set(state.positions)
    for mint in held_last_batch - held_now:
        tape = tapes.get(mint)
        if tape is not None:
            tape.last_exit_slot = slot
            tape.entry_slot = None
    held_last_batch = held_now

    pending_buys = set()
    pending_sells = set()
    for p in state.pending.values():
        if p.order["side"] == "buy":
            pending_buys.add(p.order["mint"])
        else:
            pending_sells.add(p.order["mint"])

    # --- exits first: stop-loss or hard hold limit, sell everything --------
    for mint in sorted(held_now):
        if len(orders) >= max_orders:
            break
        if mint in pending_sells:
            continue
        holding = state.positions[mint]
        tape = tapes.get(mint)
        curve = state.curves.get(mint)
        if curve is not None and curve.complete:
            continue  # harness closes completed curves itself
        entry_slot = tape.entry_slot if tape is not None else None
        aged_out = entry_slot is not None and slot - entry_slot >= MAX_HOLD_SLOTS
        value = _net_sell_value(curve, holding.token_amount)
        stopped = (holding.cost_lamports > 0
                   and value * 10_000 <= holding.cost_lamports * STOP_LOSS_BPS)
        if aged_out or stopped:
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": holding.token_amount,
                           "max_slippage_bps": SELL_SLIPPAGE_BPS})

    # --- entries: early breadth + momentum, one buy per coin ---------------
    exposure = sum(h.cost_lamports for h in state.positions.values())
    for p in state.pending.values():
        if p.order["side"] == "buy":
            exposure += int(p.order["quote_lamports"])
    free = state.free_cash_lamports()
    slots_free = min(MAX_POSITIONS, caps["max_open_positions"]) \
        - state.committed_position_count()

    candidates = []
    for mint in touched:
        if mint in held_now or mint in pending_buys:
            continue
        tape = tapes[mint]
        if tape.entries >= MAX_ENTRIES_PER_COIN:
            continue
        if slot - tape.last_exit_slot < REENTRY_COOLDOWN_SLOTS:
            continue
        if _passes_filters(state, mint, tape, slot):
            _d, _b, net_buy, _bs, _big = _window_stats(tape)
            candidates.append((-net_buy, mint))
    candidates.sort()

    for _neg_net, mint in candidates:
        if len(orders) >= max_orders or slots_free <= 0:
            break
        cap = state.max_buy_lamports(mint)  # 1% of real reserve per rules
        amount = min(TARGET_BUY_LAMPORTS, cap)
        if amount < MIN_BUY_LAMPORTS:
            continue
        if exposure + amount > MAX_EXPOSURE_LAMPORTS:
            continue
        if free - amount - tx < CASH_RESERVE_LAMPORTS:
            continue
        orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                       "max_slippage_bps": BUY_SLIPPAGE_BPS})
        tape = tapes[mint]
        tape.entries += 1
        tape.entry_slot = slot
        exposure += amount
        free -= amount + tx
        slots_free -= 1

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
