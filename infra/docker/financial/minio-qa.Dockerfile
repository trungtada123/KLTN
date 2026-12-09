# QA-only image built from the exact Community source revision.
FROM scratch
LABEL org.opencontainers.image.source="https://github.com/minio/minio" \
      org.opencontainers.image.revision="9e49d5e7a648f00e26f2246f4dc28e6b07f8c84a" \
      org.opencontainers.image.version="RELEASE.2025-10-15T17-29-55Z" \
      org.opencontainers.image.licenses="AGPL-3.0-or-later"
COPY minio /usr/local/bin/minio
COPY LICENSE /usr/share/licenses/minio/LICENSE
EXPOSE 9000
ENV HOME=/tmp SSL_CERT_DIR=/tmp/certs
ENTRYPOINT ["/usr/local/bin/minio"]
