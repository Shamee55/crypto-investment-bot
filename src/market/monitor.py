import asyncio
import logging
from datetime import datetime

import aiohttp
import ta.momentum
import ta.trend
import pandas as pd

from src.db.database import get_db

logger = logging.getLogger(__name__)

COINGECKO_BASE = "https://api.coingecko.com/api/v3"

SYMBOL_TO_COINGECKO = {
    "BTC": "bitcoin",
    "ETH": "ethereum",
    "LINK": "chainlink",
    "SOL": "solana",
    "BNB": "binancecoin",
    "ADA": "cardano",
    "DOT": "polkadot",
    "AVAX": "avalanche-2",
    "MATIC": "matic-network",
    "XRP": "ripple",
}


async def fetch_price(session: aiohttp.ClientSession, coin_id: str) -> dict | None:
    url = f"{COINGECKO_BASE}/simple/price"
    params = {"ids": coin_id, "vs_currencies": "usd", "include_24hr_change": "true", "include_24hr_vol": "true"}
    try:
        async with session.get(url, params=params) as resp:
            if resp.status == 200:
                data = await resp.json()
                return data.get(coin_id)
    except Exception as e:
        logger.error("Error fetching price for %s: %s", coin_id, e)
    return None


async def fetch_ohlc(session: aiohttp.ClientSession, coin_id: str, days: int = 30) -> list | None:
    url = f"{COINGECKO_BASE}/coins/{coin_id}/ohlc"
    params = {"vs_currency": "usd", "days": str(days)}
    try:
        async with session.get(url, params=params) as resp:
            if resp.status == 200:
                return await resp.json()
    except Exception as e:
        logger.error("Error fetching OHLC for %s: %s", coin_id, e)
    return None


def calculate_indicators(ohlc_data: list) -> dict:
    if not ohlc_data or len(ohlc_data) < 20:
        return {}

    df = pd.DataFrame(ohlc_data, columns=["timestamp", "open", "high", "low", "close"])
    close = df["close"]

    rsi = ta.momentum.RSIIndicator(close, window=14)
    sma_20 = ta.trend.SMAIndicator(close, window=20)
    sma_50 = ta.trend.SMAIndicator(close, window=min(50, len(close)))

    return {
        "rsi": round(rsi.rsi().iloc[-1], 2) if len(close) >= 14 else None,
        "sma_20": round(sma_20.sma_indicator().iloc[-1], 2) if len(close) >= 20 else None,
        "sma_50": round(sma_50.sma_indicator().iloc[-1], 2) if len(close) >= 50 else None,
        "price": close.iloc[-1],
        "change_pct": round(((close.iloc[-1] - close.iloc[-2]) / close.iloc[-2]) * 100, 2) if len(close) >= 2 else 0,
    }


async def check_alerts(symbol: str, price: float, indicators: dict) -> list[dict]:
    triggered = []
    db = await get_db()
    try:
        cursor = await db.execute(
            "SELECT id, condition, value FROM alerts WHERE symbol = ? AND triggered = 0", (symbol,)
        )
        rows = await cursor.fetchall()
        for row in rows:
            alert_id, condition, value = row["id"], row["condition"], row["value"]
            fire = False
            if condition == "price_above" and price >= value:
                fire = True
            elif condition == "price_below" and price <= value:
                fire = True
            elif condition == "rsi_above" and indicators.get("rsi") and indicators["rsi"] >= value:
                fire = True
            elif condition == "rsi_below" and indicators.get("rsi") and indicators["rsi"] <= value:
                fire = True

            if fire:
                await db.execute("UPDATE alerts SET triggered = 1 WHERE id = ?", (alert_id,))
                triggered.append({"symbol": symbol, "condition": condition, "value": value, "current_price": price, "indicators": indicators})

        await db.commit()
    finally:
        await db.close()
    return triggered


async def record_price(symbol: str, price: float, indicators: dict):
    db = await get_db()
    try:
        await db.execute(
            "INSERT INTO price_history (symbol, price, rsi, sma_20, sma_50) VALUES (?, ?, ?, ?, ?)",
            (symbol, price, indicators.get("rsi"), indicators.get("sma_20"), indicators.get("sma_50")),
        )
        await db.commit()
    finally:
        await db.close()


async def run_monitor(symbols: list[str], on_alert=None):
    async with aiohttp.ClientSession() as session:
        for symbol in symbols:
            coin_id = SYMBOL_TO_COINGECKO.get(symbol.upper())
            if not coin_id:
                logger.warning("Unknown symbol: %s", symbol)
                continue

            price_data = await fetch_price(session, coin_id)
            if not price_data:
                continue

            price = price_data.get("usd", 0)
            ohlc = await fetch_ohlc(session, coin_id)
            indicators = calculate_indicators(ohlc) if ohlc else {}

            await record_price(symbol.upper(), price, indicators)

            triggered = await check_alerts(symbol.upper(), price, indicators)
            if triggered and on_alert:
                for alert in triggered:
                    await on_alert(alert)

            await asyncio.sleep(1.5)
