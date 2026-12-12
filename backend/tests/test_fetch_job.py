"""Reading one job posting from a link. No network: httpx.MockTransport plays the website."""
import socket

import httpx
import pytest

from app.career import fetch_job
from app.career.fetch_job import fetch_job_text

PUBLIC = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
LD_PAGE = """<html><head><title>Careers</title>
<script type="application/ld+json">{"@context": "https://schema.org", "@type": "JobPosting",
 "title": "Data Engineer", "hiringOrganization": {"@type": "Organization", "name": "Acme Health"},
 "description": "&lt;p&gt;Build pipelines in Python and SQL.&lt;/p&gt;&lt;ul&gt;&lt;li&gt;Airflow&lt;/li&gt;&lt;li&gt;dbt&lt;/li&gt;&lt;/ul&gt;&lt;p&gt;We value clear writing, testing and calm on-call habits across a small, friendly team.&lt;/p&gt;"}
</script></head><body><nav>Menu</nav><p>Apply now</p></body></html>"""
PLAIN_PAGE = "<html><head><title>ML Engineer - Beta Co</title><script>var x=1</script></head><body>" + \
    "<h1>ML Engineer</h1><p>" + "Train and ship models with PyTorch and Docker. " * 8 + "</p></body></html>"


@pytest.fixture(autouse=True)
def public_dns(monkeypatch):
    monkeypatch.setattr(fetch_job.socket, "getaddrinfo", lambda *a, **k: PUBLIC)


def client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)


def test_reads_schema_org_job_posting():
    c = client(lambda req: httpx.Response(200, text=LD_PAGE, headers={"content-type": "text/html"}))
    text = fetch_job_text("https://jobs.example.com/1", c)
    assert text.startswith("Link: https://jobs.example.com/1")
    assert "Data Engineer, Acme Health" in text and "- Airflow" in text and "Menu" not in text


def test_reads_visible_text_without_scripts():
    c = client(lambda req: httpx.Response(200, text=PLAIN_PAGE, headers={"content-type": "text/html; charset=utf-8"}))
    text = fetch_job_text("https://beta.example.com/ml", c)
    assert "ML Engineer - Beta Co" in text and "PyTorch" in text and "var x" not in text


def test_blocked_site_says_paste_instead():
    c = client(lambda req: httpx.Response(403, text="no"))
    with pytest.raises(ValueError, match="paste"):
        fetch_job_text("https://www.linkedin.com/jobs/view/1", c)


def test_redirect_to_a_sign_in_page_says_paste_instead():
    """LinkedIn sends cloud servers to its /authwall: say so, and never read the login page as a job."""
    def site(req):
        if req.url.path.startswith("/jobs/"):
            return httpx.Response(302, headers={"location": "https://www.linkedin.com/authwall?trk=x"})
        return httpx.Response(200, text=PLAIN_PAGE, headers={"content-type": "text/html"})
    with pytest.raises(ValueError, match="sign-in.*paste"):
        fetch_job_text("https://www.linkedin.com/jobs/view/1", client(site))


def test_status_999_says_sign_in():
    with pytest.raises(ValueError, match="sign-in"):
        fetch_job_text("https://www.linkedin.com/jobs/view/1", client(lambda req: httpx.Response(999, text="")))


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://x.example.com/a", "jobs.example.com"])
def test_only_web_links(url):
    with pytest.raises(ValueError, match="http"):
        fetch_job_text(url, client(lambda req: httpx.Response(200)))


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.5", "169.254.169.254", "::1"])
def test_private_addresses_are_refused(monkeypatch, ip):
    fam = socket.AF_INET6 if ":" in ip else socket.AF_INET
    monkeypatch.setattr(fetch_job.socket, "getaddrinfo", lambda *a, **k: [(fam, socket.SOCK_STREAM, 6, "", (ip, 80))])
    with pytest.raises(ValueError, match="private or local"):
        fetch_job_text("http://internal.example.com/", client(lambda req: httpx.Response(200)))


def test_redirect_to_private_address_is_refused(monkeypatch):
    def dns(host, *a, **k):
        ip = "127.0.0.1" if host == "localhost" else "93.184.216.34"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 80))]

    monkeypatch.setattr(fetch_job.socket, "getaddrinfo", dns)
    c = client(lambda req: httpx.Response(302, headers={"location": "http://localhost/admin"}))
    with pytest.raises(ValueError, match="private or local"):
        fetch_job_text("https://jobs.example.com/r", c)


def test_api_returns_text_for_review(monkeypatch):
    from fastapi.testclient import TestClient

    from app import main

    monkeypatch.setattr(main, "fetch_job_text", lambda url: f"Link: {url}\n\nJob text")
    r = TestClient(main.app).post("/api/jobs/fetch", json={"url": "https://jobs.example.com/1"})
    assert r.status_code == 200 and r.json()["text"].startswith("Link: https://jobs.example.com/1")
