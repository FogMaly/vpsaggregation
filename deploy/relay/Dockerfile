ARG GO_BUILD_IMAGE=golang:1.26.5-alpine
ARG RUNTIME_IMAGE=alpine:3.22
FROM ${GO_BUILD_IMAGE} AS build

ARG TAILSCALE_VERSION
RUN test -n "${TAILSCALE_VERSION}" \
    && test "${TAILSCALE_VERSION}" != "latest" \
    && CGO_ENABLED=0 GOBIN=/out go install "tailscale.com/cmd/derper@${TAILSCALE_VERSION}" \
    && CGO_ENABLED=0 GOBIN=/out go install "tailscale.com/cmd/derpprobe@${TAILSCALE_VERSION}"

FROM ${RUNTIME_IMAGE}

RUN apk add --no-cache ca-certificates curl \
    && addgroup -g 65532 derper \
    && adduser -D -H -u 65532 -G derper derper \
    && install -d -o derper -g derper -m 0700 /var/lib/derper

COPY --from=build --chown=65532:65532 /out/derper /usr/local/bin/derper
COPY --from=build --chown=65532:65532 /out/derpprobe /usr/local/bin/derpprobe

USER 65532:65532
ENTRYPOINT ["/usr/local/bin/derper"]
