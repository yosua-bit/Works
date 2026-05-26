#!/bin/bash
set -e

superset db upgrade

superset fab create-admin \
  --username "${ADMIN_USERNAME}" \
  --firstname Admin \
  --lastname User \
  --email "${ADMIN_EMAIL}" \
  --password "${ADMIN_PASSWORD}" || true

superset init

exec /usr/bin/run-server.sh
