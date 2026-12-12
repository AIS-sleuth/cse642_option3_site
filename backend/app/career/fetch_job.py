"""Read ONE job posting from a link the user gives, so they do not have to copy and paste it.

Not a crawler: one page, only when the user asks, and the user reviews the text before saving.
Many sites (LinkedIn, Indeed, ...) need a login or JavaScript, or forbid automated access: then
this fails with a clear message and the user pastes the text instead.

Safety, because the backend fetches a URL someone typed (on a public server too):
- http(s) only, every hop of a redirect checked, and only public internet addresses: never
  localhost, private networks or cloud metadata (169.254.169.254).
- size and time limits; no cookies, no credentials.
"""
import html
import ipaddress
import json
import re
import socket
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

import httpx

# Sites such as LinkedIn, Indeed and Glassdoor show job pages to home connections but ask servers in
# cloud data centers (like this app on Google Cloud) to sign in. The app never signs in for anyone.
NEEDS_SIGN_IN = ("That site wants a sign-in before it shows the job to apps like this one (LinkedIn often does). "
                 "Copy the job text from your browser and paste it below instead.")
SIGN_IN = re.compile(r"(authwall|login|signin|sign-in|sign_in|checkpoint)", re.I)

MAX_BYTES = 2_000_000
MAX_REDIRECTS = 5
TIMEOUT = 15.0
MAX_TEXT = 20_000
HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; CareerCompanion/1.0; imports one job posting at the user's request)",
    "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.5",
}


def _check_url(url: str) -> None:
    parts = urlparse(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("Give a full web link that starts with http:// or https://.")
    try:
        infos = socket.getaddrinfo(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80))
    except socket.gaierror:
        raise ValueError("That web address could not be found. Check the link.") from None
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            raise ValueError("That link points to a private or local address, which is not allowed.")


class _Text(HTMLParser):
    """Visible text of a page: drops script, style and navigation chrome, keeps line breaks."""

    SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "header", "form", "button"}
    BREAK = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section", "article", "ul", "ol"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0
        self.title = ""
        self._in_title = False
        self.ld_json: list[str] = []
        self._in_ld = False

    def handle_starttag(self, tag, attrs):
        if tag == "script" and dict(attrs).get("type") == "application/ld+json":
            self._in_ld = True
        if tag in self.SKIP:
            self.skip += 1
        if tag == "title":
            self._in_title = True
        if tag in self.BREAK:
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("- ")

    def handle_endtag(self, tag):
        if tag == "script":
            self._in_ld = False
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        if tag == "title":
            self._in_title = False
        if tag in self.BREAK:
            self.parts.append("\n")

    def handle_data(self, data):
        if self._in_ld:
            self.ld_json.append(data)
        elif self._in_title:
            self.title += data
        elif not self.skip:
            self.parts.append(data)


def _tidy(text: str) -> str:
    lines = [re.sub(r"[ \t\xa0]+", " ", line).strip() for line in text.splitlines()]
    out, blank = [], False
    for line in lines:
        if line:
            out.append(line)
            blank = False
        elif not blank and out:
            out.append("")
            blank = True
    return "\n".join(out).strip()


def _html_to_text(fragment: str) -> str:
    p = _Text()
    p.feed(fragment)
    return _tidy("".join(p.parts))


def _job_posting(ld_blocks: list[str]) -> dict | None:
    """schema.org JobPosting, which most career sites embed for search engines: the cleanest source."""
    for raw in ld_blocks:
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        items = data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []
        for item in items:
            if isinstance(item, dict) and "JobPosting" in str(item.get("@type", "")):
                return item
    return None


def page_to_job_text(body: str, url: str) -> str:
    parser = _Text()
    parser.feed(body)
    posting = _job_posting(parser.ld_json)
    if posting:
        org = posting.get("hiringOrganization") or {}
        company = org.get("name", "") if isinstance(org, dict) else str(org)
        title = str(posting.get("title", "")).strip()
        head = f"{title}, {company}".strip(", ") if company else title
        description = _html_to_text(html.unescape(str(posting.get("description", ""))))
        text = f"{head}\n\n{description}".strip()
    else:
        page = _tidy("".join(parser.parts))
        head = _tidy(parser.title)
        text = f"{head}\n\n{page}".strip() if head and not page.startswith(head) else page
    return f"Link: {url}\n\n{text[:MAX_TEXT]}".strip()


def fetch_job_text(url: str, client: httpx.Client | None = None) -> str:
    """The text of the job posting at url, ready for the user to review and save."""
    url = url.strip()
    own = client is None
    client = client or httpx.Client(timeout=TIMEOUT, headers=HEADERS, follow_redirects=False)
    try:
        for _ in range(MAX_REDIRECTS + 1):
            _check_url(url)
            with client.stream("GET", url) as r:
                if r.is_redirect:
                    url = urljoin(url, r.headers.get("location", ""))
                    if SIGN_IN.search(urlparse(url).path):  # e.g. LinkedIn's /authwall: don't read a login page as a job
                        raise ValueError(NEEDS_SIGN_IN)
                    continue
                if r.status_code in (401, 403, 429, 999):
                    raise ValueError(NEEDS_SIGN_IN)
                if r.status_code == 404:
                    raise ValueError("That page was not found (404). Check the link.")
                if r.status_code >= 400:
                    raise ValueError(f"That site answered with an error ({r.status_code}). Copy and paste the job text instead.")
                kind = r.headers.get("content-type", "")
                if "html" not in kind and "text/plain" not in kind:
                    raise ValueError("That link is not a web page (it may be a PDF or a file). Copy and paste the job text instead.")
                chunks, size = [], 0
                for chunk in r.iter_bytes():
                    size += len(chunk)
                    if size > MAX_BYTES:
                        raise ValueError("That page is too large to read. Copy and paste the job text instead.")
                    chunks.append(chunk)
                body = b"".join(chunks).decode(r.encoding or "utf-8", errors="replace")
                text = page_to_job_text(body, url) if "html" in kind else f"Link: {url}\n\n{_tidy(body)[:MAX_TEXT]}"
                if len(text) < 200:
                    raise ValueError("Could not find the job text on that page (it may need JavaScript or a login). Copy and paste it instead.")
                return text
        raise ValueError("That link redirects too many times.")
    except httpx.TimeoutException:
        raise ValueError("That site took too long to answer. Try again, or copy and paste the job text.") from None
    except httpx.HTTPError:
        raise ValueError("Could not reach that site. Check the link, or copy and paste the job text.") from None
    finally:
        if own:
            client.close()
