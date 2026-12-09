# Crypto Investment Bot

Bot de investimentos semi-autônomo para Binance com alertas via Telegram.

## Funcionalidades

- **Monitoramento de preços** — RSI, médias móveis, alertas configuráveis
- **DCA automático** — compras programadas (diário/semanal/quinzenal/mensal)
- **Rebalanceamento** — propõe trades via Telegram, executa após aprovação
- **Dashboard P&L** — interface web com portfólio, transações e indicadores

## Modo Semi-Autônomo

| Ação | Comportamento |
|------|--------------|
| Compras DCA | Executa sozinho, notifica depois |
| Vendas / Rebalanceamento | Pede confirmação via Telegram |
| Alertas | Apenas notifica |

## Setup

1. Copie `.env.example` para `.env` e preencha suas chaves
2. Instale dependências: `pip install -r requirements.txt`
3. Execute: `python main.py`

## Variáveis de Ambiente

| Variável | Descrição |
|----------|-----------|
| `BINANCE_API_KEY` | Chave da API Binance |
| `BINANCE_API_SECRET` | Secret da API Binance |
| `BINANCE_TESTNET` | `true` para testnet |
| `TELEGRAM_BOT_TOKEN` | Token do bot Telegram (@BotFather) |
| `TELEGRAM_CHAT_ID` | Seu chat ID no Telegram |

## Comandos Telegram

| Comando | Descrição |
|---------|-----------|
| `/start` | Menu de ajuda |
| `/status` | Ver portfólio |
| `/prices` | Preços atuais com indicadores |
| `/adddca SYMBOL USDT FREQ` | Adicionar plano DCA |
| `/listdca` | Listar planos DCA |
| `/stopdca ID` | Desativar plano DCA |
| `/setalert SYMBOL COND VALUE` | Criar alerta |
| `/listalerts` | Listar alertas |
| `/settarget SYMBOL PCT` | Definir alocação alvo |
| `/targets` | Ver alocações alvo |
| `/history` | Últimas transações |
