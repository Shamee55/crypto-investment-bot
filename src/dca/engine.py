import logging
from datetime import datetime, timedelta

from binance.client import Client as BinanceClient
from binance.exceptions import BinanceAPIException

from src.config import settings
from src.db.database import get_db

logger = logging.getLogger(__name__)

FREQ_DELTA = {
    "daily": timedelta(days=1),
    "weekly": timedelta(weeks=1),
    "biweekly": timedelta(weeks=2),
    "monthly": timedelta(days=30),
}


def get_binance_client() -> BinanceClient:
    client = BinanceClient(settings.binance_api_key, settings.binance_api_secret)
    if settings.binance_testnet:
        client.API_URL = "https://testnet.binance.vision/api"
    return client


async def get_active_plans() -> list[dict]:
    db = await get_db()
    try:
        cursor = await db.execute(
            "SELECT id, symbol, amount_usdt, frequency, next_run FROM dca_plans WHERE active = 1"
        )
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]
    finally:
        await db.close()


async def execute_dca_buy(plan: dict) -> dict | None:
    symbol = plan["symbol"].upper()
    pair = f"{symbol}{settings.base_currency}"
    amount = plan["amount_usdt"]

    client = get_binance_client()
    try:
        ticker = client.get_symbol_ticker(symbol=pair)
        price = float(ticker["price"])
        quantity = round(amount / price, 6)

        order = client.create_order(
            symbol=pair,
            side="BUY",
            type="MARKET",
            quoteOrderQty=amount,
        )

        filled_qty = float(order.get("executedQty", quantity))
        filled_price = amount / filled_qty if filled_qty > 0 else price

        db = await get_db()
        try:
            await db.execute(
                "INSERT INTO transactions (symbol, side, quantity, price, total, source) VALUES (?, ?, ?, ?, ?, ?)",
                (symbol, "BUY", filled_qty, filled_price, amount, "dca"),
            )

            freq = plan.get("frequency", "weekly")
            delta = FREQ_DELTA.get(freq, timedelta(weeks=1))
            next_run = datetime.utcnow() + delta
            await db.execute("UPDATE dca_plans SET next_run = ? WHERE id = ?", (next_run.isoformat(), plan["id"]))
            await db.commit()
        finally:
            await db.close()

        return {
            "symbol": symbol,
            "quantity": filled_qty,
            "price": filled_price,
            "total": amount,
            "order_id": order.get("orderId"),
        }

    except BinanceAPIException as e:
        logger.error("Binance DCA buy failed for %s: %s", symbol, e)
        return None


async def run_dca(on_buy=None):
    plans = await get_active_plans()
    now = datetime.utcnow()

    for plan in plans:
        next_run = plan.get("next_run")
        if next_run and datetime.fromisoformat(next_run) > now:
            continue

        result = await execute_dca_buy(plan)
        if result and on_buy:
            await on_buy(result)
