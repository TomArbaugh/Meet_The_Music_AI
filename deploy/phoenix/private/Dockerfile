# Private Phoenix copies (keeper.py). The same Phoenix as the demo's: change the digest in both.
FROM arizephoenix/phoenix@sha256:f6dd7d4583448f26dd253f7a8612b1fe463149998940895620c91ed4b218d9a5
COPY add_button.py private/use.html /tmp/
RUN ["/usr/bin/python3.13", "/tmp/add_button.py", "/tmp/use.html"]
COPY private/keeper.py /keeper/keeper.py
CMD ["-m", "uvicorn", "--app-dir", "/keeper", "keeper:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--no-server-header"]
