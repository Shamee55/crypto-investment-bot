import asyncio
import logging
import signal

from apscheduler.schedulers.asyncio import AsyncIOScheduler
import uvicorn

from src.config import settings
from src.db.database import init_db
from src.market.monitor import run_monitor, SYMBOL_TO_COINGECKO
from src.dca.engine import run_dca
from src.rebalance.engine import analyze_rebalance
from src.analysis.smart import is_auto_buy_enabled, check_sell_targets
from src.telegram.bot import (
    create_bot_app, send_alert, send_dca_notification,
    send_rebalance_proposal, send_sell_proposal,
)
from src.dashboard.app import app as dashboard_app

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

telegram_app = None


async def on_alert(alert: dict):
    if telegram_app:
        await send_alert(telegram_app, alert)


async def on_dca_buy(result: dict):
    if telegram_app:
        await send_dca_notification(telegram_app, result)


async def on_rebalance_proposal(trades: list[dict]):
    if telegram_app:
        await send_rebalance_proposal(telegram_app, trades)


async def on_sell_proposal(proposal: dict):
    if telegram_app:
        await send_sell_proposal(telegram_app, proposal)


async def monitor_job():
    symbols = list(SYMBOL_TO_COINGECKO.keys())
    await run_monitor(symbols, on_alert=on_alert)
    await check_sell_targets(on_sell_proposal=on_sell_proposal)


async def dca_job():
    if not await is_auto_buy_enabled():
        logger.info("Auto-buy disabled, skipping DCA")
        return
    await run_dca(on_buy=on_dca_buy)


async def rebalance_job():
    await analyze_rebalance(on_proposal=on_rebalance_proposal)


async def main():
    global telegram_app

    logger.info("Initializing database...")
    await init_db()

    logger.info("Starting Telegram bot...")
    telegram_app = create_bot_app()
    await telegram_app.initialize()
    await telegram_app.start()
    await telegram_app.updater.start_polling()

    scheduler = AsyncIOScheduler()
    scheduler.add_job(monitor_job, "interval", seconds=settings.check_interval_seconds, id="monitor")
    scheduler.add_job(dca_job, "interval", minutes=60, id="dca")
    scheduler.add_job(rebalance_job, "interval", hours=6, id="rebalance")
    scheduler.start()

    logger.info("Running initial monitor check...")
    asyncio.create_task(monitor_job())

    logger.info("Starting dashboard on %s:%d", settings.dashboard_host, settings.dashboard_port)
    config = uvicorn.Config(dashboard_app, host=settings.dashboard_host, port=settings.dashboard_port, log_level="info")
    server = uvicorn.Server(config)

    try:
        await server.serve()
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        logger.info("Shutting down...")
        scheduler.shutdown()
        await telegram_app.updater.stop()
        await telegram_app.stop()
        await telegram_app.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
