#!/bin/sh
set -e

mkdir -p runtime/upi_qr \
    runtime/sessions \
    runtime/outlook_state \
    runtime/outlook_pool \
    runtime/cache/stripe_bundles \
    runtime/profiles/template \
    runtime/profiles/camoufox_template

python -m gpt_signup_hybrid migrate

exec "$@"
