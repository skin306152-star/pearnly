FROM n0computer/iroh-relay@sha256:078355bb51c14833cdf023563767df6e76d72d08f19c47e983c27608b4f229c0 AS relay
FROM python:3.12-slim-bookworm
COPY --from=relay /iroh-relay /iroh-relay
COPY meter.py /meter.py
VOLUME /data
CMD ["python3", "-u", "/meter.py"]
