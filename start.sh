#!/bin/sh
set -euC
umask 077
if [ ! -e .env ]; then
  command -v openssl >/dev/null
  while IFS='=' read -r key _; do
    value=$(openssl rand -hex 32)
    printf '%s=%s\n' "$key" "$value"
  done < .env.example > .env
fi
exec docker compose up --build -d
