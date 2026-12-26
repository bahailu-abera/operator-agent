#!/bin/sh
set -eu
umask 077
if [ -z "${TOKEN_KEY:-}" ]; then
  if [ ! -s /state/token.key ]; then
    python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())' > /state/token.key
  fi
  export TOKEN_KEY="$(cat /state/token.key)"
fi
alembic upgrade head
exec "$@"
