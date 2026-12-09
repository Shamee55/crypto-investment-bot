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
pending_sells: dict[str, dict] = {}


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


async def send_sell_proposal(app: Application, proposal: dict):
    sell_id = str(proposal["id"])
    pending_sells[sell_id] = proposal

    emoji = "🎯" if proposal["type"] == "take_profit" else "🛑"
    text = (
        f"{emoji} <b>Proposta de Venda: {proposal['symbol']}</b>\n\n"
        f"Motivo: {proposal['reason']}\n"
        f"Preço alvo: ${proposal['target_price']:,.2f}\n"
        f"Preço atual: ${proposal['current_price']:,.2f}\n"
        f"Quantidade: {proposal['quantity']:.6f}\n"
    )

    keyboard = [
        [
            InlineKeyboardButton("✅ Vender", callback_data=f"sell_approve_{sell_id}"),
            InlineKeyboardButton("❌ Cancelar", callback_data=f"sell_reject_{sell_id}"),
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


async def handle_sell_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    data = query.data
    if data.startswith("sell_approve_"):
        sell_id = data.replace("sell_approve_", "")
        proposal = pending_sells.pop(sell_id, None)
        if proposal:
            from src.dca.engine import get_binance_client
            await query.edit_message_text("⏳ Executando venda...")
            try:
                client = get_binance_client()
                pair = f"{proposal['symbol']}{settings.base_currency}"
                order = client.create_order(
                    symbol=pair,
                    side="SELL",
                    type="MARKET",
                    quantity=proposal["quantity"],
                )
                filled_qty = float(order.get("executedQty", proposal["quantity"]))
                filled_price = float(order.get("cummulativeQuoteQty", 0)) / filled_qty if filled_qty > 0 else proposal["current_price"]
                total = filled_qty * filled_price

                db = await get_db()
                try:
                    await db.execute(
                        "INSERT INTO transactions (symbol, side, quantity, price, total, source) VALUES (?, ?, ?, ?, ?, ?)",
                        (proposal["symbol"], "SELL", filled_qty, filled_price, total, "smart_sell"),
                    )
                    await db.execute("UPDATE sell_targets SET status = 'executed' WHERE id = ?", (proposal["id"],))
                    await db.commit()
                finally:
                    await db.close()

                text = (
                    f"✅ <b>Venda executada: {proposal['symbol']}</b>\n"
                    f"Quantidade: {filled_qty:.6f}\n"
                    f"Preço: ${filled_price:,.2f}\n"
                    f"Total: ${total:,.2f}\n"
                )
                await context.bot.send_message(chat_id=settings.telegram_chat_id, text=text, parse_mode="HTML")
            except Exception as e:
                await context.bot.send_message(chat_id=settings.telegram_chat_id, text=f"❌ Erro na venda: {e}")
        else:
            await query.edit_message_text("⚠️ Proposta expirada.")

    elif data.startswith("sell_reject_"):
        sell_id = data.replace("sell_reject_", "")
        proposal = pending_sells.pop(sell_id, None)
        if proposal:
            db = await get_db()
            try:
                await db.execute("UPDATE sell_targets SET status = 'rejected' WHERE id = ?", (proposal["id"],))
                await db.commit()
            finally:
                await db.close()
        await query.edit_message_text("❌ Venda cancelada.")


async def handle_menu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data

    if data == "menu_status":
        await _show_status(query, context)
    elif data == "menu_prices":
        await _show_prices(query, context)
    elif data == "menu_dca":
        await _show_dca_menu(query, context)
    elif data == "menu_alerts":
        await _show_alerts_menu(query, context)
    elif data == "menu_analysis":
        await _show_analysis_menu(query, context)
    elif data == "menu_settings":
        await _show_settings(query, context)
    elif data == "menu_history":
        await _show_history(query, context)
    elif data == "menu_back":
        await _show_main_menu(query, context, edit=True)
    elif data == "toggle_autobuy":
        await _toggle_autobuy(query, context)
    elif data.startswith("analyze_"):
        symbol = data.replace("analyze_", "")
        await _show_symbol_analysis(query, context, symbol)
    elif data.startswith("setsell_"):
        symbol = data.replace("setsell_", "")
        await _set_smart_sell_target(query, context, symbol)


def _main_menu_keyboard():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("💰 Portfólio", callback_data="menu_status"),
            InlineKeyboardButton("📊 Preços", callback_data="menu_prices"),
        ],
        [
            InlineKeyboardButton("🔄 DCA", callback_data="menu_dca"),
            InlineKeyboardButton("🔔 Alertas", callback_data="menu_alerts"),
        ],
        [
            InlineKeyboardButton("🧠 Análise", callback_data="menu_analysis"),
            InlineKeyboardButton("⚙️ Config", callback_data="menu_settings"),
        ],
        [InlineKeyboardButton("📜 Histórico", callback_data="menu_history")],
    ])


