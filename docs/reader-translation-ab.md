# Reader translation fragment A/B

This procedure measures the time to the first validated translation fragment,
total translation time, provider call count, provider streaming spans, and
synthetic quality checks. It uses a fixed generated article and the staging
translation model selected by the server configuration.

## Safety and setup

- Run only after Wally rebuilds the isolated staging service from `agent/T-611`.
  The current `t473-stage` image does not contain the fragment setting or spans.
- Wally must verify that the staging translation provider ID and model ID match
  the intended production route before running the six samples. Do not call the
  production route.
- Change `RSS_PIPELINE_TRANSLATION_MAX_CHUNK_CHARS` in staging's own deployment
  environment to `2000`, `3000`, or `4000`, then rebuild and recreate staging
  for that value. The application default remains `4000`.
- Keep the staging provider key in the staging container environment. This
  harness reads the configured key from that process environment only to make
  the model request. It never prints or saves the key, source article, or model
  output. It does not open `.env` or `secrets.json`.
- Each configuration runs at most two translations. Three values therefore
  produce six synthetic translation runs. A run is a complete 12,000-character
  article, which may result in multiple provider calls.

## Run one chunk size

Run the command from the `agent/T-611` checkout on the Osaka staging host. Pass
provider and model IDs that Wally has independently verified. The service name
is `rss-pipeline` in the staging Compose file.

```sh
OUT=/home/ubuntu/.agent-todo/scratch/T-611
mkdir -p "$OUT"
PROVIDER_ID='<verified staging provider ID>'
MODEL_ID='<verified staging model ID>'
CHUNK_CHARS=2000

docker compose -f ~/agent/staging/compose.yaml exec -T \
  -e RSS_PIPELINE_STAGE_NAME=staging \
  rss-pipeline python - \
  --confirm-staging \
  --expected-provider-id "$PROVIDER_ID" \
  --expected-model-id "$MODEL_ID" \
  --expected-chunk-chars "$CHUNK_CHARS" \
  --runs 2 \
  < tools/translation_ab_staging.py \
  > "$OUT/translation-ab-$CHUNK_CHARS.jsonl"
```

Repeat after rebuilding staging with `CHUNK_CHARS=3000` and then `4000`. Each
JSON line contains a synthetic body hash, first validated fragment time, total
time, provider call count and per-call first-delta/delta-count/duration spans.
The quality fields report successful structural validation, retention of all
synthetic case markers exactly once, coverage of five expected translation
concepts, no unchanged copy of the first source sentence, and a minimum amount
of translated Chinese text per case. These are bounded synthetic checks rather
than a general translation-quality score. No body or model response is included.

The run fails closed if the staging marker, configured fragment size, expected
provider/model route, or staging environment credentials are unavailable. Do
not change the default from 4,000 until the six staging results have been
reviewed and a fragment size has been selected.
