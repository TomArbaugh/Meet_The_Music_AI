# The public demo: Phoenix with the chats we picked inside the image, plus button.html on every page (Phoenix has no setting for that).
# Pinned by digest, so it can't change under us. To update: pull the new tag, read its digest, replace it here, check that
# read-only still refuses changes (it is a hidden option of Phoenix), and run setup.sh again.
# version 23.5.0
FROM arizephoenix/phoenix@sha256:f6dd7d4583448f26dd253f7a8612b1fe463149998940895620c91ed4b218d9a5
COPY button.html add_button.py /tmp/
RUN ["/usr/bin/python3.13", "/tmp/add_button.py"]
COPY demo.db /data/phoenix.db
ENV PHOENIX_WORKING_DIR=/data
CMD ["-m", "phoenix.server.main", "serve", "--read-only"]
