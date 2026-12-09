#!/usr/bin/env bash
# health_post.sh TOKEN_FILE JSON: post one Health Metrics payload to the persona instance, as Health Auto Export does.
# The token is the throwaway instance's (Settings → Apple Health → Create token), kept in a file outside the repo.
curl -s -w " %{http_code}\n" -X POST http://127.0.0.1:8471/api/health \
  -H "Authorization: Bearer $(cat "$1")" -H "Content-Type: application/json" --data-binary "$2"
