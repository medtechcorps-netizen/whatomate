# Release-only packaging for the exact source allowlist. Every base and direct
# download is immutable; the workflow separately verifies these values against
# release/exact-sources.json before executing this file.
FROM --platform=linux/amd64 docker.io/library/node:22-alpine@sha256:76789712cd1ae89a1225eac9077010d68987a423588042dac30446f502f1858c AS frontend-builder

WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ .
RUN npm run build

FROM --platform=linux/amd64 docker.io/library/golang:1.26.12-alpine@sha256:e48d0fb2a2d1aa6959b08cc4424ac6ec0f166af3812b6beec13b56dfc401c674 AS builder

ARG TARGETOS=linux
ARG TARGETARCH=amd64
ENV GOPROXY=https://proxy.golang.org
ENV GOSUMDB=sum.golang.org
ENV GOTOOLCHAIN=local
WORKDIR /app
RUN test "${TARGETOS}" = linux && test "${TARGETARCH}" = amd64
COPY go.mod go.sum ./
RUN go mod download
COPY . .
COPY --from=frontend-builder /app/frontend/dist/ ./internal/frontend/dist/
RUN CGO_ENABLED=0 GOOS=linux GOARCH=amd64 \
    go build -a -installsuffix cgo -o rereply ./cmd/whatomate
RUN CGO_ENABLED=0 GOOS=linux GOARCH=amd64 \
    go build -a -installsuffix cgo -o media-reference-inventory ./cmd/media-reference-inventory

FROM --platform=linux/amd64 docker.io/library/node:22-alpine@sha256:76789712cd1ae89a1225eac9077010d68987a423588042dac30446f502f1858c AS piper-download

# Bootstrap fixed APT before snapshot downloads (USN-8996-1 / CVE-2026-109518).
ADD --checksum=sha256:ad2ea7f107f250ba88b0bfdba31812a341e3247589647aa2b03b9dc4e8abf8ed https://security.ubuntu.com/ubuntu/pool/main/a/apt/apt_2.8.4ubuntu0.1_amd64.deb /tmp/apt-security.deb
ADD --checksum=sha256:a50f3e68a793f90b05f44a4b5f2f59f3ec7687e39b5d8bbd1da44c84671fa3d6 https://security.ubuntu.com/ubuntu/pool/main/a/apt/libapt-pkg6.0t64_2.8.4ubuntu0.1_amd64.deb /tmp/libapt-security.deb

# Patch Brotli with checksum-pinned security package bytes; keep the APT snapshot.
ADD --checksum=sha256:70b188a86d81f30d7510aab30e25d638ed5037dded6691af1533952b71ac61de https://archive.ubuntu.com/ubuntu/pool/main/b/brotli/libbrotli1_1.1.0-2ubuntu0.1_amd64.deb /tmp/libbrotli-security.deb

# Ubuntu 24.04 security updates published after the APT snapshot.
# Use the dated archive so the pinned pair survives rotation of the security mirror.
ADD --checksum=sha256:d8a19cfaa7f524f8027ba84763c984c2ca1667cc73f22c8bf9b9f8160e1019b6 https://snapshot.ubuntu.com/ubuntu/20261225T000000Z/pool/main/g/glibc/libc6_2.39-0ubuntu8.14_amd64.deb /tmp/libc6-security.deb
ADD --checksum=sha256:0e0338d2f768c6956f36de80d2687a78f383039aed87858460480026529e712b https://snapshot.ubuntu.com/ubuntu/20261225T000000Z/pool/main/g/glibc/libc-bin_2.39-0ubuntu8.14_amd64.deb /tmp/libc-bin-security.deb
ADD --checksum=sha256:5542bd2ade4f6442c1d35f5d8e24ca15874dc656e7b5c48b181d4c736d32e898 https://security.ubuntu.com/ubuntu/pool/main/d/dbus/libdbus-1-3_1.14.10-4ubuntu4.2_amd64.deb /tmp/libdbus-1-3-security.deb
ADD --checksum=sha256:6b746d6b5a1181d3b966edcaa7c7fa7cdeda5049153ba6f41cfeedae973616b0 https://security.ubuntu.com/ubuntu/pool/main/s/shadow/login_4.13+dfsg1-4ubuntu3.4_amd64.deb /tmp/login-security.deb
ADD --checksum=sha256:58a25490f051a4e0d40407d908d619c60c0dfecf23fa6bc1fb8af3c93227a892 https://security.ubuntu.com/ubuntu/pool/main/s/shadow/passwd_4.13+dfsg1-4ubuntu3.4_amd64.deb /tmp/passwd-security.deb

