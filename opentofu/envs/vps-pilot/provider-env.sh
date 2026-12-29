#!/usr/bin/env bash
# Source from the server workflows to map GitHub secrets to the provider and OpenTofu.
export CNTB_OAUTH2_CLIENT_ID="${API_CLIENT_ID:?Missing API_CLIENT_ID}"
export CNTB_OAUTH2_CLIENT_SECRET="${API_CLIENT_SECRET:?Missing API_CLIENT_SECRET}"
export CNTB_OAUTH2_USER="${API_USERNAME:?Missing API_USERNAME}"
export CNTB_OAUTH2_PASS="${API_PASSWORD:?Missing API_PASSWORD}"
export TF_VAR_ssh_public_key="${SSH_PUBLIC_KEY:?Missing SSH_PUBLIC_KEY}"
unset API_CLIENT_ID API_CLIENT_SECRET API_USERNAME API_PASSWORD SSH_PUBLIC_KEY
