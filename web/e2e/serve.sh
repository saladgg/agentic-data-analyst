#!/bin/sh
# The standalone server, laid out as in the image (Dockerfile).
set -eu
rm -rf .next/standalone/.next/static
cp -r .next/static .next/standalone/.next/static
PORT="$1" HOSTNAME=127.0.0.1 exec node .next/standalone/server.js
