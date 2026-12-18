import httpx
import pytest
from public_file import read

URL = "https://reports.invalid/annual"


def dns(name, *a, **kw):
    ip = "127.0.0.1" if name == "hidden.invalid" else "93.184.216.34"
    return [(None, None, None, None, (ip, 443))]


@pytest.mark.parametrize("body,mime", [(b"<p>Report</p>", "text/html"), (b"%PDF-fake", "application/pdf")])
def test_snapshot(body, mime):
    count = []

    def get(req):
        count.append(req)
        assert req.url.host == "93.184.216.34"
        assert req.headers["Host"] == "reports.invalid"
        assert req.extensions["sni_hostname"] == "reports.invalid"
        assert "cookie" not in req.headers and "authorization" not in req.headers
        if len(count) == 1:
            return httpx.Response(302, headers={"location": "/new", "set-cookie": "x=1"})
        return httpx.Response(200, content=body, headers={"content-type": mime})

    receipt, data = read(URL, resolve=dns, transport=httpx.MockTransport(get))
    assert data == body and len(count) == 2
    assert receipt["final_url"] == "https://reports.invalid/new"


@pytest.mark.parametrize(
    "target", ["https://hidden.invalid/a", "http://reports.invalid/a", URL, "https://u:p@reports.invalid/a"]
)
def test_refuse_before_request(target):
    seen = []

    def get(req):
        seen.append(req)
        return httpx.Response(302, headers={"location": target})

    with pytest.raises(ValueError):
        read(URL, resolve=dns, transport=httpx.MockTransport(get))
    assert len(seen) == 1
