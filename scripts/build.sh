#!/bin/sh
set -eu

cd "$(dirname "$0")/.."
VERSION=${VERSION:-5.20.0}
PLATFORM=${PLATFORM:-linux/arm64}
VARIANTS=${VARIANTS:-ubi-9 scratch}
OUTPUT_PREFIX=${OUTPUT_PREFIX:-custom}
ARTIFACTS_DIR=${ARTIFACTS_DIR:-artifacts}
UBI_BASE_IMAGE=${UBI_BASE_IMAGE:-registry.access.redhat.com/ubi9/ubi-micro@sha256:9a20f9b755ac6d976f5259bc482b244d61afc340fd3b435f4465d5b4c7ba6d50}
mkdir -p "$ARTIFACTS_DIR"

# Validate the entire requested matrix before pulling or building.
for variant in $VARIANTS; do
    case "$variant" in
        ubi-9|scratch|alpine) ;;
        *) echo 'VARIANTS must contain ubi-9, scratch, or alpine' >&2; exit 1 ;;
    esac
done
docker info >/dev/null
for name in platform-operator-agent hazelcast-platform-operator; do
    source="docker.io/hazelcast/$name:$VERSION"
    docker pull --platform "$PLATFORM" "$source"
    docker image inspect "$source" >"$ARTIFACTS_DIR/$name-upstream.json"
    docker history --no-trunc "$source" >"$ARTIFACTS_DIR/$name-history.txt"
    pinned_source=$(docker image inspect --format '{{index .RepoDigests 0}}' "$source")
    for variant in $VARIANTS; do
        case "$variant" in
            ubi-9) dockerfile=Dockerfile; base=$UBI_BASE_IMAGE ;;
            scratch) dockerfile=Dockerfile.scratch; base=scratch ;;
            alpine) dockerfile=Dockerfile.alpine; base=docker.io/library/alpine:3.24.4 ;;
        esac
        output="$OUTPUT_PREFIX/$name:$VERSION-$variant"
        docker build --platform "$PLATFORM" \
            --build-arg "VERSION=$VERSION" \
            --build-arg "SOURCE_IMAGE=$pinned_source" \
            --build-arg "BASE_IMAGE=$base" \
            -f "images/$name/$dockerfile" -t "$output" .
        docker image inspect "$output" >"$ARTIFACTS_DIR/$name-$variant.json"
        docker run --rm --network none "$output" --help \
            >"$ARTIFACTS_DIR/$name-$variant-help.txt" 2>&1
        docker image inspect --format '{{.RepoTags}} {{.Size}} bytes' "$source" "$output"
    done
done

# Host-side verification also works when the target image has no shell.
export VERSION OUTPUT_PREFIX ARTIFACTS_DIR VARIANTS
python3 scripts/verify.py
