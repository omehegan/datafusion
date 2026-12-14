#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: See the NOTICE file distributed with this work for additional information regarding copyright ownership
# SPDX-FileContributor: Licensed to the Apache Software Foundation (ASF) under one or more contributor license agreements

set -euo pipefail
cd "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

output=target/buildkite-demo/image
mkdir -p "$output"
rm -f "$output"/{manifest.json,inspect.stderr,build.json,image.txt,pipeline.json,pipeline.json.tmp}
: "${BUILDKITE_HOSTED_REGISTRY_URL:?Run this step on a Buildkite Linux hosted agent}"
checksum=$(sha256sum .buildkite/Dockerfile | cut -d ' ' -f 1)
repository="$BUILDKITE_HOSTED_REGISTRY_URL/datafusion-demo"
image="$repository:dockerfile-$checksum"

# Reuse the published image so repeated measurements use the same environment.
# A rebuild could resolve different Debian packages even with a pinned base.
if docker buildx imagetools inspect "$image" --format '{{json .Manifest}}' \
    > "$output/manifest.json" 2> "$output/inspect.stderr"; then
  metadata="$output/manifest.json"
  digest_key=digest
else
  # Buildx reports a missing manifest as either an explicit registry error or
  # an exact image-reference "not found" error. Other failures must not rebuild.
  if ! grep -Fxq -e "ERROR: $image: not found" -e "$image: not found" \
      -e "ERROR: $image: manifest unknown" -e "$image: manifest unknown" \
      -e "ERROR: no such manifest: $image" -e "no such manifest: $image" "$output/inspect.stderr" &&
      ! grep -Eq '^(ERROR: )?(manifest unknown|MANIFEST_UNKNOWN)(: .*)?$' "$output/inspect.stderr"; then
    printf 'Cannot inspect %s; refusing to rebuild after a registry error:\n' "$image" >&2
    cat "$output/inspect.stderr" >&2
    exit 1
  fi
  docker buildx build --platform linux/amd64 \
    --file .buildkite/Dockerfile --tag "$image" \
    --metadata-file "$output/build.json" --progress plain --push .buildkite
  metadata="$output/build.json"
  digest_key=containerimage.digest
fi

digest=$(python3 - "$metadata" "$digest_key" <<'PY'
import json
import re
import sys

try:
    with open(sys.argv[1]) as source:
        metadata = json.load(source)
    digest = metadata.get(sys.argv[2]) if isinstance(metadata, dict) else None
    if not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise ValueError("expected a sha256 digest with 64 lowercase hex digits")
except (OSError, ValueError) as error:
    sys.exit(f"Invalid image metadata in {sys.argv[1]}: {error}")
print(digest)
PY
)
python3 .buildkite/pipeline.py --image "$repository@$digest" > "$output/pipeline.json.tmp"
mv "$output/pipeline.json.tmp" "$output/pipeline.json"
printf '%s@%s\n' "$repository" "$digest" > "$output/image.txt"
buildkite-agent pipeline upload --no-interpolation "$output/pipeline.json"
