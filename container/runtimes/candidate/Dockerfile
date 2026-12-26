ARG BASE_IMAGE
FROM ${BASE_IMAGE}
ARG CANDIDATE_ID
ARG SOURCE_REVISION
ARG WINE_VERSION
ARG UPSTREAM_TAG
ARG BASE_IMAGE
ARG PRODUCER_FORMAT
ARG INSTALL_PACKAGES
LABEL org.pelagian.cage.session-contract="cage.selkies-wayland/v1" \
    org.pelagian.cage.root-build-operations="v1" \
    io.pelagians.cage.pelagian-shell-image="${BASE_IMAGE}" \
    org.opencontainers.image.revision="${SOURCE_REVISION}" \
    io.cage.runtime.candidate="${CANDIDATE_ID}"
RUN --mount=type=bind,source=inputs,target=/inputs,readonly \
    set -eux; \
    cd /inputs; sha256sum -c SHA256SUMS; \
    dpkg --add-architecture i386; \
    mkdir -p /tmp/cage-apt/lists /tmp/cage-apt/sources; \
    printf 'deb [trusted=yes] file:/inputs/repo ./\n' > /tmp/cage-apt/sources/local.list; \
    export DEBIAN_FRONTEND=noninteractive; \
    apt-get -o Dir::Etc::sourcelist=/dev/null -o Dir::Etc::sourceparts=/tmp/cage-apt/sources \
      -o Dir::State::lists=/tmp/cage-apt/lists update; \
    apt-get -o Dir::Etc::sourcelist=/dev/null -o Dir::Etc::sourceparts=/tmp/cage-apt/sources \
      -o Dir::State::lists=/tmp/cage-apt/lists --no-install-recommends -y install \
      $INSTALL_PACKAGES; \
    rm -rf /tmp/cage-apt /var/cache/apt/archives/*.deb; \
    install -m 0755 /inputs/winetricks /usr/local/bin/winetricks; \
    case "$PRODUCER_FORMAT" in \
      winehq-deb) \
        install -d /opt/wine-devel/share/wine/mono; \
        install -m 0644 /inputs/mono/*.msi /opt/wine-devel/share/wine/mono/; \
        ln -s /opt/wine-devel /opt/cage-wine; \
        test "$(wine --version)" = "wine-${WINE_VERSION}" ;; \
      github-tar-xz) \
        python3 -c 'import tarfile; tarfile.open("/inputs/runner.tar.xz", "r:xz").extractall("/opt", filter="data")'; \
        ln -s "/opt/${UPSTREAM_TAG}-x86_64" /opt/cage-wine; \
        /opt/cage-wine/bin/wine --version | grep -E "^wine-${WINE_VERSION%-*}([[:space:]-]|$)" ;; \
      *) exit 64 ;; \
    esac; \
    dpkg --audit > /tmp/cage-package-audit; test ! -s /tmp/cage-package-audit; \
    rm /tmp/cage-package-audit
ENV PELAGIAN_SHELL_PROFILE=legacy-apps \
    PATH=/opt/cage-wine/bin:${PATH} \
    CAGE_ROOT=/opt/cage \
    WINEPREFIX=/opt/cage/prefix \
    WINEARCH=win64 \
    WINEDEBUG=-all \
    CAGE_WINE_GRAPHICS=xwayland
COPY root/ /
COPY wine-env.sh /opt/cage/common/wine-env.sh
COPY pixelflux.py /usr/local/bin/cage-pixelflux
RUN set -eux; \
    chmod 0755 /usr/local/bin/pelagian-shell-consumer /custom-cont-init.d/10-cage-session \
      /etc/s6-overlay/s6-rc.d/svc-cage-shutdown/run /etc/s6-overlay/s6-rc.d/svc-cage-task/run \
      /usr/local/libexec/cage-select-wine-graphics /usr/local/bin/cage-pixelflux; \
    pelagian-shellctl status >/dev/null; \
    pelagian-layoutd status >/dev/null; \
    for arch in x86_64 i386; do \
      unix="/opt/cage-wine/lib/wine/${arch}-unix"; \
      test -s "$unix/winex11.so"; \
      if [ "$PRODUCER_FORMAT" = github-tar-xz ]; then \
        test -s "/opt/cage-wine/lib/wine/${arch}-windows/winewayland.drv"; \
        deps="$(LC_ALL=C LD_LIBRARY_PATH="$unix" ldd "$unix/winewayland.so")"; \
        case "$deps" in *"not found"*) echo "$deps" >&2; exit 1 ;; esac; \
      fi; \
      test -s "/opt/cage-wine/lib/wine/${arch}-windows/cmd.exe"; \
    done
WORKDIR /opt/cage
