"""Visible source HTML text, with paragraph and line breaks preserved."""
from html.parser import HTMLParser


class BodyText(HTMLParser):
    """Render the visible text while preserving paragraph and line breaks."""

    def __init__(self):
        super().__init__()
        self.parts = []
        self.separator = ""
        self.hidden = 0

    def handle_data(self, data):
        if self.hidden:
            return
        if self.separator and data.isspace():
            return
        if self.parts and self.separator:
            self.parts.append(self.separator)
        self.separator = ""
        self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden += 1
        if tag == "br" and not self.hidden:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.hidden = max(0, self.hidden - 1)
        if tag in ("p", "div", "blockquote", "pre", "li") and not self.hidden:
            self.separator = "\n\n"
