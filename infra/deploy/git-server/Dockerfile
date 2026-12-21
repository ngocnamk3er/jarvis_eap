FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/* \
 && git config --system safe.directory '*'
COPY server.py /server.py
USER 1000:1000
EXPOSE 8080
CMD ["python", "/server.py"]
