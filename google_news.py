"""구글 뉴스 RSS 기사 → 원래 기사 주소·요약문.

kakao_notify(카톡 링크)와 news_archiver(요약 입력)가 같이 쓴다.
kakao_notify는 윈도우 전용 라이브러리를 불러오므로 Actions(리눅스)에서 쓸 수 있게 따로 뺐다.
"""
import html
import json
import re
import time

import requests


# ── 구글 뉴스 주소 → 원래 기사 주소 ────────────────────────────
# 구글의 비공식 통로라 언제든 막힐 수 있다. 실패하면 원래의 긴 주소를 그대로 쓴다.
_GOOGLE_ARTICLE = re.compile(r"https://news\.google\.com/(?:rss/)?articles/([\w-]+)")
_RESOLVE_TIMEOUT = 5
_RESOLVE_RETRY_WAIT = 3
# 실패 결과도 저장한다. 승인받은 메시지와 실제 보내는 메시지의 주소가 달라지면 안 된다.
_resolved_urls = {}


def _google_request(method: str, url: str, **kwargs) -> str:
    """429(요청이 너무 잦음)일 때만 한 번 쉬었다가 다시 시도한다."""
    for attempt in range(2):
        resp = requests.request(method, url, headers={"User-Agent": "Mozilla/5.0"},
                                timeout=_RESOLVE_TIMEOUT, **kwargs)
        if resp.status_code == 429 and attempt == 0:
            time.sleep(_RESOLVE_RETRY_WAIT)
            continue
        resp.raise_for_status()
        return resp.text


def _decode_google_url(article_id: str) -> str:
    page = _google_request("GET", f"https://news.google.com/rss/articles/{article_id}")
    sig = re.search(r'data-n-a-sg="([^"]+)"', page).group(1)
    ts = int(re.search(r'data-n-a-ts="(\d+)"', page).group(1))
    inner = json.dumps(["garturlreq", [["X", "X", ["X", "X"], None, None, 1, 1, "US:en", None, 1,
                        None, None, None, None, None, 0, 1], "X", "X", 1, [1, 1, 1], 1, 1, None, 0, 0, None, 0],
                        article_id, ts, sig])
    body = _google_request("POST", "https://news.google.com/_/DotsSplashUi/data/batchexecute",
                           data={"f.req": json.dumps([[["Fbv4je", inner, None, "generic"]]])})
    return json.loads(json.loads(body.split("\n\n")[1])[0][2])[1]


def resolve_url(url: str) -> str:
    if url in _resolved_urls:
        return _resolved_urls[url]
    result = url
    m = _GOOGLE_ARTICLE.match(url)
    if m:
        try:
            decoded = _decode_google_url(m.group(1))
            if not re.fullmatch(r"https?://\S+", decoded):
                raise ValueError("주소 형식이 아님")
            if len(decoded) < len(url):
                result = decoded
        except Exception as e:  # 주소 줄이기 때문에 발송이 멈추면 안 된다
            print(f"  [링크] 원래 주소를 못 찾아 긴 주소를 씁니다 ({type(e).__name__})")
    _resolved_urls[url] = result
    return result


# ── 기사 페이지의 요약문(meta description) ───────────────────────
# 구글 뉴스 RSS에는 본문이 없어 요약이 제목 한 줄에 기댄다. 2026-12-07 "한 달 만에 57만 명 몰린
# '앱' 뭐길래…네이버·쿠팡 '날벼락'"을 쇼핑앱 얘기로 지어냈는데, 기사 요약문에는 AI 대행 앱 '피클'을
# 네이버·쿠팡이 막았다는 내용이 있었다. 언론사 페이지는 대부분 og:description에 첫 문단을 넣는다.
_META_RE = {
    prop: re.compile(
        r'<meta\b[^>]*?(?:property|name)\s*=\s*["\']%s["\'][^>]*?content\s*=\s*["\']([^"\']*)'
        r'|<meta\b[^>]*?content\s*=\s*["\']([^"\']*)["\'][^>]*?(?:property|name)\s*=\s*["\']%s["\']'
        % (re.escape(prop), re.escape(prop)), re.I)
    for prop in ("og:description", "description")
}
_PAGE_TIMEOUT = 8
_PAGE_MAX_BYTES = 400_000


def _tokens(text: str) -> set:
    return {w for w in re.findall(r"[0-9A-Za-z가-힣]{2,}", text)}


def fetch_page_description(url: str, title: str = "") -> str:
    """기사 페이지의 og:description(없으면 description)을 평문으로 돌려준다. 실패하면 빈 문자열."""
    try:
        resp = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=_PAGE_TIMEOUT, stream=True)
        resp.raise_for_status()
        raw = resp.raw.read(_PAGE_MAX_BYTES, decode_content=True)
        resp.close()
    except Exception:
        return ""
    enc = resp.encoding if resp.encoding and resp.encoding.lower() != "iso-8859-1" else None
    if not enc:
        m = re.search(rb'charset\s*=\s*["\']?([\w-]+)', raw[:5000], re.I)
        enc = m.group(1).decode() if m else "utf-8"
    try:
        page = raw.decode(enc, "replace")
    except LookupError:
        page = raw.decode("utf-8", "replace")
    head = page.split("</head>", 1)[0]
    for rx in _META_RE.values():
        m = rx.search(head)
        if not m:
            continue
        text = html.unescape(html.unescape(m.group(1) or m.group(2) or ""))
        text = re.sub(r"\s+", " ", text).strip()
        if len(text) < 20:
            continue
        # 사이트 공통 소개문("대한민국 대표 경제지…")은 제목과 겹치는 단어가 없다
        if title and not (_tokens(text) & _tokens(title)):
            continue
        return text
    return ""
