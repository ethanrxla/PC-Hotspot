#!/usr/bin/env bash
cd "$(dirname "$0")"

# Load credentials
if [ -f .env ]; then
    set -a
    . ./.env
    set +a
fi

# Install redsocks config and restart so changes take effect
if [ -f redsocks.conf ]; then
    sudo cp redsocks.conf /etc/redsocks.conf
    sudo systemctl restart redsocks 2>/dev/null || sudo systemctl enable --now redsocks 2>/dev/null || true
fi

echo "[+] Starting dashboard (sudo) on http://0.0.0.0:9090"
sudo DISCORD_WEBHOOK="${DISCORD_WEBHOOK}" \
     ANTHROPIC_API_KEY="${ANTHROPIC_API_KEY}" \
     python3 app.py &
DASH_PID=$!

echo "[+] Starting Discord bot..."
sudo DISCORD_BOT_TOKEN="${DISCORD_BOT_TOKEN}" \
     DISCORD_WEBHOOK="${DISCORD_WEBHOOK}" \
     DISCORD_CHANNEL_ID="${DISCORD_CHANNEL_ID}" \
     DISCORD_CHANNEL_NAME="${DISCORD_CHANNEL_NAME}" \
     DISCORD_GUILD_ID="${DISCORD_GUILD_ID}" \
     DISCORD_GUILD_NAME="${DISCORD_GUILD_NAME}" \
     ANTHROPIC_API_KEY="${ANTHROPIC_API_KEY}" \
     python3 bot.py &
BOT_PID=$!

echo "[+] Dashboard PID: $DASH_PID  Bot PID: $BOT_PID"
echo "[+] Dashboard → http://localhost:9090"
echo "[+] Press Ctrl+C to stop both."

trap "echo '[+] Shutting down...'; kill $DASH_PID $BOT_PID 2>/dev/null; exit" INT TERM
wait
