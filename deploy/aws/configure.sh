#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/../.."
umask 077
if [[ -e .env ]]; then
    echo "An .env file already exists. Edit it directly to change settings."
    exit 1
fi
read -rp "Public hostname (for example food.example.com): " domain
[[ "$domain" =~ ^[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$ ]] || { echo "Enter a hostname without https:// or a path."; exit 1; }
read -rsp "Gemini API key: " key
echo
[[ "$key" =~ ^[a-zA-Z0-9_-]+$ ]] || { echo "Check the key format."; exit 1; }
{
    printf 'TWIGGY_DOMAIN=%s\n' "$domain"
    printf 'POSTGRES_PASSWORD=%s\n' "$(openssl rand -hex 32)"
    printf 'TWIGGY_GEMINI_API_KEY=%s\n' "$key"
    printf 'TWIGGY_LLM_MODEL=gemini-3.1-flash-lite\n'
    printf 'TWIGGY_EVAL_ENABLED=false\n'
} > .env
