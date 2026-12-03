#!/bin/sh
mkdir -p /app/data
cp /etc/secrets/cookies.txt /app/data/cookies.txt
exec gunicorn -w 1 -b 0.0.0.0:3200 --timeout 120 "src.web.app:app"
