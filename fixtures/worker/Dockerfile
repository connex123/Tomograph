# Build from an isolated context containing only the locked static binary.
FROM scratch
COPY --chmod=0555 tomo-worker /tomo-worker
ENTRYPOINT ["/tomo-worker", "serve"]
