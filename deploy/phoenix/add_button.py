"""Puts button.html (or the file it is given) into Phoenix's page while its image is built (Dockerfile). Fails the build if the page isn't as expected."""
import sys
from pathlib import Path

import phoenix

page = Path(phoenix.__file__).parent / "server" / "templates" / "index.html"
html = page.read_text()
assert html.count("</body>") == 1, "Phoenix's page has changed: check where the button should go"
page.write_text(html.replace("</body>", Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/button.html").read_text() + "</body>"))
