# Your own pixel-reverse MCP server, on Chainguard's Wolfi base image. Build it from the top folder of the repository:
#   docker build -f hosting/Dockerfile -t pixel-reverse .
#   docker run -p 7860:7860 -e PIXEL_REVERSE_KEY=<your key> pixel-reverse
FROM cgr.dev/chainguard/wolfi-base
RUN apk add --no-cache python-3.12 py3.12-pip ffmpeg libstdc++ libgomp
COPY skills/pixel-reverse/requirements.txt skills/pixel-reverse/requirements-nodeps.txt /tmp/
RUN python3.12 -m pip install --no-cache-dir --break-system-packages -r /tmp/requirements.txt \
 && python3.12 -m pip install --no-cache-dir --break-system-packages --no-deps -r /tmp/requirements-nodeps.txt
COPY --chown=nonroot:nonroot skills/pixel-reverse/scripts /app/scripts
COPY --chown=nonroot:nonroot hosting/app.py /app/app.py
USER nonroot
WORKDIR /app
ENV PIXEL_REVERSE_REVERSE=1 PIXEL_REVERSE_INSIDE=1 PYTHONUTF8=1
EXPOSE 7860
CMD ["python3.12", "app.py"]