ADD --checksum=sha256:a50cb45f355b7af1f6d758c1b360717877ba0a398cc8cbe6d2a7a3a26e225992 https://github.com/rhasspy/piper/releases/download/2023.11.14-2/piper_linux_x86_64.tar.gz /tmp/piper.tar.gz
RUN tar xf /tmp/piper.tar.gz -C /tmp && rm /tmp/piper.tar.gz
ADD --checksum=sha256:5efe09e69902187827af646e1a6e9d269dee769f9877d17b16b1b46eeaaf019f https://huggingface.co/rhasspy/piper-voices/resolve/39ab474be869e9181350af6a65e4953eef67aaa0/en/en_US/lessac/medium/en_US-lessac-medium.onnx /tmp/piper-models/en_US-lessac-medium.onnx
ADD --checksum=sha256:efe19c417bed055f2d69908248c6ba650fa135bc868b0e6abb3da181dab690a0 https://huggingface.co/rhasspy/piper-voices/resolve/39ab474be869e9181350af6a65e4953eef67aaa0/en/en_US/lessac/medium/en_US-lessac-medium.onnx.json /tmp/piper-models/en_US-lessac-medium.onnx.json
RUN chmod 0644 \
      /tmp/piper-models/en_US-lessac-medium.onnx \
      /tmp/piper-models/en_US-lessac-medium.onnx.json

