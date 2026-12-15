#!/bin/zsh
# Saves your Anthropic API key to .env (git-ignored, readable only by you). The key is never shown.
cd "/Users/williamcraig/Desktop/Claude Papers Defect Tool" || exit 1
read -s "k?Paste your Anthropic API key, then press Enter: "
echo
if [ -z "$k" ]; then
  echo "Nothing was pasted, so .env was not written."
  exit 1
fi
umask 077
tmp="$(mktemp .env.XXXXXX)" || exit 1
chmod 600 "$tmp"
if [ -f .env ]; then
  grep -v '^ANTHROPIC_API_KEY=' .env > "$tmp" || true
fi
printf 'ANTHROPIC_API_KEY=%s\n' "$k" >> "$tmp"
mv "$tmp" .env
chmod 600 .env
unset k
echo ".env written. You can close this tab."