async def _show_main_menu(target, context, edit=False):
    text = "🤖 <b>Bot de Investimentos</b>\n\nEscolha uma opção:"
    keyboard = _main_menu_keyboard()
    if edit and hasattr(target, "edit_message_text"):
        await target.edit_message_text(text, parse_mode="HTML", reply_markup=keyboard)
    elif hasattr(target, "message"):
        await target.message.reply_text(text, parse_mode="HTML", reply_markup=keyboard)
    else:
        await context.bot.send_message(chat_id=settings.telegram_chat_id, text=text, parse_mode="HTML", reply_markup=keyboard)


async def _show_status(query, context):
    from src.dca.engine import get_binance_client
    client = get_binance_client()
    try:
        account = client.get_account()
        balances = [b for b in account["balances"] if float(b["free"]) > 0 or float(b["locked"]) > 0]
        if not balances:
            text = "💰 Carteira vazia."
        else:
            text = "💰 <b>Portfólio</b>\n\n"
            for b in balances:
                free = float(b["free"])
                locked = float(b["locked"])
                total = free + locked
                text += f"<b>{b['asset']}</b>: {total:.6f}"
                if locked > 0:
                    text += f" (locked: {locked:.6f})"
                text += "\n"
    except Exception as e:
        text = f"Erro: {e}"

    back = InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Voltar", callback_data="menu_back")]])
    await query.edit_message_text(text, parse_mode="HTML", reply_markup=back)


async def _show_prices(query, context):
    db = await get_db()
    try:
        cursor = await db.execute(
            "SELECT symbol, price, rsi, recorded_at FROM price_history "
            "WHERE id IN (SELECT MAX(id) FROM price_history GROUP BY symbol) ORDER BY symbol"
        )
        rows = await cursor.fetchall()
    finally:
        await db.close()

    if not rows:
        text = "📊 Sem dados de preço ainda. Aguarde o próximo ciclo."
    else:
        text = "📊 <b>Preços Atuais</b>\n\n"
        for r in rows:
            text += f"<b>{r['symbol']}</b>: ${r['price']:,.2f}"
            if r["rsi"]:
                text += f" | RSI: {r['rsi']}"
            text += "\n"

    back = InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Voltar", callback_data="menu_back")]])
    await query.edit_message_text(text, parse_mode="HTML", reply_markup=back)


async def _show_dca_menu(query, context):
    db = await get_db()
    try:
        cursor = await db.execute("SELECT id, symbol, amount_usdt, frequency, active FROM dca_plans")
        rows = await cursor.fetchall()
    finally:
        await db.close()

    text = "🔄 <b>Planos DCA</b>\n\n"
    if not rows:
        text += "Nenhum plano configurado.\n"
    else:
        for r in rows:
            status = "🟢" if r["active"] else "🔴"
            text += f"{status} #{r['id']} {r['symbol']}: ${r['amount_usdt']} {r['frequency']}\n"

    text += "\nPara adicionar: /adddca SYMBOL VALOR FREQ\nPara parar: /stopdca ID"

    back = InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Voltar", callback_data="menu_back")]])
    await query.edit_message_text(text, parse_mode="HTML", reply_markup=back)


