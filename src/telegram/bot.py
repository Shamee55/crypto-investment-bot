import asyncio
import logging
from datetime import datetime

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, ContextTypes

from src.config import settings
from src.db.database import get_db, init_db
from src.market.monitor import SYMBOL_TO_COINGECKO

logger = logging.getLogger(__name__)

pending_rebalances: dict[str, list[dict]] = {}


async def send_message(app: Application, text: str, reply_markup=None):
    await app.bot.send_message(chat_id=settings.telegram_chat_id, text=text, parse_mode="HTML", reply_markup=reply_markup)


async def send_alert(app: Application, alert: dict):
    text = (
        f"🚨 <b>ALERTA: {alert['symbol']}</b>\n"
        f"Condição: {alert['condition']} = {alert['value']}\n"
        f"Preço atual: ${alert['current_price']:,.2f}\n"
    )
    indicators = alert.get("indicators", {})
    if indicators.get("rsi"):
        text += f"RSI: {indicators['rsi']}\n"
    if indicators.get("sma_20"):
        text += f"SMA20: ${indicators['sma_20']:,.2f}\n"
    await send_message(app, text)


async def send_dca_notification(app: Application, result: dict):
    text = (
        f"✅ <b>DCA Executado: {result['symbol']}</b>\n"
        f"Quantidade: {result['quantity']:.6f}\n"
        f"Preço: ${result['price']:,.2f}\n"
        f"Total: ${result['total']:,.2f}\n"
    )
    await send_message(app, text)


async def send_rebalance_proposal(app: Application, trades: list[dict]):
    proposal_id = datetime.utcnow().strftime("%Y%m%d%H%M%S")
    pending_rebalances[proposal_id] = trades

    text = "⚖️ <b>Proposta de Rebalanceamento</b>\n\n"
    for t in trades:
        emoji = "🟢" if t["side"] == "BUY" else "🔴"
        text += (
            f"{emoji} {t['side']} {t['symbol']}: "
            f"${t['value_usdt']:,.2f} ({t['current_pct']}% → {t['target_pct']}%)\n"
        )

    keyboard = [
        [
            InlineKeyboardButton("✅ Aprovar", callback_data=f"rebal_approve_{proposal_id}"),
            InlineKeyboardButton("❌ Rejeitar", callback_data=f"rebal_reject_{proposal_id}"),
        ]
    ]
    await send_message(app, text, reply_markup=InlineKeyboardMarkup(keyboard))


async def handle_rebalance_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    data = query.data
    if data.startswith("rebal_approve_"):
        proposal_id = data.replace("rebal_approve_", "")
        trades = pending_rebalances.pop(proposal_id, None)
        if trades:
            from src.rebalance.engine import execute_rebalance_trade
            await query.edit_message_text("⏳ Executando rebalanceamento...")
            results = []
            for trade in trades:
                result = await execute_rebalance_trade(trade)
                if result:
                    results.append(result)
            text = "✅ <b>Rebalanceamento executado!</b>\n\n"
            for r in results:
                text += f"{'🟢' if r['side'] == 'BUY' else '🔴'} {r['side']} {r['symbol']}: {r['quantity']:.6f} @ ${r['price']:,.2f}\n"
            await context.bot.send_message(chat_id=settings.telegram_chat_id, text=text, parse_mode="HTML")
        else:
            await query.edit_message_text("⚠️ Proposta expirada.")

    elif data.startswith("rebal_reject_"):
        proposal_id = data.replace("rebal_reject_", "")
        pending_rebalances.pop(proposal_id, None)
        await query.edit_message_text("❌ Rebalanceamento rejeitado.")


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🤖 <b>Bot de Investimentos</b>\n\n"
        "Comandos:\n"
        "/status - Ver portfólio\n"
        "/prices - Preços atuais\n"
        "/adddca <SYMBOL> <USDT> <FREQ> - Adicionar DCA\n"
        "/listdca - Listar planos DCA\n"
        "/stopdca <ID> - Parar plano DCA\n"
        "/setalert <SYMBOL> <COND> <VALUE> - Criar alerta\n"
        "/listalerts - Listar alertas\n"
        "/settarget <SYMBOL> <PCT> - Definir alocação alvo\n"
        "/targets - Ver alocações alvo\n"
        "/history - Últimas transações\n",
        parse_mode="HTML",
    )


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    from src.dca.engine import get_binance_client
    client = get_binance_client()
    try:
        account = client.get_account()
        balances = [b for b in account["balances"] if float(b["free"]) > 0 or float(b["locked"]) > 0]
        if not balances:
            await update.message.reply_text("Carteira vazia.")
            return
        text = "💰 <b>Portfólio</b>\n\n"
        for b in balances:
            free = float(b["free"])
            locked = float(b["locked"])
            total = free + locked
            text += f"<b>{b['asset']}</b>: {total:.6f}"
            if locked > 0:
                text += f" (locked: {locked:.6f})"
            text += "\n"
        await update.message.reply_text(text, parse_mode="HTML")
    except Exception as e:
        await update.message.reply_text(f"Erro: {e}")


