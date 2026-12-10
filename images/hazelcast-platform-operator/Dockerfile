# syntax=docker/dockerfile:1
ARG VERSION=5.20.0
ARG SOURCE_IMAGE=docker.io/hazelcast/hazelcast-platform-operator:${VERSION}
ARG BASE_IMAGE=registry.access.redhat.com/ubi9/ubi-micro@sha256:9a20f9b755ac6d976f5259bc482b244d61afc340fd3b435f4465d5b4c7ba6d50
FROM ${SOURCE_IMAGE} AS upstream

FROM --platform=$BUILDPLATFORM docker.io/library/alpine:3.24.4 AS verify
RUN apk add --no-cache binutils
COPY --from=upstream /manager /payload
RUN readelf -h /payload >/dev/null \
    && readelf -l /payload >/headers \
    && readelf -d /payload >/dynamic \
    && if grep -q INTERP /headers || grep -q '(NEEDED)' /dynamic; then \
         echo 'Binary requires a dynamic runtime; review dependencies before changing the base.' >&2; \
         exit 1; \
       fi

RUN mkdir -p /runtime/tmp && chmod 1777 /runtime/tmp

FROM ${BASE_IMAGE}
ARG VERSION
ARG PARDOT_ID=docker
LABEL org.opencontainers.image.title="Hazelcast Platform Operator (UBI Micro prototype)"
ENV container=oci OPERATOR_VERSION=${VERSION} PARDOT_ID=${PARDOT_ID}
WORKDIR /
COPY --from=verify /runtime/ /
COPY --from=upstream /etc/passwd /etc/passwd
COPY --from=upstream /etc/group /etc/group
COPY --from=upstream /etc/nsswitch.conf /etc/nsswitch.conf
COPY --from=verify --chmod=0555 /payload /manager
COPY --from=upstream /licenses /licenses
# Preserve the original HTTPS trust store; UBI Micro omits ca-certificates.
COPY --from=upstream /etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem /etc/pki/tls/certs/ca-bundle.crt
USER 65532:65532
ENTRYPOINT ["/manager"]
CMD []
