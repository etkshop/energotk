from html import escape
from html.parser import HTMLParser


class Formatting(HTMLParser):
    allowed = {
        "b",
        "strong",
        "em",
        "i",
        "u",
        "s",
        "p",
        "br",
        "blockquote",
        "ol",
        "ul",
        "li",
        "pre",
        "code",
    }

    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden = True
        elif tag in self.allowed:
            self.parts.append(f"<{tag}>")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.hidden = False
        elif tag in self.allowed and tag != "br":
            self.parts.append(f"</{tag}>")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(escape(data))


def clean(value):
    parser = Formatting()
    parser.feed(value)
    parser.close()
    return "".join(parser.parts)
