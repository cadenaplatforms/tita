"""Visible source HTML text, with paragraph and line breaks preserved."""
from html.parser import HTMLParser


class BodyText(HTMLParser):
    """Render the visible text while preserving paragraph and line breaks."""

    def __init__(self):
        super().__init__()
        self.parts = []
        self.separator = ""

    def handle_data(self, data):
        if self.separator and data.isspace():
            return
        if self.parts and self.separator:
            self.parts.append(self.separator)
        self.separator = ""
        self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        if tag == "br":
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("p", "div", "blockquote", "pre", "li"):
            self.separator = "\n\n"
