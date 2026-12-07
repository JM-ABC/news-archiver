import os
import sys
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import google_news as g
import news_archiver as na


def _resp(body: bytes, encoding=None):
    r = mock.Mock()
    r.encoding = encoding
    r.raw.read.return_value = body
    r.raise_for_status.return_value = None
    return r


TITLE = "한 달 만에 57만 명 몰린 '앱' 뭐길래…네이버·쿠팡 '날벼락'"


def test_og_description_euc_kr_page():
    page = ('<html><head><meta charset="euc-kr">'
            '<meta property="og:description" content="AI지니 &#39;피클&#39; 돌풍, 네이버·쿠팡 빗장">'
            '</head></html>').encode("euc-kr")
    with mock.patch.object(g.requests, "get", return_value=_resp(page)):
        assert g.fetch_page_description("https://a.kr/1", TITLE) == "AI지니 '피클' 돌풍, 네이버·쿠팡 빗장"


def test_content_before_property_order():
    page = b'<head><meta content="Naver and Coupang block Pickle agent app" property="og:description"></head>'
    with mock.patch.object(g.requests, "get", return_value=_resp(page, "utf-8")):
        assert "Pickle" in g.fetch_page_description("https://a.kr/1", "Pickle app blocked")


def test_site_boilerplate_rejected():
    page = '<head><meta name="description" content="대한민국 대표 경제 미디어, 경제 뉴스 전문"></head>'.encode()
    with mock.patch.object(g.requests, "get", return_value=_resp(page, "utf-8")):
        assert g.fetch_page_description("https://a.kr/1", TITLE) == ""


def test_network_error_returns_empty():
    with mock.patch.object(g.requests, "get", side_effect=OSError):
        assert g.fetch_page_description("https://a.kr/1", TITLE) == ""


def test_fill_skips_unresolved_and_keeps_rss_excerpt():
    arts = [
        {"title": "a", "url": "https://news.google.com/rss/articles/X", "excerpt": ""},
        {"title": "b", "url": "https://news.google.com/rss/articles/Y", "excerpt": ""},
        {"title": "c", "url": "https://www.retaildive.com/x", "excerpt": "already"},
    ]
    resolved = {"https://news.google.com/rss/articles/X": "https://a.kr/1",
                "https://news.google.com/rss/articles/Y": "https://news.google.com/rss/articles/Y"}
    with mock.patch.object(na.google_news, "resolve_url", side_effect=resolved.get), \
         mock.patch.object(na.google_news, "fetch_page_description", return_value="본문 요약") as f:
        na.fill_page_excerpts(arts)
    assert [a["excerpt"] for a in arts] == ["본문 요약", "", "already"]
    f.assert_called_once_with("https://a.kr/1", "a")
