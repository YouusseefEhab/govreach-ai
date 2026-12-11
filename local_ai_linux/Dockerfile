FROM docker.io/library/python@sha256:4a68d3169325c47e1bafbb86425220f03fbdff6f079a419e8d39407183288217 AS fake

ENV HOME=/scratch TMPDIR=/scratch XDG_CACHE_HOME=/scratch \
    HF_HOME=/scratch/hf HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 \
    TOKENIZERS_PARALLELISM=false OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
WORKDIR /opt/marketpilot
COPY protocol.py boundary.py bundle.py runtime.py model_manifest.json ./
RUN --network=none mkdir /scratch /model
USER 65532:65532
LABEL org.marketpilot.stage3b.profile=fake
ENTRYPOINT ["/usr/local/bin/python", "-IB", "/opt/marketpilot/runtime.py"]

FROM fake AS gpu

ARG APPROVED_LOCK_SHA256
USER root
COPY linux-amd64-cu126.lock.json ./
RUN --network=none --mount=type=bind,from=wheelhouse,target=/offline,ro \
    /usr/local/bin/python -IB /opt/marketpilot/bundle.py /offline "$APPROVED_LOCK_SHA256" && \
    /usr/local/bin/python -m pip --isolated --disable-pip-version-check install \
        --no-cache-dir --no-compile --no-index --only-binary=:all: --no-deps --require-hashes \
        --find-links=/offline --target=/opt/dependencies -r /tmp/locked-wheels.txt && \
    PYTHONPATH=/opt/dependencies /usr/local/bin/python -m pip --isolated --disable-pip-version-check check && \
    rm /tmp/locked-wheels.txt
ENV NVIDIA_DRIVER_CAPABILITIES=compute,utility
LABEL org.marketpilot.stage3b.profile=gpu org.marketpilot.stage3b.lock=$APPROVED_LOCK_SHA256
USER 65532:65532

FROM fake AS default
