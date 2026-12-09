import json
from datetime import datetime

from starlette.applications import Starlette
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route

from src.db.database import get_db
from src.config import settings


async def api_portfolio(request):
    from src.dca.engine import get_binance_client
    client = get_binance_client()
    try:
        account = client.get_account()
        balances = []
        for b in account["balances"]:
            free = float(b["free"])
            locked = float(b["locked"])
            if free > 0 or locked > 0:
                balances.append({"asset": b["asset"], "free": free, "locked": locked, "total": free + locked})
        return JSONResponse(balances)
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)


async def api_transactions(request):
    db = await get_db()
    try:
        cursor = await db.execute(
            "SELECT symbol, side, quantity, price, total, source, created_at FROM transactions ORDER BY id DESC LIMIT 50"
        )
        rows = await cursor.fetchall()
        return JSONResponse([dict(r) for r in rows])
    finally:
        await db.close()


async def api_prices(request):
    db = await get_db()
    try:
        cursor = await db.execute(
            "SELECT symbol, price, rsi, sma_20, sma_50, recorded_at FROM price_history "
            "WHERE id IN (SELECT MAX(id) FROM price_history GROUP BY symbol) ORDER BY symbol"
        )
        rows = await cursor.fetchall()
        return JSONResponse([dict(r) for r in rows])
    finally:
        await db.close()


async def api_price_history(request):
    symbol = request.path_params["symbol"].upper()
    db = await get_db()
    try:
        cursor = await db.execute(
            "SELECT price, rsi, sma_20, sma_50, recorded_at FROM price_history WHERE symbol = ? ORDER BY id DESC LIMIT 200",
            (symbol,),
        )
        rows = await cursor.fetchall()
        return JSONResponse([dict(r) for r in rows])
    finally:
        await db.close()


async def api_pnl(request):
    db = await get_db()
    try:
        cursor = await db.execute(
            "SELECT symbol, side, quantity, price, total FROM transactions ORDER BY id"
        )
        rows = await cursor.fetchall()

        holdings: dict[str, dict] = {}
        for r in rows:
            sym = r["symbol"]
            if sym not in holdings:
                holdings[sym] = {"total_invested": 0, "total_sold": 0, "quantity": 0, "avg_price": 0}

            h = holdings[sym]
            if r["side"] == "BUY":
                h["total_invested"] += r["total"]
                h["quantity"] += r["quantity"]
                h["avg_price"] = h["total_invested"] / h["quantity"] if h["quantity"] > 0 else 0
            else:
                h["total_sold"] += r["total"]
                h["quantity"] -= r["quantity"]

        price_cursor = await db.execute(
            "SELECT symbol, price FROM price_history "
            "WHERE id IN (SELECT MAX(id) FROM price_history GROUP BY symbol)"
        )
        prices = {r["symbol"]: r["price"] for r in await price_cursor.fetchall()}

        pnl_data = []
        for sym, h in holdings.items():
            current_price = prices.get(sym, 0)
            current_value = h["quantity"] * current_price
            realized = h["total_sold"]
            unrealized = current_value - (h["total_invested"] - h["total_sold"])
            pnl_data.append({
                "symbol": sym,
                "quantity": round(h["quantity"], 6),
                "avg_price": round(h["avg_price"], 2),
                "current_price": round(current_price, 2),
                "invested": round(h["total_invested"], 2),
                "current_value": round(current_value, 2),
                "pnl_unrealized": round(unrealized, 2),
                "pnl_pct": round((unrealized / h["total_invested"]) * 100, 2) if h["total_invested"] > 0 else 0,
            })

        return JSONResponse(pnl_data)
    finally:
        await db.close()


async def dashboard_page(request):
    html = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Crypto Investment Bot - Dashboard</title>
