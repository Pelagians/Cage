# Offline, RUN-free Wine 11.0 Mono overlay. Context is produced by provision.py.
# Supply the exact Wine Stable 11.0 carrier image as a digest reference.
ARG CAGE_WINE_BASE_IMAGE
FROM ${CAGE_WINE_BASE_IMAGE}
COPY --chown=0:0 rootfs/ /
LABEL io.cage.wine-mono.version="10.4.1" \
      io.cage.wine-mono.shared="true" \
      io.cage.wine-mono.archive-sha256="a16606ef0724202e6a6848ece6e0cbba64d11e2f11aefe744af1d93c6d9f99bb"
