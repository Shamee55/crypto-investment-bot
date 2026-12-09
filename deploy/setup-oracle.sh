#!/bin/bash
# Setup script for Oracle Cloud Free Tier VM (Ubuntu)
# Run as root or with sudo

set -e

echo "=== Atualizando sistema ==="
apt-get update && apt-get upgrade -y

echo "=== Instalando dependências ==="
apt-get install -y python3 python3-pip python3-venv git

echo "=== Clonando repositório ==="
cd /opt
git clone https://github.com/Shamee55/crypto-investment-bot.git
cd crypto-investment-bot

echo "=== Criando ambiente virtual ==="
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

echo "=== Criando arquivo .env ==="
cat > .env << 'ENVEOF'
BINANCE_API_KEY=SUA_CHAVE_AQUI
BINANCE_API_SECRET=SEU_SECRET_AQUI
BINANCE_TESTNET=true
TELEGRAM_BOT_TOKEN=SEU_TOKEN_AQUI
TELEGRAM_CHAT_ID=SEU_CHAT_ID_AQUI
DASHBOARD_HOST=0.0.0.0
DASHBOARD_PORT=8080
CHECK_INTERVAL_SECONDS=300
BASE_CURRENCY=USDT
ENVEOF

echo "=== Configurando serviço systemd ==="
cat > /etc/systemd/system/crypto-bot.service << 'SVCEOF'
[Unit]
Description=Crypto Investment Bot
After=network.target

[Service]
Type=simple
User=root
WorkingDirectory=/opt/crypto-investment-bot
Environment=PATH=/opt/crypto-investment-bot/venv/bin:/usr/bin
ExecStart=/opt/crypto-investment-bot/venv/bin/python -u main.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
SVCEOF

systemctl daemon-reload
systemctl enable crypto-bot

echo ""
echo "=== Setup concluído! ==="
echo "1. Edite /opt/crypto-investment-bot/.env com suas credenciais"
echo "2. Inicie o bot: sudo systemctl start crypto-bot"
echo "3. Veja os logs: sudo journalctl -u crypto-bot -f"
echo "4. Dashboard: http://SEU_IP:8080"
