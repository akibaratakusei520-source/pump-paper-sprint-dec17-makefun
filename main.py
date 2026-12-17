"""Selective-momentum paper bot for the Pump.fun 6H replay.

Wire protocol: the harness sends a hello line, then one batch per slot;
this bot answers each batch with its orders for that slot. Capital
preservation first: it only buys a coin after several trades have
already lifted its price and real reserves, stakes a small fixed
amount, and exits on a hard take-profit, stop-loss or time stop.
Paper money only; no real funds are traded.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL
STAKE = SOL // 33                # about 0.03 SOL per coin
MIN_REAL_RESERVE = 2 * SOL       # other buyers must already be in
MAX_REAL_RESERVE = 45 * SOL      # too late once the curve is crowded
MIN_TRADES = 8
MIN_RISE = 1.15                  # price up at least 15% from first sight
MAX_AGE_SLOTS = 2400             # only fresh coins, roughly 16 minutes
TAKE_PROFIT = 1.8
STOP_LOSS = 0.55
MAX_HOLD_SLOTS = 7500            # roughly 50 minutes, then leave
SLIPPAGE_BPS = 800

first_price = {}   # mint -> price when first seen
entry_price = {}   # mint -> price when our buy was decided
entry_slot = {}    # mint -> slot when our buy was decided
decided = set()    # mints already bought or passed for good
selling = set()    # mints with a sell already sent


def price_of(curve):
    if curve.virtual_token_reserves <= 0:
        return None
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def on_batch(state, batch):
    caps = state.hello["caps"]
    tx = state.tx_fee_lamports()
    free = state.free_cash_lamports()
    slots_left = caps["max_open_positions"] - state.committed_position_count()
    orders = []

    for mint, curve in state.curves.items():
        p = price_of(curve)
        if p is not None and mint not in first_price:
            first_price[mint] = p

    # A mint no longer held has finished selling; forget its exit flag.
    selling.intersection_update(state.positions)

    # Exits first: every held coin is checked on every batch/slot.
    for mint, holding in list(state.positions.items()):
        if mint in selling or len(orders) >= caps["max_orders_per_batch"]:
            continue
        curve = state.curves.get(mint)
        p = price_of(curve) if curve else None
        base = entry_price.get(mint)
        held = state.slot - entry_slot.get(mint, state.slot)
        exit_now = held >= MAX_HOLD_SLOTS
        if p is not None and base:
            exit_now = exit_now or p >= base * TAKE_PROFIT or p <= base * STOP_LOSS
        if exit_now and free >= tx:
            orders.append({
                "side": "sell",
                "mint": mint,
                "token_amount": holding.token_amount,
                "max_slippage_bps": SLIPPAGE_BPS,
            })
            selling.add(mint)
            free -= tx

    # Entries: confirmed momentum on a fresh coin, small fixed stake.
    for mint, curve in state.curves.items():
        if len(orders) >= caps["max_orders_per_batch"] or slots_left <= 0:
            break
        if mint in decided or mint in state.positions or curve.complete:
            continue
        if curve.created_slot is None or state.slot - curve.created_slot > MAX_AGE_SLOTS:
            continue
        if curve.trades < MIN_TRADES:
            continue
        if not (MIN_REAL_RESERVE <= curve.real_quote_reserves <= MAX_REAL_RESERVE):
            continue
        p = price_of(curve)
        start = first_price.get(mint)
        if p is None or not start or p < start * MIN_RISE:
            continue
        cap = state.max_buy_lamports(mint)
        amount = min(cap, STAKE)
        if amount < SOL // 200 or free < amount + tx:
            continue
        decided.add(mint)
        entry_price[mint] = p
        entry_slot[mint] = state.slot
        orders.append({
            "side": "buy",
            "mint": mint,
            "quote_lamports": amount,
            "max_slippage_bps": SLIPPAGE_BPS,
        })
        free -= amount + tx
        slots_left -= 1
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
