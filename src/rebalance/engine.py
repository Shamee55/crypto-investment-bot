import logging

from binance.client import Client as BinanceClient
from binance.exceptions import BinanceAPIException

from src.config import settings
from src.db.database import get_db
from src.dca.engine import get_binance_client

logger = logging.getLogger(__name__)


async def get_portfolio_targets() -> list[dict]:
    db = await get_db()
    try:
        cursor = await db.execute("SELECT symbol, target_pct FROM portfolio WHERE target_pct > 0")
        return [dict(r) for r in await cursor.fetchall()]
    finally:
        await db.close()


async def get_current_balances(client: BinanceClient, symbols: list[str]) -> dict[str, float]:
    balances = {}
    try:
        account = client.get_account()
        for bal in account.get("balances", []):
            asset = bal["asset"]
            if asset in symbols or asset == settings.base_currency:
                free = float(bal["free"])
                if free > 0:
                    balances[asset] = free
    except BinanceAPIException as e:
        logger.error("Error fetching balances: %s", e)
    return balances


def calculate_rebalance(targets: list[dict], balances: dict[str, float], prices: dict[str, float]) -> list[dict]:
    total_value = 0.0
    for t in targets:
        sym = t["symbol"]
        qty = balances.get(sym, 0)
        price = prices.get(sym, 0)
        total_value += qty * price

    base_balance = balances.get(settings.base_currency, 0)
    total_value += base_balance

    if total_value <= 0:
        return []

    trades = []
    for t in targets:
        sym = t["symbol"]
        target_pct = t["target_pct"] / 100
        current_qty = balances.get(sym, 0)
        price = prices.get(sym, 0)
        if price <= 0:
            continue

        current_value = current_qty * price
        target_value = total_value * target_pct
        diff_value = target_value - current_value
        diff_pct = abs(diff_value / target_value) * 100 if target_value > 0 else 0

        if diff_pct < 5:
            continue

        side = "BUY" if diff_value > 0 else "SELL"
        quantity = abs(diff_value) / price

        trades.append({
            "symbol": sym,
            "side": side,
            "quantity": round(quantity, 6),
            "value_usdt": round(abs(diff_value), 2),
            "current_pct": round((current_value / total_value) * 100, 1),
            "target_pct": round(target_pct * 100, 1),
        })

    return trades


async def execute_rebalance_trade(trade: dict) -> dict | None:
    client = get_binance_client()
    pair = f"{trade['symbol']}{settings.base_currency}"
    try:
        order = client.create_order(
            symbol=pair,
            side=trade["side"],
            type="MARKET",
            quoteOrderQty=trade["value_usdt"],
        )

        filled_qty = float(order.get("executedQty", 0))
        filled_total = float(order.get("cummulativeQuoteQty", 0))
        filled_price = filled_total / filled_qty if filled_qty > 0 else 0

        db = await get_db()
        try:
            await db.execute(
                "INSERT INTO transactions (symbol, side, quantity, price, total, source) VALUES (?, ?, ?, ?, ?, ?)",
                (trade["symbol"], trade["side"], filled_qty, filled_price, filled_total, "rebalance"),
            )
            await db.commit()
        finally:
            await db.close()

        return {"symbol": trade["symbol"], "side": trade["side"], "quantity": filled_qty, "price": filled_price, "total": filled_total}

    except BinanceAPIException as e:
        logger.error("Rebalance trade failed for %s: %s", trade["symbol"], e)
        return None


async def analyze_rebalance(on_proposal=None) -> list[dict]:
    targets = await get_portfolio_targets()
    if not targets:
        return []

    client = get_binance_client()
    symbols = [t["symbol"] for t in targets]
    balances = await get_current_balances(client, symbols)

    prices = {}
    for sym in symbols:
        pair = f"{sym}{settings.base_currency}"
        try:
            ticker = client.get_symbol_ticker(symbol=pair)
            prices[sym] = float(ticker["price"])
        except BinanceAPIException:
            logger.error("Could not get price for %s", pair)

    trades = calculate_rebalance(targets, balances, prices)

    if trades and on_proposal:
        await on_proposal(trades)

    return trades
