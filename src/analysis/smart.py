import logging
from datetime import datetime

from src.db.database import get_db
from src.market.monitor import SYMBOL_TO_COINGECKO

logger = logging.getLogger(__name__)


async def get_bot_setting(key: str, default: str = "") -> str:
    db = await get_db()
    try:
        cursor = await db.execute("SELECT value FROM bot_settings WHERE key = ?", (key,))
        row = await cursor.fetchone()
        return row["value"] if row else default
    finally:
        await db.close()


async def set_bot_setting(key: str, value: str):
    db = await get_db()
    try:
        await db.execute(
            "INSERT INTO bot_settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = ?",
            (key, value, value),
        )
        await db.commit()
    finally:
        await db.close()


async def is_auto_buy_enabled() -> bool:
    return (await get_bot_setting("auto_buy_enabled", "1")) == "1"


async def analyze_market(symbol: str) -> dict:
    db = await get_db()
    try:
        cursor = await db.execute(
            "SELECT price, rsi, sma_20, sma_50, recorded_at FROM price_history "
            "WHERE symbol = ? ORDER BY id DESC LIMIT 50",
            (symbol,),
        )
        rows = await cursor.fetchall()
    finally:
        await db.close()

    if not rows:
        return {"symbol": symbol, "signal": "NEUTRO", "score": 0, "reasons": ["Sem dados suficientes"]}

    latest = rows[0]
    price = latest["price"]
    rsi = latest["rsi"]
    sma_20 = latest["sma_20"]
    sma_50 = latest["sma_50"]

    score = 0
    reasons = []

    if rsi is not None:
        if rsi < 30:
            score += 3
            reasons.append(f"RSI sobrevendido ({rsi})")
        elif rsi < 40:
            score += 2
            reasons.append(f"RSI baixo ({rsi})")
        elif rsi > 70:
            score -= 3
            reasons.append(f"RSI sobrecomprado ({rsi})")
        elif rsi > 60:
            score -= 1
            reasons.append(f"RSI elevado ({rsi})")

    if sma_20 and sma_50:
        if price > sma_20 > sma_50:
            score += 2
            reasons.append("Tendência de alta (preço > SMA20 > SMA50)")
        elif price < sma_20 < sma_50:
            score -= 2
            reasons.append("Tendência de baixa (preço < SMA20 < SMA50)")
        if sma_20 > sma_50 and price > sma_20:
            score += 1
            reasons.append("Golden cross ativo")
        elif sma_20 < sma_50:
            score -= 1
            reasons.append("Death cross ativo")

    if sma_20 and price:
        distance = ((price - sma_20) / sma_20) * 100
        if distance < -5:
            score += 2
            reasons.append(f"Preço {abs(distance):.1f}% abaixo da SMA20")
        elif distance > 10:
            score -= 1
            reasons.append(f"Preço {distance:.1f}% acima da SMA20")

    if len(rows) >= 5:
        prices = [r["price"] for r in rows[:5]]
        if all(prices[i] >= prices[i + 1] for i in range(len(prices) - 1)):
            score += 1
            reasons.append("Sequência de alta nos últimos registros")
        elif all(prices[i] <= prices[i + 1] for i in range(len(prices) - 1)):
            score -= 1
            reasons.append("Sequência de queda nos últimos registros")

    if score >= 3:
        signal = "COMPRA FORTE"
    elif score >= 1:
        signal = "COMPRA"
    elif score <= -3:
        signal = "VENDA FORTE"
    elif score <= -1:
        signal = "VENDA"
    else:
        signal = "NEUTRO"

    return {
        "symbol": symbol,
        "price": price,
        "rsi": rsi,
        "sma_20": sma_20,
        "sma_50": sma_50,
        "signal": signal,
        "score": score,
        "reasons": reasons,
    }


def suggest_sell_targets(price: float, rsi: float | None, sma_20: float | None) -> dict:
    if rsi and rsi > 60:
        take_profit_pct = 0.05
        stop_loss_pct = 0.03
    elif rsi and rsi < 40:
        take_profit_pct = 0.15
        stop_loss_pct = 0.05
    else:
        take_profit_pct = 0.10
        stop_loss_pct = 0.04

    return {
        "take_profit": round(price * (1 + take_profit_pct), 2),
        "take_profit_pct": round(take_profit_pct * 100, 1),
        "stop_loss": round(price * (1 - stop_loss_pct), 2),
        "stop_loss_pct": round(stop_loss_pct * 100, 1),
    }


async def check_sell_targets(on_sell_proposal=None):
    db = await get_db()
    try:
        cursor = await db.execute("SELECT * FROM sell_targets WHERE status = 'active'")
        targets = await cursor.fetchall()
    finally:
        await db.close()

    for target in targets:
        symbol = target["symbol"]
        db2 = await get_db()
        try:
            cursor = await db2.execute(
                "SELECT price FROM price_history WHERE symbol = ? ORDER BY id DESC LIMIT 1",
                (symbol,),
            )
            row = await cursor.fetchone()
        finally:
            await db2.close()

        if not row:
            continue

        current_price = row["price"]
        if current_price >= target["target_price"]:
            if on_sell_proposal:
                await on_sell_proposal({
                    "id": target["id"],
                    "symbol": symbol,
                    "type": "take_profit",
                    "target_price": target["target_price"],
                    "current_price": current_price,
                    "quantity": target["quantity"],
                    "reason": target["reason"] or "Meta de lucro atingida",
                })
        elif target["stop_loss"] and current_price <= target["stop_loss"]:
            if on_sell_proposal:
                await on_sell_proposal({
                    "id": target["id"],
                    "symbol": symbol,
                    "type": "stop_loss",
                    "target_price": target["stop_loss"],
                    "current_price": current_price,
                    "quantity": target["quantity"],
                    "reason": "Stop loss atingido",
                })