<style>
*{margin:0;padding:0;box-sizing:border-box}
body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;background:#0d1117;color:#c9d1d9}
.container{max-width:1200px;margin:0 auto;padding:20px}
h1{color:#58a6ff;margin-bottom:20px;font-size:24px}
h2{color:#8b949e;font-size:16px;margin-bottom:12px;text-transform:uppercase;letter-spacing:1px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(350px,1fr));gap:20px;margin-bottom:30px}
.card{background:#161b22;border:1px solid #30363d;border-radius:8px;padding:20px}
table{width:100%;border-collapse:collapse;font-size:14px}
th{text-align:left;padding:8px 12px;border-bottom:1px solid #30363d;color:#8b949e;font-weight:500}
td{padding:8px 12px;border-bottom:1px solid #21262d}
.positive{color:#3fb950} .negative{color:#f85149}
.badge{padding:2px 8px;border-radius:4px;font-size:12px;font-weight:500}
.buy{background:#0d4429;color:#3fb950} .sell{background:#490c11;color:#f85149}
.refresh-btn{background:#21262d;color:#c9d1d9;border:1px solid #30363d;padding:8px 16px;border-radius:6px;cursor:pointer;font-size:14px}
.refresh-btn:hover{background:#30363d}
.header{display:flex;justify-content:space-between;align-items:center;margin-bottom:24px}
.stat{text-align:center;padding:16px}
.stat-value{font-size:28px;font-weight:700;color:#58a6ff}
.stat-label{font-size:12px;color:#8b949e;margin-top:4px}
.stats-row{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:16px;margin-bottom:24px}
</style>
</head>
<body>
<div class="container">
<div class="header">
<h1>Crypto Investment Bot</h1>
<button class="refresh-btn" onclick="loadAll()">Atualizar</button>
</div>

<div class="stats-row" id="stats"></div>

<div class="grid">
<div class="card">
<h2>Portfolio P&L</h2>
<table><thead><tr><th>Ativo</th><th>Qtd</th><th>Preco Medio</th><th>Atual</th><th>P&L</th></tr></thead>
<tbody id="pnl-body"></tbody></table>
</div>
<div class="card">
<h2>Precos Atuais</h2>
<table><thead><tr><th>Ativo</th><th>Preco</th><th>RSI</th><th>SMA20</th></tr></thead>
<tbody id="prices-body"></tbody></table>
</div>
</div>

<div class="card" style="margin-bottom:20px">
<h2>Ultimas Transacoes</h2>
<table><thead><tr><th>Data</th><th>Ativo</th><th>Lado</th><th>Qtd</th><th>Preco</th><th>Total</th><th>Fonte</th></tr></thead>
<tbody id="tx-body"></tbody></table>
</div>
</div>

<script>
async function loadAll(){
  await Promise.all([loadPnL(),loadPrices(),loadTransactions()]);
}
async function loadPnL(){
  try{
    const r=await fetch('/api/pnl');const data=await r.json();
    let totalInvested=0,totalValue=0;
    let html='';
    data.forEach(d=>{
      totalInvested+=d.invested;totalValue+=d.current_value;
      const cls=d.pnl_unrealized>=0?'positive':'negative';
      html+=`<tr><td><b>${d.symbol}</b></td><td>${d.quantity}</td><td>$${d.avg_price.toLocaleString()}</td><td>$${d.current_price.toLocaleString()}</td><td class="${cls}">${d.pnl_unrealized>=0?'+':''}$${d.pnl_unrealized.toLocaleString()} (${d.pnl_pct}%)</td></tr>`;
    });
    document.getElementById('pnl-body').innerHTML=html||'<tr><td colspan="5">Sem dados</td></tr>';
    const totalPnL=totalValue-totalInvested;
    const pnlPct=totalInvested>0?((totalPnL/totalInvested)*100).toFixed(2):0;
    document.getElementById('stats').innerHTML=`
      <div class="card stat"><div class="stat-value">$${totalInvested.toLocaleString()}</div><div class="stat-label">Total Investido</div></div>
      <div class="card stat"><div class="stat-value">$${totalValue.toLocaleString()}</div><div class="stat-label">Valor Atual</div></div>
      <div class="card stat"><div class="stat-value ${totalPnL>=0?'positive':'negative'}">${totalPnL>=0?'+':''}$${totalPnL.toLocaleString()} (${pnlPct}%)</div><div class="stat-label">P&L Total</div></div>
    `;
  }catch(e){console.error(e)}
}
async function loadPrices(){
  try{
    const r=await fetch('/api/prices');const data=await r.json();
    let html='';
    data.forEach(d=>{
      html+=`<tr><td><b>${d.symbol}</b></td><td>$${d.price?.toLocaleString()||'-'}</td><td>${d.rsi||'-'}</td><td>${d.sma_20?'$'+d.sma_20.toLocaleString():'-'}</td></tr>`;
    });
    document.getElementById('prices-body').innerHTML=html||'<tr><td colspan="4">Sem dados</td></tr>';
  }catch(e){console.error(e)}
}
async function loadTransactions(){
  try{
    const r=await fetch('/api/transactions');const data=await r.json();
    let html='';
    data.forEach(d=>{
      html+=`<tr><td>${d.created_at||''}</td><td><b>${d.symbol}</b></td><td><span class="badge ${d.side.toLowerCase()}">${d.side}</span></td><td>${d.quantity?.toFixed(6)}</td><td>$${d.price?.toLocaleString()}</td><td>$${d.total?.toLocaleString()}</td><td>${d.source}</td></tr>`;
    });
    document.getElementById('tx-body').innerHTML=html||'<tr><td colspan="7">Sem transacoes</td></tr>';
  }catch(e){console.error(e)}
}
loadAll();setInterval(loadAll,30000);
</script>
</body>
</html>"""
    return HTMLResponse(html)


app = Starlette(
    routes=[
        Route("/", dashboard_page),
        Route("/api/portfolio", api_portfolio),
        Route("/api/transactions", api_transactions),
        Route("/api/prices", api_prices),
        Route("/api/prices/{symbol}", api_price_history),
        Route("/api/pnl", api_pnl),
    ],
)
