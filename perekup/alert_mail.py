"""Extract unverified listing references from a configured search-alert inbox.

This module never connects to mail, follows redirects, assigns prices, or
creates tasks. A valid URL does not authenticate the message or the listing.
"""
from dataclasses import dataclass
from email import policy
from email.parser import BytesParser
from html.parser import HTMLParser
import re
from urllib.parse import urlsplit, urlunsplit

MAX_MESSAGE_SIZE = 2 * 1024 * 1024
MAX_LISTINGS = 100
PART = r'[a-z0-9][a-z0-9_-]{0,80}'
SOURCES = {
    'auto.ru': ('auto.ru', re.compile(rf'/cars/used/sale/{PART}/{PART}/([0-9]{{5,15}})-[a-f0-9]{{8}}/?')),
    'drom': ('auto.drom.ru', re.compile(rf'/{PART}/{PART}/{PART}/([0-9]{{5,15}})\.html')),
}
PLAIN_LINKS = re.compile(r'https?://[^\s<>"\']+', re.IGNORECASE)


@dataclass(frozen=True)
class AlertRef:
    provider: str
    listing_id: str
    url: str


class _Links(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == 'a':
            options = [v for k, v in attrs if k == 'href']
            if len(options) == 1 and options[0]:
                self.links.append(options[0])


def listing_alerts(raw: bytes, provider: str) -> list[AlertRef]:
    if provider not in SOURCES:
        raise ValueError('Не настроен источник уведомлений')
    if not isinstance(raw, bytes) or len(raw) > MAX_MESSAGE_SIZE:
        raise ValueError('Ожидается письмо не больше 2 МБ')
    host, path_format = SOURCES[provider]
    message = BytesParser(policy=policy.default).parsebytes(raw)
    urls = []
    for kind in ('plain', 'html'):
        part = message.get_body((kind,))
        if part is None or part.get_content_disposition() == 'attachment':
            continue
        try:
            content = part.get_content()
        except (LookupError, UnicodeError):
            continue
        if kind == 'plain':
            urls.extend(item.group().rstrip('.,);]') for item in PLAIN_LINKS.finditer(content))
        else:
            parser = _Links()
            parser.feed(content)
            parser.close()
            urls.extend(parser.links)
    found = {}
    for raw_url in urls:
        if len(raw_url) > 2048 or any(ord(char) < 33 for char in raw_url):
            continue
        try:
            url = urlsplit(raw_url)
        except ValueError:
            continue
        if url.scheme != 'https' or url.netloc != host:
            continue
        match = path_format.fullmatch(url.path)
        if not match:
            continue
        listing_id = match.group(1)
        if listing_id not in found:
            path = url.path.rstrip('/') + '/' if provider == 'auto.ru' else url.path
            found[listing_id] = AlertRef(provider, listing_id, urlunsplit(('https', host, path, '', '')))
        if len(found) >= MAX_LISTINGS:
            break
    return list(found.values())