async def _show_alerts_menu(query, context):
    db = await get_db()
    try:
        cursor = await db.execute("SELECT id, symbol, condition, value, triggered FROM alerts ORDER BY id")
        rows = await cursor.fetchall()
    finally:
        await db.close()

    text = "🔔 <b>Alertas</b>\n\n"
    if not rows:
        text += "Nenhum alerta configurado.\n"
    else:
        for r in rows:
            status = "✅" if r["triggered"] else "⏳"
            text += f"{status} #{r['id']} {r['symbol']} {r['condition']} {r['value']}\n"

    text += "\nPara criar: /setalert SYMBOL COND VALUE"

    back = InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Voltar", callback_data="menu_back")]])
    await query.edit_message_text(text, parse_mode="HTML", reply_markup=back)


async def _show_analysis_menu(query, context):
    text = "🧠 <b>Análise Inteligente</b>\n\nEscolha uma moeda para analisar:"

    buttons = []
    row = []
    for symbol in SYMBOL_TO_COINGECKO:
        row.append(InlineKeyboardButton(symbol, callback_data=f"analyze_{symbol}"))
        if len(row) == 3:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    buttons.append([InlineKeyboardButton("◀️ Voltar", callback_data="menu_back")])

    await query.edit_message_text(text, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(buttons))


async def _show_symbol_analysis(query, context, symbol: str):
    from src.analysis.smart import analyze_market, suggest_sell_targets

    analysis = await analyze_market(symbol)
    signal = analysis["signal"]
    score = analysis["score"]

    signal_emoji = {"COMPRA FORTE": "🟢🟢", "COMPRA": "🟢", "NEUTRO": "⚪", "VENDA": "🔴", "VENDA FORTE": "🔴🔴"}
    emoji = signal_emoji.get(signal, "⚪")

    text = f"🧠 <b>Análise: {symbol}</b>\n\n"
    text += f"Sinal: {emoji} <b>{signal}</b> (score: {score})\n\n"

    if analysis.get("price"):
        text += f"Preço: ${analysis['price']:,.2f}\n"
    if analysis.get("rsi"):
        text += f"RSI: {analysis['rsi']}\n"
    if analysis.get("sma_20"):
        text += f"SMA20: ${analysis['sma_20']:,.2f}\n"
    if analysis.get("sma_50"):
        text += f"SMA50: ${analysis['sma_50']:,.2f}\n"

    text += "\n<b>Razões:</b>\n"
    for reason in analysis.get("reasons", []):
        text += f"  • {reason}\n"

    if analysis.get("price"):
        targets = suggest_sell_targets(analysis["price"], analysis.get("rsi"), analysis.get("sma_20"))
        text += (
            f"\n<b>Metas sugeridas:</b>\n"
            f"🎯 Take Profit: ${targets['take_profit']:,.2f} (+{targets['take_profit_pct']}%)\n"
            f"🛑 Stop Loss: ${targets['stop_loss']:,.2f} (-{targets['stop_loss_pct']}%)\n"
        )

    buttons = [
        [InlineKeyboardButton("📌 Definir meta de venda", callback_data=f"setsell_{symbol}")],
        [InlineKeyboardButton("◀️ Voltar", callback_data="menu_analysis")],
    ]
    await query.edit_message_text(text, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(buttons))


