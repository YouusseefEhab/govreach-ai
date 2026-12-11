FROM scratch AS security-packages

# Debian trixie-security Packages indexes verified with the Debian archive keyring.
ADD --checksum=sha256:e9bb3497fa0def62266ef6300d07ce830ef52d52922352723417d3719ef87f0e https://deb.debian.org/debian-security/pool/updates/main/g/glibc/libc6_2.41-12%2bdeb13u6_amd64.deb /patches/libc6.deb
ADD --checksum=sha256:dd40c7d860e114b554160c0c2834b91dd2d8f01d0ed20c7c429621aee15dd3b0 https://deb.debian.org/debian-security/pool/updates/main/g/glibc/libc-bin_2.41-12%2bdeb13u6_amd64.deb /patches/libc-bin.deb
ADD --checksum=sha256:0637cf06d62cb22ef7b285b2e9b43a2ad6c27efcd6cc477e4b17115ded573031 https://deb.debian.org/debian-security/pool/updates/main/o/openssl/libssl3t64_3.5.10-1%7edeb13u1_amd64.deb /patches/libssl3t64.deb
ADD --checksum=sha256:e525d011b6f9911b831260b9204e421c0fc1c3bf007b0070d4928ee7f7f4b890 https://deb.debian.org/debian-security/pool/updates/main/o/openssl/openssl_3.5.10-1%7edeb13u1_amd64.deb /patches/openssl.deb
ADD --checksum=sha256:15c713d20c7a6793d71cd1fc701410d4dd263ca4dd993361387dce1d48bb0bda https://deb.debian.org/debian-security/pool/updates/main/o/openssl/openssl-provider-legacy_3.5.10-1%7edeb13u1_amd64.deb /patches/openssl-provider-legacy.deb

FROM docker.io/library/python@sha256:4a68d3169325c47e1bafbb86425220f03fbdff6f079a419e8d39407183288217 AS hardened-base

RUN --network=none --mount=from=security-packages,source=/patches,target=/patches,ro \
    DEBIAN_FRONTEND=noninteractive dpkg -i /patches/libc6.deb /patches/libc-bin.deb /patches/libssl3t64.deb \
        /patches/openssl-provider-legacy.deb /patches/openssl.deb && \
    test -z "$(dpkg --audit)" && \
    test "$(dpkg-query -W -f='${Version}' libc6)" = '2.41-12+deb13u6' && \
    test "$(dpkg-query -W -f='${Version}' libssl3t64)" = '3.5.10-1~deb13u1'

FROM hardened-base AS fake

ENV HOME=/scratch TMPDIR=/scratch XDG_CACHE_HOME=/scratch \
    HF_HOME=/scratch/hf HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 \
    TOKENIZERS_PARALLELISM=false OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
WORKDIR /opt/marketpilot
COPY protocol.py boundary.py bundle.py runtime.py model_manifest.json ./
RUN --network=none mkdir /scratch /model && printf 'synthetic read canary\n' >/opt/stage3c-canary
USER 65532:65532
LABEL org.marketpilot.stage3b.profile=fake org.marketpilot.stage3b.boundary=stage3c-landlock
ENTRYPOINT ["/usr/local/bin/python", "-IB", "/opt/marketpilot/runtime.py"]

FROM hardened-base AS gpu-dependencies

ARG APPROVED_LOCK_SHA256
WORKDIR /opt/marketpilot
COPY bundle.py linux-amd64-cu126.lock.json ./
RUN --network=none --mount=type=bind,from=wheelhouse,target=/offline,ro \
    /usr/local/bin/python -IB /opt/marketpilot/bundle.py /offline "$APPROVED_LOCK_SHA256" && \
    /usr/local/bin/python -m pip --isolated --disable-pip-version-check install \
        --no-cache-dir --no-compile --no-index --only-binary=:all: --no-deps --require-hashes \
        --find-links=/offline --target=/opt/dependencies -r /tmp/locked-wheels.txt && \
    PYTHONPATH=/opt/dependencies /usr/local/bin/python -m pip --isolated --disable-pip-version-check check && \
    rm /tmp/locked-wheels.txt

FROM fake AS gpu

ARG APPROVED_LOCK_SHA256
COPY --link --from=gpu-dependencies /opt/dependencies /opt/dependencies
COPY linux-amd64-cu126.lock.json ./
ENV NVIDIA_DRIVER_CAPABILITIES=compute,utility
LABEL org.marketpilot.stage3b.profile=gpu org.marketpilot.stage3b.lock=$APPROVED_LOCK_SHA256
USER 65532:65532

FROM gpu AS gpu-proof
COPY hardware_proofs.py ./
LABEL org.marketpilot.stage3b.profile=gpu-proof

FROM fake AS default