async def cmd_prices(update: Update, context: ContextTypes.DEFAULT_TYPE):
    db = await get_db()
    try:
        cursor = await db.execute(
            "SELECT symbol, price, rsi, recorded_at FROM price_history "
            "WHERE id IN (SELECT MAX(id) FROM price_history GROUP BY symbol) ORDER BY symbol"
        )
        rows = await cursor.fetchall()
        if not rows:
            await update.message.reply_text("Sem dados de preço ainda. Aguarde o próximo ciclo de monitoramento.")
            return
        text = "📊 <b>Preços Atuais</b>\n\n"
        for r in rows:
            text += f"<b>{r['symbol']}</b>: ${r['price']:,.2f}"
            if r["rsi"]:
                text += f" | RSI: {r['rsi']}"
            text += "\n"
        await update.message.reply_text(text, parse_mode="HTML")
    finally:
        await db.close()


async def cmd_add_dca(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = context.args
    if len(args) < 2:
        await update.message.reply_text("Uso: /adddca SYMBOL AMOUNT_USDT [daily|weekly|biweekly|monthly]")
        return
    symbol = args[0].upper()
    try:
        amount = float(args[1])
    except ValueError:
        await update.message.reply_text("Valor inválido.")
        return
    freq = args[2].lower() if len(args) > 2 else "weekly"
    if freq not in ("daily", "weekly", "biweekly", "monthly"):
        await update.message.reply_text("Frequência: daily, weekly, biweekly, monthly")
        return

    db = await get_db()
    try:
        await db.execute(
            "INSERT INTO dca_plans (symbol, amount_usdt, frequency, next_run) VALUES (?, ?, ?, ?)",
            (symbol, amount, freq, datetime.utcnow().isoformat()),
        )
        await db.commit()
    finally:
        await db.close()
    await update.message.reply_text(f"✅ DCA configurado: {symbol} ${amount} {freq}")


async def cmd_list_dca(update: Update, context: ContextTypes.DEFAULT_TYPE):
    db = await get_db()
    try:
        cursor = await db.execute("SELECT id, symbol, amount_usdt, frequency, active, next_run FROM dca_plans")
        rows = await cursor.fetchall()
        if not rows:
            await update.message.reply_text("Nenhum plano DCA configurado.")
            return
        text = "📋 <b>Planos DCA</b>\n\n"
        for r in rows:
            status = "🟢" if r["active"] else "🔴"
            text += f"{status} #{r['id']} {r['symbol']}: ${r['amount_usdt']} {r['frequency']}\n"
        await update.message.reply_text(text, parse_mode="HTML")
    finally:
        await db.close()


async def cmd_stop_dca(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Uso: /stopdca ID")
        return
    plan_id = context.args[0]
    db = await get_db()
    try:
        await db.execute("UPDATE dca_plans SET active = 0 WHERE id = ?", (plan_id,))
        await db.commit()
    finally:
        await db.close()
    await update.message.reply_text(f"✅ Plano DCA #{plan_id} desativado.")


async def cmd_set_alert(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = context.args
    if len(args) < 3:
        await update.message.reply_text(
            "Uso: /setalert SYMBOL CONDITION VALUE\n"
            "Condições: price_above, price_below, rsi_above, rsi_below"
        )
        return
    symbol = args[0].upper()
    condition = args[1].lower()
    if condition not in ("price_above", "price_below", "rsi_above", "rsi_below"):
        await update.message.reply_text("Condição inválida.")
        return
    try:
        value = float(args[2])
    except ValueError:
        await update.message.reply_text("Valor inválido.")
        return

    db = await get_db()
    try:
        await db.execute("INSERT INTO alerts (symbol, condition, value) VALUES (?, ?, ?)", (symbol, condition, value))
        await db.commit()
    finally:
        await db.close()
    await update.message.reply_text(f"✅ Alerta criado: {symbol} {condition} {value}")


async def cmd_list_alerts(update: Update, context: ContextTypes.DEFAULT_TYPE):
    db = await get_db()
    try:
        cursor = await db.execute("SELECT id, symbol, condition, value, triggered FROM alerts ORDER BY id")
        rows = await cursor.fetchall()
        if not rows:
            await update.message.reply_text("Nenhum alerta configurado.")
            return
        text = "🔔 <b>Alertas</b>\n\n"
        for r in rows:
            status = "✅" if r["triggered"] else "⏳"
            text += f"{status} #{r['id']} {r['symbol']} {r['condition']} {r['value']}\n"
        await update.message.reply_text(text, parse_mode="HTML")
    finally:
        await db.close()


async def cmd_set_target(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = context.args
    if len(args) < 2:
        await update.message.reply_text("Uso: /settarget SYMBOL PERCENTUAL")
        return
    symbol = args[0].upper()
    try:
        pct = float(args[1])
    except ValueError:
        await update.message.reply_text("Percentual inválido.")
        return

    db = await get_db()
    try:
        await db.execute(
            "INSERT INTO portfolio (symbol, target_pct) VALUES (?, ?) ON CONFLICT(symbol) DO UPDATE SET target_pct = ?",
            (symbol, pct, pct),
        )
        await db.commit()
    finally:
        await db.close()
    await update.message.reply_text(f"✅ Alocação alvo: {symbol} = {pct}%")


async def cmd_targets(update: Update, context: ContextTypes.DEFAULT_TYPE):
    db = await get_db()
    try:
        cursor = await db.execute("SELECT symbol, target_pct FROM portfolio WHERE target_pct > 0 ORDER BY target_pct DESC")
        rows = await cursor.fetchall()
        if not rows:
            await update.message.reply_text("Nenhuma alocação alvo definida. Use /settarget SYMBOL PCT")
            return
        text = "🎯 <b>Alocações Alvo</b>\n\n"
        total = sum(r["target_pct"] for r in rows)
        for r in rows:
            text += f"<b>{r['symbol']}</b>: {r['target_pct']}%\n"
        text += f"\nTotal: {total}%"
        if abs(total - 100) > 0.1:
            text += " ⚠️ (deveria somar 100%)"
        await update.message.reply_text(text, parse_mode="HTML")
    finally:
        await db.close()


async def cmd_history(update: Update, context: ContextTypes.DEFAULT_TYPE):
    db = await get_db()
    try:
        cursor = await db.execute(
            "SELECT symbol, side, quantity, price, total, source, created_at FROM transactions ORDER BY id DESC LIMIT 10"
        )
        rows = await cursor.fetchall()
        if not rows:
            await update.message.reply_text("Nenhuma transação registrada.")
            return
        text = "📜 <b>Últimas Transações</b>\n\n"
        for r in rows:
            emoji = "🟢" if r["side"] == "BUY" else "🔴"
            text += f"{emoji} {r['side']} {r['symbol']}: {r['quantity']:.6f} @ ${r['price']:,.2f} (${r['total']:,.2f}) [{r['source']}]\n"
        await update.message.reply_text(text, parse_mode="HTML")
    finally:
        await db.close()


def create_bot_app() -> Application:
    app = Application.builder().token(settings.telegram_bot_token).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CommandHandler("prices", cmd_prices))
    app.add_handler(CommandHandler("adddca", cmd_add_dca))
    app.add_handler(CommandHandler("listdca", cmd_list_dca))
    app.add_handler(CommandHandler("stopdca", cmd_stop_dca))
    app.add_handler(CommandHandler("setalert", cmd_set_alert))
    app.add_handler(CommandHandler("listalerts", cmd_list_alerts))
    app.add_handler(CommandHandler("settarget", cmd_set_target))
    app.add_handler(CommandHandler("targets", cmd_targets))
    app.add_handler(CommandHandler("history", cmd_history))
    app.add_handler(CallbackQueryHandler(handle_rebalance_callback, pattern=r"^rebal_"))

    return app