async def _set_smart_sell_target(query, context, symbol: str):
    from src.analysis.smart import analyze_market, suggest_sell_targets

    analysis = await analyze_market(symbol)
    if not analysis.get("price"):
        back = InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Voltar", callback_data="menu_analysis")]])
        await query.edit_message_text(f"Sem dados de preço para {symbol}.", reply_markup=back)
        return

    targets = suggest_sell_targets(analysis["price"], analysis.get("rsi"), analysis.get("sma_20"))

    db = await get_db()
    try:
        await db.execute(
            "INSERT INTO sell_targets (symbol, target_price, stop_loss, quantity, reason) VALUES (?, ?, ?, ?, ?)",
            (symbol, targets["take_profit"], targets["stop_loss"], 0.001, f"Auto: TP +{targets['take_profit_pct']}%, SL -{targets['stop_loss_pct']}%"),
        )
        await db.commit()
    finally:
        await db.close()

    text = (
        f"✅ <b>Meta de venda definida: {symbol}</b>\n\n"
        f"🎯 Take Profit: ${targets['take_profit']:,.2f} (+{targets['take_profit_pct']}%)\n"
        f"🛑 Stop Loss: ${targets['stop_loss']:,.2f} (-{targets['stop_loss_pct']}%)\n"
        f"Quantidade: 0.001\n\n"
        f"⚠️ Quando atingir a meta, você receberá uma proposta para aprovar a venda."
    )

    buttons = [[InlineKeyboardButton("◀️ Voltar", callback_data="menu_analysis")]]
    await query.edit_message_text(text, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(buttons))


async def _show_settings(query, context):
    from src.analysis.smart import is_auto_buy_enabled
    auto_buy = await is_auto_buy_enabled()
    status = "🟢 Ligado" if auto_buy else "🔴 Desligado"

    text = (
        f"⚙️ <b>Configurações</b>\n\n"
        f"Compras automáticas: {status}\n"
        f"Modo: {'Testnet' if settings.binance_testnet else 'Real'}\n"
        f"Moeda base: {settings.base_currency}\n"
        f"Intervalo de monitoramento: {settings.check_interval_seconds}s\n"
    )

    toggle_text = "🔴 Desligar compras" if auto_buy else "🟢 Ligar compras"
    buttons = [
        [InlineKeyboardButton(toggle_text, callback_data="toggle_autobuy")],
        [InlineKeyboardButton("◀️ Voltar", callback_data="menu_back")],
    ]
    await query.edit_message_text(text, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(buttons))


async def _toggle_autobuy(query, context):
    from src.analysis.smart import is_auto_buy_enabled, set_bot_setting
    current = await is_auto_buy_enabled()
    new_value = "0" if current else "1"
    await set_bot_setting("auto_buy_enabled", new_value)
    status = "🟢 LIGADAS" if not current else "🔴 DESLIGADAS"
    await query.answer(f"Compras automáticas {status}")
    await _show_settings(query, context)


async def _show_history(query, context):
    db = await get_db()
    try:
        cursor = await db.execute(
            "SELECT symbol, side, quantity, price, total, source, created_at FROM transactions ORDER BY id DESC LIMIT 10"
        )
        rows = await cursor.fetchall()
    finally:
        await db.close()

    if not rows:
        text = "📜 Nenhuma transação registrada."
    else:
        text = "📜 <b>Últimas Transações</b>\n\n"
        for r in rows:
            emoji = "🟢" if r["side"] == "BUY" else "🔴"
            text += f"{emoji} {r['side']} {r['symbol']}: {r['quantity']:.6f} @ ${r['price']:,.2f} (${r['total']:,.2f}) [{r['source']}]\n"

    back = InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Voltar", callback_data="menu_back")]])
    await query.edit_message_text(text, parse_mode="HTML", reply_markup=back)


# --- Command handlers (kept for quick access) ---

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _show_main_menu(update, context)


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


def create_bot_app() -> Application:
    app = Application.builder().token(settings.telegram_bot_token).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("adddca", cmd_add_dca))
    app.add_handler(CommandHandler("stopdca", cmd_stop_dca))
    app.add_handler(CommandHandler("setalert", cmd_set_alert))
    app.add_handler(CommandHandler("settarget", cmd_set_target))

    app.add_handler(CallbackQueryHandler(handle_rebalance_callback, pattern=r"^rebal_"))
    app.add_handler(CallbackQueryHandler(handle_sell_callback, pattern=r"^sell_"))
    app.add_handler(CallbackQueryHandler(handle_menu_callback))

    return app
