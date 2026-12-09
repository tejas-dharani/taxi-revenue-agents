#!/usr/bin/env bash
# Downloads the files used for the sample runs into ./data (public TLC CloudFront, no login).
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p data
BASE="https://d37ci6vzurychx.cloudfront.net/trip-data"
for f in yellow_tripdata_2024-01 yellow_tripdata_2025-01 green_tripdata_2024-01 green_tripdata_2025-01 fhv_tripdata_2024-01; do
  [ -f "data/$f.parquet" ] || curl -fL --progress-bar -o "data/$f.parquet" "$BASE/$f.parquet"
done
ls -lh data