# Carry the prefetcher in the pinned recipe and mount it only during installation.
COPY <<'PREFETCH' /tmp/prefetch-snapshot.sh
#!/bin/sh
# Best-effort cache fill. The original signed snapshot remains APT's only source.
set -eu
export LC_ALL=C
export PATH="$PATH:/usr/lib/apt"
test "$UBUNTU_SNAPSHOT" = 20260930T000000Z || exit 0
cache=$(apt-config shell archives Dir::Cache::archives/d | cut -d "'" -f 2)
test -d "$cache/partial" || exit 0
work=$(mktemp -d "$cache/partial/verified-debs.XXXXXXXX")
trap 'rm -f "$work/plan" "$work/package.deb" "$work/package.deb.FAILED"; rmdir "$work"' EXIT
if [ "$(id -u)" = 0 ]; then chown _apt "$work"; fi
apt-get -o Acquire::ForceHash=SHA256 --print-uris --yes --no-install-recommends install "$@" > "$work/plan" || exit 0
until_time=$(( $(date +%s) + 180 ))
hits=0
while read -r uri name size hash rest; do
    case "$uri" in
        "'https://snapshot.ubuntu.com/ubuntu/20260930T000000Z/pool/"*"'"|"'http://snapshot.ubuntu.com/ubuntu/20260930T000000Z/pool/"*"'") ;;
        *) continue ;;
    esac
    path=${uri#*/20260930T000000Z/}
    path=${path%?}
    # APT escapes plus and tilde in the signed package paths. Reject other escapes below.
    case "$path" in
        *%*) path=$(printf '%s\n' "$path" | sed 's/%2b/+/g; s/%7e/~/g') ;;
    esac
    case "$path" in *..*|*//*|*/./*|*[!A-Za-z0-9._+~/-]*) continue ;; esac
    case "$path" in pool/*/*.deb) ;; *) continue ;; esac
    case "$name" in ''|.*|*..*|*[!A-Za-z0-9._+~%:-]*) continue ;; esac
    case "$name" in *_amd64.deb|*_all.deb) ;; *) continue ;; esac
    case "$size" in ''|0*|*[!0-9]*) continue ;; esac
    test -z "$rest" && test "${#size}" -le 9 || continue
    digest=${hash#SHA256:}
    test "$hash" != "$digest" && test "${#digest}" -eq 64 || continue
    case "$digest" in *[!a-f0-9]*) continue ;; esac
    test ! -e "$cache/$name" || continue
    remaining=$((until_time - $(date +%s)))
    test "$remaining" -gt 0 || break
    if [ "$remaining" -gt 15 ]; then remaining=15; fi
    rm -f "$work/package.deb" "$work/package.deb.FAILED"
    if timeout -k 2 "$remaining" apt-helper -o Acquire::Retries=0 -o Acquire::https::AllowRedirect=false \
          -o Acquire::https::Timeout=8 download-file "https://archive.ubuntu.com/ubuntu/$path" "$work/package.deb" "$hash" \
          >/dev/null 2>&1 &&
       test -f "$work/package.deb" && test ! -L "$work/package.deb" &&
       test "$(stat -c %s "$work/package.deb")" = "$size" &&
       printf '%s  %s\n' "$digest" "$work/package.deb" | sha256sum --check --strict --status; then
        chmod 0644 "$work/package.deb"
        mv "$work/package.deb" "$cache/$name"
        hits=$((hits+1))
    fi
done < "$work/plan"
printf 'Verified %d archive files against the signed snapshot. APT will fetch the rest.\n' "$hits"
PREFETCH

FROM --platform=linux/amd64 docker.io/library/ubuntu:24.04@sha256:1e0a86e57d247923571b75e0aaf48a1449cf8c543d51fb3e07a4a7d7bfa79316

COPY --from=builder /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
ARG UBUNTU_SNAPSHOT=20260930T000000Z
WORKDIR /app
# The security packages are mounted; their archives do not enter final layers.
RUN --mount=type=bind,from=piper-download,source=/tmp/prefetch-snapshot.sh,target=/tmp/prefetch-snapshot.sh,ro \
    --mount=type=bind,from=piper-download,source=/tmp/libapt-security.deb,target=/tmp/libapt-security.deb,ro \
    --mount=type=bind,from=piper-download,source=/tmp/apt-security.deb,target=/tmp/apt-security.deb,ro \
    set -eu; \
    dpkg -i /tmp/libapt-security.deb /tmp/apt-security.deb \
    && for package in apt:amd64 libapt-pkg6.0t64:amd64; do \
         test "$(dpkg-query -W -f='${Version}' "$package")" = '2.8.4ubuntu0.1' || exit 1; \
         test "$(dpkg-query -W -f='${Architecture}' "$package")" = 'amd64' || exit 1; \
         test "$(dpkg-query -W -f='${Status}' "$package")" = 'install ok installed' || exit 1; \
       done \
    && printf 'APT::Snapshot "%s";\nAcquire::Retries "10";\n' "$UBUNTU_SNAPSHOT" > /etc/apt/apt.conf.d/50snapshot \
    && apt-get update \
    && set -- \
      ca-certificates=20260601~24.04.1 \
      tzdata=2026c-0ubuntu0.24.04.1 \
      espeak-ng=1.51+dfsg-12build1 \
      opus-tools=0.2-1build3 \
      ffmpeg=7:6.1.1-3ubuntu5 \
      libssl3t64=3.0.13-0ubuntu3.16 \
    && printf '%s\n' '640ce6fa1fc56cd9d8655d41dc4ab92135a23bbf9343e6df9ca34c194c42d710  /tmp/prefetch-snapshot.sh' | sha256sum --check --strict --status \
    && /bin/sh /tmp/prefetch-snapshot.sh "$@" \
    && DEBIAN_FRONTEND=noninteractive TZ=Etc/UTC apt-get install -y --no-install-recommends "$@" \
    && for package in ca-certificates tzdata espeak-ng opus-tools ffmpeg libssl3t64; do \
         apt-cache policy "$package" | grep -F 'snapshot.ubuntu.com' > /dev/null || exit 1; \
       done \
    && for package in apt:amd64 libapt-pkg6.0t64:amd64; do \
         test "$(dpkg-query -W -f='${Version}' "$package")" = '2.8.4ubuntu0.1' || exit 1; \
         test "$(dpkg-query -W -f='${Architecture}' "$package")" = 'amd64' || exit 1; \
         test "$(dpkg-query -W -f='${Status}' "$package")" = 'install ok installed' || exit 1; \
       done \
    && printf 'APT::Snapshot "%s";\n' "$UBUNTU_SNAPSHOT" > /etc/apt/apt.conf.d/50snapshot \
    && rm -rf /var/lib/apt/lists/*
# The mounted package does not remain in the final image filesystem or layers.
RUN --mount=type=bind,from=piper-download,source=/tmp/libbrotli-security.deb,target=/tmp/libbrotli-security.deb,ro \
    dpkg -i /tmp/libbrotli-security.deb \
    && test "$(dpkg-query -W -f='${Version}' libbrotli1:amd64)" = '1.1.0-2ubuntu0.1' \
    && test "$(dpkg-query -W -f='${Architecture}' libbrotli1:amd64)" = 'amd64' \
    && test "$(dpkg-query -W -f='${Status}' libbrotli1:amd64)" = 'install ok installed'
RUN --mount=type=bind,from=piper-download,source=/tmp/libc6-security.deb,target=/tmp/libc6-security.deb,ro \
    --mount=type=bind,from=piper-download,source=/tmp/libc-bin-security.deb,target=/tmp/libc-bin-security.deb,ro \
    --mount=type=bind,from=piper-download,source=/tmp/libdbus-1-3-security.deb,target=/tmp/libdbus-1-3-security.deb,ro \
    DEBIAN_FRONTEND=noninteractive dpkg -i /tmp/libc6-security.deb /tmp/libc-bin-security.deb /tmp/libdbus-1-3-security.deb \
    && test "$(dpkg-query -W -f='${Version} ${Architecture} ${Status}' libc6:amd64)" = '2.39-0ubuntu8.14 amd64 install ok installed' \
    && test "$(dpkg-query -W -f='${Version} ${Architecture} ${Status}' libc-bin:amd64)" = '2.39-0ubuntu8.14 amd64 install ok installed' \
    && test "$(dpkg-query -W -f='${Version} ${Architecture} ${Status}' libdbus-1-3:amd64)" = '1.14.10-4ubuntu4.2 amd64 install ok installed'
RUN --mount=type=bind,from=piper-download,source=/tmp/login-security.deb,target=/tmp/login-security.deb,ro \
    --mount=type=bind,from=piper-download,source=/tmp/passwd-security.deb,target=/tmp/passwd-security.deb,ro \
    DEBIAN_FRONTEND=noninteractive dpkg -i /tmp/login-security.deb /tmp/passwd-security.deb \
    && test "$(dpkg-query -W -f='${Version} ${Architecture} ${Status}' login:amd64)" = '1:4.13+dfsg1-4ubuntu3.4 amd64 install ok installed' \
    && test "$(dpkg-query -W -f='${Version} ${Architecture} ${Status}' passwd:amd64)" = '1:4.13+dfsg1-4ubuntu3.4 amd64 install ok installed'
COPY --from=builder /app/rereply ./rereply
COPY --from=builder /app/media-reference-inventory ./media-reference-inventory
COPY --from=builder /app/config.example.toml ./config.toml
COPY --from=piper-download /tmp/piper/piper /usr/local/bin/piper
COPY --from=piper-download /tmp/piper/lib*.so* /usr/local/lib/
COPY --from=piper-download /tmp/piper/espeak-ng-data /usr/share/espeak-ng-data
RUN ldconfig
COPY --from=piper-download /tmp/piper-models /opt/piper/models
RUN groupadd --system rereply \
    && useradd --system --gid rereply --home /app --shell /usr/sbin/nologin rereply \
    && mkdir -p /app/uploads /app/audio \
    && chown -R rereply:rereply /app/uploads /app/audio

EXPOSE 8080
USER rereply
ENTRYPOINT ["./rereply"]
CMD ["server", "-config", "config.toml"]
