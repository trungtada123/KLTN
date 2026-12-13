FROM python:3.12-slim
RUN pip install --no-cache-dir --only-binary=:all: pyarrow==22.0.0
COPY decode.py /decode.py
USER 65534:65534
ENTRYPOINT ["python","-IB","/decode.py"]
