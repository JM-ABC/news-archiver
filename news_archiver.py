"""
커머스 뉴스 아카이버 v3
- 대카테고리: 🇰🇷 국내 뉴스 / 🌎 글로벌 뉴스
- 소카테고리: 플랫폼 / 배송·물류 / 마케팅 / 유한킴벌리 경쟁사 / 기타
- RSS 40개 소스, 최대 22개 기사 (국내 12 + 글로벌 10, 플랫폼 우선)
- Claude API: 불렛포인트 요약 + 지역/소카테고리 분류 + 시사점
- ~/trends/trend_YYYY-MM-DD.txt 저장
- Notion Database 업로드 / Resend 이메일 발송
- --preview 플래그: Notion·이메일 건너뛰고 파일만 저장 후 stdout 출력
"""

import os
import sys
import re
import html as _html
import socket
import datetime
from collections import defaultdict
from itertools import zip_longest
from urllib.parse import urlparse

sys.stdout.reconfigure(encoding="utf-8")

import feedparser
import google_news
import anthropic
import resend
from notion_client import Client
from dotenv import load_dotenv

load_dotenv()

# ── 설정 ────────────────────────────────────────────────────────────────────
CLAUDE_API_KEY     = os.getenv("CLAUDE_API_KEY")
NOTION_API_KEY     = os.getenv("NOTION_API_KEY")
NOTION_DATABASE_ID = os.getenv("NOTION_DATABASE_ID")
NOTION_PAGE_ID     = os.getenv("NOTION_PAGE_ID")
RESEND_API_KEY     = os.getenv("RESEND_API_KEY")
EMAIL_FROM         = os.getenv("EMAIL_FROM")
EMAIL_TO           = os.getenv("EMAIL_TO", "")
EMAIL_BCC           = os.getenv("EMAIL_BCC", "")
EMAIL_UNSUBSCRIBE_URL = os.getenv("EMAIL_UNSUBSCRIBE_URL", "mailto:jmyoonkr@gmail.com?subject=수신거부")
TRENDS_DIR          = os.getenv("TRENDS_DIR", "./trends")

MAX_ARTICLES_PER_FEED = 10
MIN_NEW_ARTICLES      = 10
PREVIEW               = "--preview" in sys.argv

SELF_EXCLUDE_KEYWORDS = [
    "산업 분석 대상에서 제외",
    "커머스 채널 전략과 무관",
    "산업 뉴스 범주에서 제외",
    "제외합니다",
    "기사 제외",
    "산업 영향은 제한적",
    "파장은 제한적",
    "산업 파장은 제한적",
    "파급력은 제한적",
    "거리가 있습니다",
    "커머스 구조 변화보다는",
    "상세 분석 제외",
    "(제외",          # 제목이 "(제외 - 기타)"로 나온 경우 (2026-09-25)
    "처리 불가능한",  # "별도 처리 불가능한 뉴스입니다" (2026-09-25)
]

# 국내 우선순위 키워드 (필수 체크 브랜드)
KR_PRIORITY_KEYWORDS = [
    "쿠팡", "네이버쇼핑", "네이버", "컬리", "마켓컬리",
    "G마켓", "11번가", "무신사", "올리브영",
    "이마트", "홈플러스", "롯데마트", "코스트코",
]

# 글로벌 우선순위 키워드 (필수 체크 브랜드)
GL_PRIORITY_KEYWORDS = [
    "Amazon", "Walmart", "Target", "Costco", "eBay",
    "Temu", "Shein", "TikTok Shop", "AliExpress",
    "Zara", "Inditex", "Nike", "Adidas",
    "Kroger", "Instacart", "Shopee", "JD.com", "Mercado Libre",
]

PRIORITY_KEYWORDS = KR_PRIORITY_KEYWORDS + GL_PRIORITY_KEYWORDS

# 대카테고리
REGION_KR = "🇰🇷 국내 뉴스"
REGION_GL = "🌎 글로벌 뉴스"
REGIONS   = [REGION_KR, REGION_GL]

# 소카테고리 (출력 순서)
KR_SUBCATS = ["플랫폼", "배송/물류", "마케팅", "유한킴벌리 경쟁사", "기타"]
GL_SUBCATS = ["플랫폼", "배송/물류", "마케팅", "기타"]

# ── RSS 피드 ─────────────────────────────────────────────────────────────────
RSS_FEEDS = [
    # 국내 — 브랜드별 개별 수집 (각 최대 3개, 누락 방지)
    {"label": "KR-쿠팡",       "region": REGION_KR, "max": 3,
     "url": "https://news.google.com/rss/search?q=쿠팡&hl=ko&gl=KR&ceid=KR:ko"},
    {"label": "KR-네이버쇼핑", "region": REGION_KR, "max": 3,
     "url": "https://news.google.com/rss/search?q=네이버+스마트스토어&hl=ko&gl=KR&ceid=KR:ko"},
    {"label": "KR-컬리",       "region": REGION_KR, "max": 3,
     "url": "https://news.google.com/rss/search?q=컬리+마켓컬리&hl=ko&gl=KR&ceid=KR:ko"},
    {"label": "KR-무신사",     "region": REGION_KR, "max": 3,
     "url": "https://news.google.com/rss/search?q=무신사&hl=ko&gl=KR&ceid=KR:ko"},
    {"label": "KR-올리브영",   "region": REGION_KR, "max": 3,
     "url": "https://news.google.com/rss/search?q=올리브영&hl=ko&gl=KR&ceid=KR:ko"},
    {"label": "KR-이마트",     "region": REGION_KR, "max": 3,
     "url": "https://news.google.com/rss/search?q=이마트&hl=ko&gl=KR&ceid=KR:ko"},
    {"label": "KR-홈플러스",   "region": REGION_KR, "max": 3,
     "url": "https://news.google.com/rss/search?q=홈플러스&hl=ko&gl=KR&ceid=KR:ko"},
    {"label": "KR-롯데마트",   "region": REGION_KR, "max": 3,
     "url": "https://news.google.com/rss/search?q=롯데마트&hl=ko&gl=KR&ceid=KR:ko"},
    {"label": "KR-11번가",     "region": REGION_KR, "max": 3,
     "url": "https://news.google.com/rss/search?q=11번가&hl=ko&gl=KR&ceid=KR:ko"},
    {"label": "KR-G마켓",      "region": REGION_KR, "max": 3,
     "url": "https://news.google.com/rss/search?q=G마켓&hl=ko&gl=KR&ceid=KR:ko"},
    # 국내 — 플랫폼·유통사 (각 최대 2개). 주제 피드보다 앞에 둔다 — 비우선 기사 몫 자리는
    # 피드 순서대로 돌아가며 채우므로, 앞에 있는 피드가 먼저 들어간다.
    # 한 피드에 브랜드를 공백으로 나열하면 AND 검색이 되어 0건이다 (2026-10-14: 카카오·당근·롯데온·
    # CJ온스타일·GS리테일·아모레·LG생활건강·29CM/에이블리가 수개월간 0건). 브랜드당 피드 하나.
    {"label": "KR-카카오쇼핑", "region": REGION_KR, "max": 2,
     "url": "https://news.google.com/rss/search?q=카카오+선물하기&hl=ko&gl=KR&ceid=KR:ko"},
    {"label": "KR-배민",       "region": REGION_KR, "max": 2,
     "url": "https://news.google.com/rss/search?q=배달의민족+배민&hl=ko&gl=KR&ceid=KR:ko"},
    {"label": "KR-에이블리",   "region": REGION_KR, "max": 2,
     "url": "https://news.google.com/rss/search?q=에이블리&hl=ko&gl=KR&ceid=KR:ko"},
    {"label": "KR-W컨셉",      "region": REGION_KR, "max": 2,
     "url": "https://news.google.com/rss/search?q=W컨셉&hl=ko&gl=KR&ceid=KR:ko"},
    # 기사가 적다 (4일 기준 0~2건). 스타일쉐어는 업계 뉴스가 거의 없어 뺐다.
    {"label": "KR-29CM",       "region": REGION_KR, "max": 1,
     "url": "https://news.google.com/rss/search?q=29CM&hl=ko&gl=KR&ceid=KR:ko"},
    # "지그재그" 단독은 일반 단어 칼럼이 섞여 회사명을 AND로 붙였다.
    {"label": "KR-지그재그",   "region": REGION_KR, "max": 2,
     "url": "https://news.google.com/rss/search?q=지그재그+카카오스타일&hl=ko&gl=KR&ceid=KR:ko"},
    {"label": "KR-당근",       "region": REGION_KR, "max": 2,
     "url": "https://news.google.com/rss/search?q=당근마켓&hl=ko&gl=KR&ceid=KR:ko"},
    # "SSG닷컴" 단독은 세일 홍보 기사가 대부분이라 AND 형태를 유지한다 (여기선 사업 기사만 남는다).
    {"label": "KR-SSG",        "region": REGION_KR, "max": 2,
     "url": "https://news.google.com/rss/search?q=SSG닷컴+신세계닷컴&hl=ko&gl=KR&ceid=KR:ko"},
    {"label": "KR-롯데온",     "region": REGION_KR, "max": 2,
     "url": "https://news.google.com/rss/search?q=롯데온&hl=ko&gl=KR&ceid=KR:ko"},
    {"label": "KR-더현대",     "region": REGION_KR, "max": 2,
     "url": "https://news.google.com/rss/search?q=더현대+현대백화점+온라인&hl=ko&gl=KR&ceid=KR:ko"},
    {"label": "KR-CJ온스타일", "region": REGION_KR, "max": 2,
     "url": "https://news.google.com/rss/search?q=CJ온스타일&hl=ko&gl=KR&ceid=KR:ko"},
    {"label": "KR-GS리테일",   "region": REGION_KR, "max": 2,
     "url": "https://news.google.com/rss/search?q=GS리테일&hl=ko&gl=KR&ceid=KR:ko"},
    {"label": "KR-오늘의집",   "region": REGION_KR, "max": 2,
     "url": "https://news.google.com/rss/search?q=오늘의집&hl=ko&gl=KR&ceid=KR:ko"},
    {"label": "KR-아모레",     "region": REGION_KR, "max": 2,
     "url": "https://news.google.com/rss/search?q=아모레퍼시픽&hl=ko&gl=KR&ceid=KR:ko"},
    {"label": "KR-LGH&H",      "region": REGION_KR, "max": 2,
     "url": "https://news.google.com/rss/search?q=LG생활건강&hl=ko&gl=KR&ceid=KR:ko"},
    # "다이소" 단독은 입점·출시 홍보 기사뿐이라 매출을 붙여 사업 기사만 받는다.
    {"label": "KR-다이소",     "region": REGION_KR, "max": 2,
     "url": "https://news.google.com/rss/search?q=다이소+매출&hl=ko&gl=KR&ceid=KR:ko"},
    # 국내 — 주제별 보강. 주제어 하나당 피드 하나로 둔다.
    {"label": "KR-이커머스",   "region": REGION_KR, "max": 2,
     "url": "https://news.google.com/rss/search?q=이커머스+시장&hl=ko&gl=KR&ceid=KR:ko"},
    {"label": "KR-새벽배송",   "region": REGION_KR, "max": 3,
     "url": "https://news.google.com/rss/search?q=새벽배송&hl=ko&gl=KR&ceid=KR:ko"},
    # 같은 사건을 여러 매체가 받아쓰는 비율이 높아 max를 낮게 잡았다.
    {"label": "KR-풀필먼트",   "region": REGION_KR, "max": 2,
     "url": "https://news.google.com/rss/search?q=풀필먼트&hl=ko&gl=KR&ceid=KR:ko"},
    {"label": "KR-소비트렌드", "region": REGION_KR, "max": 3,
     "url": "https://news.google.com/rss/search?q=소비트렌드&hl=ko&gl=KR&ceid=KR:ko"},
    {"label": "KR-유통정책",   "region": REGION_KR, "max": 3,
     "url": "https://news.google.com/rss/search?q=온라인플랫폼+규제&hl=ko&gl=KR&ceid=KR:ko"},
    {"label": "KR-패션플랫폼", "region": REGION_KR, "max": 2,
     "url": "https://news.google.com/rss/search?q=패션플랫폼&hl=ko&gl=KR&ceid=KR:ko"},
    {"label": "KR-뷰티플랫폼", "region": REGION_KR, "max": 2,
     "url": "https://news.google.com/rss/search?q=뷰티플랫폼&hl=ko&gl=KR&ceid=KR:ko"},
    # 국내 — 유한킴벌리 경쟁사
    {"label": "KR-유한킴벌리", "region": REGION_KR,
     "url": "https://news.google.com/rss/search?q=화장지+생리대+기저귀+물티슈+유아스킨케어+유한킴벌리+깨끗한나라&hl=ko&gl=KR&ceid=KR:ko"},
    # 글로벌 — 메가 유통사: 브랜드별 개별 수집 (국내 브랜드 피드와 동일 구조)
    # 구글 뉴스는 공백을 AND로 해석한다. 여러 브랜드를 한 줄에 나열하면
    # "그 단어가 전부 들어간 기사"를 찾게 되어 사실상 0건이 된다. (상세: CLAUDE.md)
    # 브랜드명 뒤의 ecommerce는 소비자 가십(할인·매장 목격담)을 걸러내는 맥락어다.
    {"label": "GL-Amazon",     "region": REGION_GL, "trusted_only": True, "max": 2,
     "url": "https://news.google.com/rss/search?q=Amazon+ecommerce&hl=en-US&gl=US&ceid=US:en"},
    {"label": "GL-Walmart",    "region": REGION_GL, "trusted_only": True, "max": 2,
     "url": "https://news.google.com/rss/search?q=Walmart+ecommerce&hl=en-US&gl=US&ceid=US:en"},
    {"label": "GL-Target",     "region": REGION_GL, "trusted_only": True, "max": 1,
     "url": "https://news.google.com/rss/search?q=Target+ecommerce&hl=en-US&gl=US&ceid=US:en"},
    {"label": "GL-Costco",     "region": REGION_GL, "trusted_only": True, "max": 1,
     "url": "https://news.google.com/rss/search?q=Costco+ecommerce&hl=en-US&gl=US&ceid=US:en"},
    # 글로벌 — 신흥 플랫폼 (Temu·Shein·TikTok Shop)
    {"label": "GL-Temu/Shein", "region": REGION_GL, "trusted_only": True, "max": 1,
     "url": "https://news.google.com/rss/search?q=Temu+OR+Shein&hl=en-US&gl=US&ceid=US:en"},
    # "TikTok Shop" 단독 검색은 지역 소상공인 입점 소식이 대부분이라 sales를 함께 건다.
    {"label": "GL-TikTokShop", "region": REGION_GL, "trusted_only": True, "max": 1,
     "url": "https://news.google.com/rss/search?q=%22TikTok+Shop%22+sales&hl=en-US&gl=US&ceid=US:en"},
    # 글로벌 전문 미디어
    {"label": "EN-RetailDive",    "region": REGION_GL, "max": 4, "url": "https://www.retaildive.com/feeds/news/"},
    {"label": "EN-ModernRetail",  "region": REGION_GL, "max": 3, "url": "https://www.modernretail.co/feed/"},
    {"label": "EN-GroceryDive",   "region": REGION_GL, "max": 3, "url": "https://www.grocerydive.com/feeds/news/"},
    {"label": "EN-PYMNTS",        "region": REGION_GL, "max": 3, "url": "https://www.pymnts.com/category/retail/feed/"},
    {"label": "EN-ChainStoreAge", "region": REGION_GL, "max": 3, "url": "https://chainstoreage.com/feed"},
    # 글로벌 — 버티컬·신흥 플랫폼 (후순위, 각 최대 2개)
    {"label": "GL-Shopify",       "region": REGION_GL, "trusted_only": True, "max": 2,
     "url": "https://news.google.com/rss/search?q=Shopify+ecommerce&hl=en-US&gl=US&ceid=US:en"},
    {"label": "GL-유럽패션",      "region": REGION_GL, "max": 2,
     "url": "https://news.google.com/rss/search?q=Zalando+ASOS+ecommerce&hl=en-US&gl=US&ceid=US:en"},
    {"label": "GL-Flipkart",      "region": REGION_GL, "max": 2,
     "url": "https://news.google.com/rss/search?q=Flipkart+India+ecommerce&hl=en-US&gl=US&ceid=US:en"},
]

# ── 헬퍼 ────────────────────────────────────────────────────────────────────
_CIRCLE = ["①","②","③","④","⑤","⑥","⑦","⑧","⑨","⑩",
           "⑪","⑫","⑬","⑭","⑮","⑯","⑰","⑱","⑲","⑳",
           "㉑","㉒","㉓","㉔","㉕","㉖","㉗","㉘","㉙","㉚"]

def circle_num(n: int) -> str:
    return _CIRCLE[n - 1] if 1 <= n <= len(_CIRCLE) else f"({n})"

def _strip_md(text: str) -> str:
    text = re.sub(r"\*+", "", text)
    text = re.sub(r"#+\s*", "", text)
    return text.strip()

def _normalize_title(title: str) -> str:
    front = re.split(r"[…:\-]", title)[0]
    return re.sub(r"[^\w가-힣]", "", front.lower())

def _title_bigrams(title: str) -> set[str]:
    norm = _normalize_title(title)
    return {norm[i:i+2] for i in range(len(norm) - 1)} if len(norm) > 1 else set()

_QUOTE_RE = re.compile(
    r'[「『〈《“‘]([^」』〉》”’\n]{2,})[」』〉》”’]'
    r'|"([^"\n]{2,})"'
    r"|'([^'\n]{2,})'"
)

def _extract_event_key(title: str) -> tuple[str, str] | None:
    """제목에서 (브랜드키워드, 따옴표/홑낫표 안 이벤트명) 쌍 추출."""
    title_lower = title.lower()
    brand = next((kw for kw in PRIORITY_KEYWORDS if kw.lower() in title_lower), None)
    if not brand:
        return None
    m = _QUOTE_RE.search(title)
    if not m:
        return None
    event = next((g for g in m.groups() if g), None)
    return (brand.lower(), event.lower()) if event else None

def _extract_brands(title: str) -> set[str]:
    """제목에서 우선순위 브랜드 키워드 추출."""
    title_lower = title.lower()
    return {kw.lower() for kw in PRIORITY_KEYWORDS if kw.lower() in title_lower}

def _extract_core_nouns(title: str) -> set[str]:
    """제목에서 3글자 이상 한글 명사 및 영문 단어 추출 (브랜드 키워드·브랜드+조사 형태 제외)."""
    ko = set(re.findall(r'[가-힣]{3,}', title))
    en = {w.lower() for w in re.findall(r'[A-Za-z]{3,}', title)}
    brand_set_ko = {kw for kw in PRIORITY_KEYWORDS}          # 원형 (Korean)
    brand_set_en = {kw.lower() for kw in PRIORITY_KEYWORDS}  # 소문자 (English)
    result: set[str] = set()
    for w in ko:
        # 브랜드 원형 또는 브랜드+조사(1~2글자) 형태 제거
        if not any(
            w == b or (len(w) > len(b) and w[:len(b)] == b and len(w) - len(b) <= 2)
            for b in brand_set_ko
        ):
            result.add(w)
    for w in en:
        if w not in brand_set_en:
            result.add(w)
    return result

def deduplicate_within_session(articles: list[dict]) -> list[dict]:
    """동일 사건 다중 보도 제거 — 3단계 체크:
    1차 이벤트 키(브랜드+따옴표 이벤트명), 2차 브랜드+핵심명사, 3차 바이그램 유사도 50%."""
    kept_event_keys: list[tuple[str, str] | None] = []
    kept_brands: list[set[str]] = []
    kept_nouns: list[set[str]] = []
    kept_bigrams: list[set[str]] = []
    result: list[dict] = []
    skipped = 0

    for a in articles:
        title  = a["title"]
        ev_key = _extract_event_key(title)
        brands = _extract_brands(title)
        nouns  = _extract_core_nouns(title)
        bg     = _title_bigrams(title)
        is_dup = False

        # 1차: 이벤트 키 (브랜드 + 따옴표 이벤트명 동일)
        if ev_key and any(ev_key == k for k in kept_event_keys if k):
            is_dup = True

        # 2차: 공통 브랜드 키워드 + 공통 핵심명사
        if not is_dup and brands:
            for kb, kn in zip(kept_brands, kept_nouns):
                if brands & kb and nouns & kn:
                    is_dup = True
                    break

        # 3차: 바이그램 유사도 50%
        if not is_dup:
            is_dup = any(
                bg and kb and len(bg & kb) / min(len(bg), len(kb)) >= 0.50
                for kb in kept_bigrams
            )

        if is_dup:
            skipped += 1
        else:
            kept_event_keys.append(ev_key)
            kept_brands.append(brands)
            kept_nouns.append(nouns)
            kept_bigrams.append(bg)
            result.append(a)

    if skipped:
        print(f"  동일 사건 중복 {skipped}개 제거 → {len(result)}개 유지")
    return result


# ── 인사 기사 필터링 ──────────────────────────────────────────────────────────
# 단순 임원 교체·발령 패턴 — 제목만으로 명확히 판별되는 경우만 제외
_HR_PATTERNS = [
    # 국내: "~로 선임", "~에 선임", "대표이사 취임" 등
    r"(대표이사|사장|부사장|전무|상무|이사|본부장|센터장).{0,6}(선임|임명|취임|발령|부임)",
    r"(선임|임명|취임|발령).{0,6}(대표이사|사장|부사장|전무|상무|이사|본부장)",
    r"임원\s*인사",
    r"인사\s*발령",
    r"인사\s*이동",
    # 영문: "appointed as", "names new CEO", "steps down as", "resigns as"
    r"\bappointed\s+(as\s+)?(new\s+)?(CEO|COO|CFO|CTO|CMO|President|Chief|VP|Director)\b",
    r"\bnames\s+(new\s+)?(CEO|COO|CFO|CTO|CMO|President|Chief|VP|Director)\b",
    r"\b(steps?\s+down|resign(s|ed)?)\s+as\s+(CEO|COO|CFO|CTO|CMO|President|Chief)\b",
]
_HR_RE = re.compile("|".join(_HR_PATTERNS), re.IGNORECASE)

def filter_hr_articles(articles: list[dict]) -> list[dict]:
    """단순 인사 발령·임원 교체 기사를 제목 패턴으로 사전 제거."""
    kept, skipped = [], 0
    for a in articles:
        if _HR_RE.search(a["title"]):
            skipped += 1
        else:
            kept.append(a)
    if skipped:
        print(f"  인사 기사 {skipped}개 제거 → {len(kept)}개 유지")
    return kept


# ── 광고성 매체 차단 ─────────────────────────────────────────────────────────
# 기사 단위가 아니라 "매체 단위"로 차단한다.
# 마케팅 대행사 커뮤니티·자동생성 매체는 제목에 광고 단어를 쓰지 않기 때문에
# _AD_PATTERNS(제목 정규식)로는 구조적으로 걸러지지 않는다.
# 새 매체를 막으려면 아래 리스트에 한 줄만 추가하면 된다.
BLOCKED_PUBLISHERS = [
    "아이보스",          # 마케팅 대행사 커뮤니티 — 순위 리워드·체험단 판매글이 대부분
    "Shopify",           # 자사 SEO 콘텐츠 마케팅 (가이드·통계 글) — 뉴스 아님
]
BLOCKED_DOMAINS = [
    "i-boss.co.kr",
    "aifnlife.co.kr",    # AI 자동생성 성격의 저품질 매체
    "shopify.com",
]
# 의도적으로 차단하지 않는 매체:
#   - "네이버 프리미엄콘텐츠": 실적·재무 분석 칼럼 품질이 높다
#   - "브런치": 잡글이 섞이지만 당근마켓 성장 분석 등 볼 만한 글이 있어 살려둔다
#
# 아이보스 칼럼(i-boss.co.kr/ab-74667)은 읽을 만하지만 Google News가 뉴스로 색인하지
# 않는다. RSS 표본 249건 중 칼럼 게시판 글은 0건이었고, 색인되는 건 "서비스 홍보",
# "마케팅 대행", "자유게시판" 같은 판매·홍보 게시판뿐이다(전체의 74%는 게시판 표시조차
# 없어 게시판 단위 선별도 불가능). 따라서 전면 차단해도 칼럼 손실은 발생하지 않는다.

def _publisher_blocked(name: str, domain: str) -> bool:
    if name and any(b in name for b in BLOCKED_PUBLISHERS):
        return True
    return bool(domain) and any(d in domain for d in BLOCKED_DOMAINS)


# ── 글로벌 신뢰 매체 (허용 목록) ─────────────────────────────────────────────
# 영문 구글 뉴스는 브랜드명만 언급되면 매체를 가리지 않고 가져온다.
# 차단 목록 방식으로는 저품질 매체가 끝없이 새로 나타나므로, "trusted_only": True인
# 피드에서는 아래 도메인의 기사만 받는다. 목록 밖 기사는 건너뛰고 같은 피드의
# 다음 기사가 그 자리를 채운다.
# 2026-09-14 사례: Amazon 피드 상위가 upi.com(화물사 사고)·EcommerceBytes였고
# TechCrunch·ADWEEK 기사는 max에 막혀 탈락했다.
# 로그의 "신뢰 매체 외 제외" 목록에서 좋은 매체가 보이면 여기에 한 줄 추가한다.
# 서브도메인은 자동 허용하지 않는다 (markets.businessinsider.com은 보도자료 게시판).
GL_TRUSTED_DOMAINS = [
    # 종합 경제·통신
    "reuters.com", "bloomberg.com", "cnbc.com", "wsj.com", "ft.com",
    "nytimes.com", "apnews.com", "axios.com", "fortune.com", "businessinsider.com",
    "scmp.com", "asia.nikkei.com",
    # 테크·광고·미디어
    "techcrunch.com", "theverge.com", "theinformation.com",
    "adweek.com", "adage.com", "digiday.com",
    # 리테일·커머스 전문
    "modernretail.co", "retaildive.com", "grocerydive.com", "supplychaindive.com",
    "chainstoreage.com", "pymnts.com", "marketplacepulse.com", "digitalcommerce360.com",
    "retailtouchpoints.com", "emarketer.com", "freightwaves.com",
    # 패션·뷰티 산업
    "businessoffashion.com", "voguebusiness.com", "wwd.com",
    "fashionnetwork.com", "just-style.com",
]

def _publisher_trusted(domain: str) -> bool:
    host = (domain or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return host in GL_TRUSTED_DOMAINS


# ── 광고/홍보성 기사 필터링 ──────────────────────────────────────────────────
_AD_PATTERNS = [
    r"찾아볼\s*땐",
    r"리뷰\s*작업",
    r"리뷰\s*대행",
    r"홍보\s*대행",
    r"마케팅\s*대행",
    r"체험단\s*모집",
    r"별점\s*리뷰.{0,10}방법",
    r"협찬\s*받",
    r"광고\s*대행",
    r"바이럴\s*마케팅",
    r"인플루언서\s*모집",
    r"블로그\s*마케팅\s*대행",
    # 낚시성·정보성 광고 콘텐츠 (마케팅 커뮤니티 발행 글 패턴)
    # 가구매: "추가구매"·"가구매출"·"가구매장"은 정상 단어이므로 제외
    r"(?<![추증])가구매(?![출장입])",
    r"상위\s*노출.{0,12}(방법|비법|노하우|대행|작업|보장|올리|시키)",
    r"(하는|올리는|늘리는|만드는|잡는)\s*(방법|노하우|비법)",
    r"이유는\s*따로\s*있",
    r"모르면\s*(손해|망)",
    r"이것만\s*(알면|하면)",
    r"꿀팁",
    r"완전\s*정복",
    # "총정리"는 단독으로 쓰면 정상 기사(예: 전자상거래법 개정안 총정리)를 잡으므로
    # 광고성 문맥이 붙은 경우만 차단한다
    r"(방법|노하우|비법|꿀팁)\s*총정리",
    r"무료\s*(체험|배포|나눔|세미나|웨비나|강의)",
    r"(세미나|웨비나|컨퍼런스)\s*(안내|모집)",
    r"수강생\s*모집",
    r"성공\s*사례\s*공유",
    # 영문 저관련 패턴
    r"\bproxy\s+fight\b",
    r"\bboard\s+seat\b",
    r"\bInstagram\s+followers?\b",
    r"\bThe\s+Backroom:",
]
_AD_RE = re.compile("|".join(_AD_PATTERNS), re.IGNORECASE)

def filter_ad_articles(articles: list[dict]) -> list[dict]:
    """광고·홍보성 기사를 제목 패턴으로 사전 제거."""
    kept, dropped = [], []
    for a in articles:
        m = _AD_RE.search(a["title"])
        if m:
            dropped.append((m.group(0).strip(), a))
        else:
            kept.append(a)
    if dropped:
        print(f"  광고/홍보 기사 {len(dropped)}개 제거 → {len(kept)}개 유지")
        for hit, a in dropped:
            pub = a.get("publisher") or a["source"]
            print(f"    - [{hit}] {pub}: {a['title'][:60]}")
    return kept


# ── 중복 필터링 ───────────────────────────────────────────────────────────────
def load_seen_records(days: int = 7) -> tuple[set[str], set[str]]:
    """최근 N일 trends 파일에서 URL과 정규화 제목 추출."""
    seen_urls, seen_titles = set(), set()
    KST = datetime.timezone(datetime.timedelta(hours=9))
    today_kst = datetime.datetime.now(KST).date()
    for i in range(1, days + 1):
        date = today_kst - datetime.timedelta(days=i)
        fp = os.path.join(TRENDS_DIR, f"trend_{date}.txt")
        if not os.path.exists(fp):
            continue
        try:
            with open(fp, encoding="utf-8") as f:
                content = f.read()
            # 구버전(URL:)과 신버전(원문:) 모두 지원
            for url in re.findall(r"(?:URL|원문):\s*(https?://\S+)", content):
                seen_urls.add(url.strip())
            for line in content.splitlines():
                m = re.match(r"[①-⑳㉑-㉚]\s+(.+)", line.strip())
                if m:
                    seen_titles.add(_normalize_title(m.group(1)))
        except Exception as e:
            print(f"  [경고] {fp} 읽기 실패: {e}")
    print(f"  최근 {days}일 기록: URL {len(seen_urls)}개, 제목 {len(seen_titles)}개")
    return seen_urls, seen_titles


def filter_duplicates(articles: list[dict],
                      seen_urls: set[str],
                      seen_titles: set[str]) -> list[dict]:
    new_articles, skipped = [], 0
    for a in articles:
        if a["url"] in seen_urls or _normalize_title(a["title"]) in seen_titles:
            skipped += 1
            continue
        new_articles.append(a)
    print(f"  중복 제외 {skipped}개 → 새 기사 {len(new_articles)}개")
    return new_articles


KR_MAX       = 12  # 국내 최대 기사 수
GL_MAX       = 10  # 글로벌 최대 기사 수
PER_BRAND_MAX = 2  # 브랜드(우선순위 키워드)별 최대 기사 수 — 상위 플랫폼 과점 방지
# 국내 자리 중 주요 브랜드 외 기사 몫. 없으면 주요 브랜드 6곳 × 2개로 12자리가 다 차서
# SSG·오늘의집·배민 같은 기사가 한 번도 못 들어갔다 (2026-09-20~10-12 리포트 7개 기준 0건).
# 비우선 기사가 모자라면 남는 자리는 주요 브랜드가 다시 채운다.
KR_OTHERS_RESERVED = 4

def _brand_match(kw: str, title: str, source: str) -> bool:
    """1순위: 소스 라벨 포함. 2순위: 한국어 조사 패턴. 3순위: 영문 단어 경계."""
    if kw in source:
        return True
    front = title[:20]
    if re.search(re.escape(kw) + r"[이가은는,]", front):
        return True
    return bool(re.search(r"(?i)\b" + re.escape(kw) + r"\b", title))


def _matched_brand(a: dict, priority_kws: list[str]) -> str | None:
    # 1순위: 소스 라벨 매칭 / 2순위: 제목 앞 20자 + 주격 조사 패턴
    return next((kw for kw in priority_kws if _brand_match(kw, a["title"], a["source"])), None)


def prioritize_and_limit(articles: list[dict], taken: list[dict] | None = None) -> list[dict]:
    """국내/글로벌 쿼터를 분리, 브랜드별 PER_BRAND_MAX개 상한 후 남은 슬롯은 비우선 기사로 채움.

    순서: [우선순위 기사(브랜드별 최대 2개)] + [비우선 기사]
    → overflow(상한 초과 브랜드 기사)는 결과에서 완전히 제외.
      단일 브랜드 과점을 방지하며, 빈 슬롯은 채우지 않고 그대로 둔다.
    reserved: 비우선 기사 몫으로 남겨둘 자리 수. 비우선 기사가 모자라면 우선순위 기사가 채운다.
    taken: 이미 확정된 기사 (보충 선발용). 쿼터·브랜드 상한·예약 자리에서 이만큼을 먼저 뺀다.
    """
    taken = taken or []

    def _pick(pool: list[dict], limit: int, priority_kws: list[str], reserved: int = 0,
              taken_r: list[dict] = ()) -> list[dict]:
        brand_count: dict[str, int] = defaultdict(int)
        for a in taken_r:
            matched = _matched_brand(a, priority_kws)
            if matched:
                brand_count[matched] += 1
            else:
                reserved -= 1
        limit -= len(taken_r)
        reserved = max(0, reserved)
        if limit <= 0:
            return []
        top, others, overflow = [], [], []
        capped: set[str] = set()

        for a in pool:
            matched = _matched_brand(a, priority_kws)
            if matched:
                if brand_count[matched] < PER_BRAND_MAX:
                    top.append(a)
                    brand_count[matched] += 1
                else:
                    capped.add(matched)
                    overflow.append(a)
            else:
                others.append(a)

        if capped:
            print(f"  브랜드 상한({PER_BRAND_MAX}개) 적용: {', '.join(sorted(capped))}")
        # 비우선 기사는 피드별로 돌아가며 세운다 — 앞쪽 피드 하나가 예약 자리를 독차지하지 않게.
        by_feed: dict[str, list[dict]] = defaultdict(list)
        for a in others:
            by_feed[a["source"]].append(a)
        others = [a for rnd in zip_longest(*by_feed.values()) for a in rnd if a is not None]

        n_others = min(len(others), reserved)
        n_top = min(len(top), limit - n_others)
        n_others = min(len(others), limit - n_top)
        return top[:n_top] + others[:n_others]

    kr = _pick([a for a in articles if a["region"] == REGION_KR], KR_MAX, KR_PRIORITY_KEYWORDS,
               reserved=KR_OTHERS_RESERVED,
               taken_r=[a for a in taken if a["region"] == REGION_KR])
    gl = _pick([a for a in articles if a["region"] == REGION_GL], GL_MAX, GL_PRIORITY_KEYWORDS,
               taken_r=[a for a in taken if a["region"] == REGION_GL])
    result = kr + gl
    print(f"  국내 {len(kr)}개 + 글로벌 {len(gl)}개 = {len(result)}개 선택")
    return result


# ── Claude 호출 ──────────────────────────────────────────────────────────────
# summarize_articles()와 generate_insights()가 같이 쓴다.
CLAUDE_MODEL = "claude-sonnet-5-5"


def _response_text(response) -> str:
    """텍스트 블록만 이어 붙인다. 최신 모델은 thinking 블록이 먼저 올 수 있다."""
    return "".join(b.text for b in response.content if getattr(b, "type", "") == "text")


# ── 뉴스 수집 ────────────────────────────────────────────────────────────────
EXCERPT_MAX_CHARS = 300


def _rss_excerpt(entry, feed_url: str) -> str:
    """RSS 본문(description) 앞부분을 평문으로 돌려준다.

    제목만 넘기면 Haiku가 요약 불렛을 추측으로 채운다 (2026-12-07: 질문형 제목
    "Did focusing on price take air out of grocers' Thanksgiving sales?"를
    "판매 부진·수익성 압박"으로 단정, 본문은 매장 방문 감소 얘기였다).
    구글 뉴스 RSS의 description은 제목+매체명 링크뿐이라 쓰지 않는다.
    """
    if "news.google.com" in feed_url:
        return ""
    raw = entry.get("summary") or entry.get("description") or ""
    text = re.sub(r"<[^>]+>", " ", raw)
    text = _html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return ""
    title = re.sub(r"\s+", " ", entry.get("title", "")).strip()
    # 본문이 제목 반복뿐이면 정보가 없다
    if title and text.startswith(title) and len(text) < len(title) + 40:
        return ""
    if len(text) > EXCERPT_MAX_CHARS:
        cut = text[:EXCERPT_MAX_CHARS]
        # 단어 중간에서 자르지 않는다
        if " " in cut[-30:]:
            cut = cut[: cut.rfind(" ")]
        text = cut + "…"
    return text


def fetch_articles() -> list[dict]:
    cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=4)
    articles, seen_urls, skipped_old = [], set(), 0
    blocked_pub: list[tuple[str, str]] = []
    untrusted_pub: list[tuple[str, str, str]] = []

    socket.setdefaulttimeout(30)
    for feed_info in RSS_FEEDS:
        print(f"  [수집] {feed_info['label']} ...")
        try:
            feed = feedparser.parse(feed_info["url"])
            count = 0
            for entry in feed.entries:
                if count >= feed_info.get("max", MAX_ARTICLES_PER_FEED):
                    break
                url = entry.get("link", "")
                if not url or url in seen_urls:
                    continue

                # 발행 매체 추출 — Google News RSS는 <source>로 매체명·도메인을 제공한다.
                # 전문 매체 RSS(RetailDive 등)에는 없으므로 빈 값이면 차단하지 않는다.
                src = entry.get("source") or {}
                pub_name = (src.get("title") or "").strip()
                pub_host = ""
                if src.get("href"):
                    try:
                        pub_host = urlparse(src["href"]).netloc.lower()
                    except Exception:
                        pub_host = ""

                published = entry.get("published_parsed")
                if not published:
                    skipped_old += 1
                    continue
                pub_dt = datetime.datetime(*published[:6], tzinfo=datetime.timezone.utc)
                if pub_dt < cutoff:
                    skipped_old += 1
                    continue

                # 날짜 필터 뒤에 검사한다 — 어차피 제외될 오래된 글까지 로그에 남지 않도록.
                # count를 올리기 전에 제외하므로 그 자리는 정상 기사가 채운다.
                if _publisher_blocked(pub_name, pub_host):
                    blocked_pub.append((pub_name or pub_host, entry.get("title", "")))
                    continue
                if feed_info.get("trusted_only") and not _publisher_trusted(pub_host):
                    untrusted_pub.append((feed_info["label"], pub_host or pub_name, entry.get("title", "")))
                    continue

                seen_urls.add(url)
                articles.append({
                    "title":       entry.get("title", "(제목 없음)"),
                    "excerpt":     _rss_excerpt(entry, feed_info["url"]),
                    "title_ko":    "",
                    "url":         url,
                    "source":      feed_info["label"],
                    "publisher":   pub_name,
                    "region":      feed_info["region"],
                    "subcategory": "기타",
                    "summary":     "",
                    "insight":     "",
                })
                count += 1
        except Exception as e:
            print(f"  [오류] {feed_info['label']} 피드 실패: {e}")

    if blocked_pub:
        print(f"  광고 매체 {len(blocked_pub)}개 제외")
        for name, title in blocked_pub:
            print(f"    - {name}: {title[:60]}")

    if untrusted_pub:
        print(f"  신뢰 매체 외 제외 {len(untrusted_pub)}개")
        for label, host, title in untrusted_pub:
            print(f"    - [{label}] {host}: {title[:60]}")

    print(f"  총 {len(articles)}개 기사 수집 (4일 초과 {skipped_old}개 제외)")
    return articles


# ── Claude 요약 + 분류 ────────────────────────────────────────────────────────
def fill_page_excerpts(articles: list[dict]) -> None:
    """RSS 발췌가 없는 기사(구글 뉴스)는 원래 기사 페이지의 요약문을 가져와 채운다.

    고른 기사(최대 22개 + 빈자리 채우기분)에만 한다. 구글 주소 변환이 막히거나(429)
    페이지를 못 읽으면 지금처럼 제목만으로 요약한다.
    """
    targets = [a for a in articles if not a.get("excerpt")]
    if not targets:
        return
    filled = 0
    for a in targets:
        real = google_news.resolve_url(a["url"])
        if real == a["url"] and "news.google.com" in real:
            continue
        text = google_news.fetch_page_description(real, a["title"])
        if text:
            if len(text) > EXCERPT_MAX_CHARS:
                text = text[:EXCERPT_MAX_CHARS] + "…"
            a["excerpt"] = text
            filled += 1
    print(f"  [본문] 기사 페이지 요약문 {filled}/{len(targets)}개 확보")


def summarize_articles(articles: list[dict]) -> list[dict]:
    if not CLAUDE_API_KEY:
        raise ValueError("CLAUDE_API_KEY 없음")
    client = anthropic.Anthropic(api_key=CLAUDE_API_KEY, timeout=600.0)  # Sonnet+thinking, 22개 요약은 2분을 넘을 수 있다
    fill_page_excerpts(articles)

    titles_block = "\n".join(
        f"[{i+1}] ({a['region']} / {a['source']}) {a['title']}"
        + (f"\n    본문 발췌: {a['excerpt']}" if a.get("excerpt") else "")
        for i, a in enumerate(articles)
    )
    # 날짜를 안 주면 원문에 연도가 없는 기사("this holiday")에 Haiku가 학습 시점 연도를 붙인다
    # (2026-11-30: "2024년 홀리데이 쇼핑 트렌드", "2024년 블랙프라이데이").
    kst = datetime.timezone(datetime.timedelta(hours=9))
    today_str = datetime.datetime.now(kst).strftime("%Y년 %m월 %d일")

    prompt = f"""당신은 이커머스/유통 업계 전문 분석가입니다. '커머스의 모든 것'을 다루는 브런치 칼럼니스트처럼 깊이 있는 시각으로 작성하세요.
아래 기사 목록의 각 기사에 대해 다음을 작성하세요.

[포함 기준 — 이런 기사를 우선 다루세요]
국내: 쿠팡·네이버쇼핑·컬리·G마켓·11번가·무신사·올리브영·이마트·홈플러스·롯데마트·코스트코 관련 (우선순위),
      배달의민족·29CM·당근마켓 등 버티컬 플랫폼은 시장 판도 변화·대형 투자·규제 이슈 등 파급력 있는 뉴스만 선별,
      이커머스 전략/실적/투자, AI커머스, 라이브커머스, 패션/뷰티 플랫폼, 물류/배송 혁신, 브랜드 유통 전략
글로벌: Amazon·Walmart·Target·Costco·eBay·Temu·Shein·TikTok Shop·AliExpress·Zara·Nike·Adidas·
        Kroger·Instacart·Shopee·JD.com·Mercado Libre 관련,
        대형 유통사 전략/실적, AI커머스 혁신, 글로벌 물류/공급망, D2C 브랜드 성장, 커머스에 영향 큰 관세/규제

[제외 기준 — 아래에 해당하면 시사점(👉) 자리에 정확히 "SKIP" 한 단어만 쓰세요]
- 단순 인사 발령·임원 교체 뉴스
- 주가·재무 단순 수치만 나열하는 보도
- 커머스/유통과 무관한 일반 사회/정치 뉴스
제외 사유를 문장으로 설명하지 마세요. 시사점은 "👉 SKIP" 한 줄이면 됩니다.

[소카테고리 분류]
* 국내(🇰🇷): 플랫폼 / 배송/물류 / 마케팅 / 유한킴벌리 경쟁사 / 기타
  - 플랫폼: 쿠팡·네이버·컬리·G마켓·11번가·무신사·올리브영·이마트·홈플러스·롯데마트·코스트코
  - 유한킴벌리 경쟁사: 화장지·생리대·기저귀·물티슈·유아스킨케어 카테고리
* 글로벌(🌎): 플랫폼 / 배송/물류 / 마케팅 / 기타

[요약 스타일 — 중요]
사실 중심으로 간결하게 2~3문장. 모든 문장은 "~합니다", "~입니다", "~전망됩니다" 등 격식체(합쇼체)로 끝낼 것.
숫자가 있으면 구체적으로 명시 (예: MAU 109만 명 감소, 점유율 7%p 하락).
단순 사실 나열이 아닌, 업계 맥락과 의미를 담은 전문 분석가 시각으로 작성할 것.

목표 톤 예시 (이 수준을 맞춰줘):
"대형마트 새벽배송 규제가 풀리면서 쿠팡 중심의 시장 구도가 흔들릴 가능성이 커지고 있습니다."
"홈플러스 폐점이 이어지면서 해당 상권의 유통 공백이 빠르게 확대되는 양상입니다."

절대 금지 표현:
- "~어요", "~거든요", "~겠어요", "~잖아요" — 캐주얼체 전면 금지
- "~할 것으로 보인다", "~예상된다", "~가 필요하다" — 보고서 말투

[시사점 스타일 — 중요]
전문 분석가 관점의 비즈니스 파장 분석 1~2문장. "왜 이게 중요한가"와 "어떤 기업·채널·전략에 어떤 영향을 미치는가"를 구체적으로 서술.
수치·경쟁사명·채널명 등 실제 맥락을 활용해 실무적 파장을 설명할 것.

목표 톤 예시:
"이 움직임은 올리브영 중심의 오프라인 뷰티 유통 구조에 온라인 플랫폼 경쟁을 추가하며 채널 다변화를 가속합니다."
"홈플러스 폐점이 가속화되면서 해당 상권 내 입점 브랜드의 오프라인 접점이 줄어드는 만큼, 대형마트 의존도가 높은 카테고리일수록 쿠팡·이마트몰로의 채널 재편 압박이 커집니다."

절대 금지 표현 (이것으로 시사점 끝내기 금지):
"~가 필요한 시점입니다", "~에 주목할 필요가 있습니다", "~을 검토할 시점입니다",
"~해야 합니다", "~해봐야 할 포인트예요", "~어요"

[공통 규칙]
- 제목: 한국어 기사는 원제목 그대로. 영문 기사는 아래 규칙으로 번역.
  [글로벌 기사 제목 번역 규칙]
  1. 직역이 아닌 한국 산업 뉴스 스타일로 번역합니다.
  2. 핵심 행동(확대, 인하, 폐점, 투자 등)을 중심으로 번역합니다.
  3. 불필요한 수식어는 제거합니다.
  4. 기업명은 그대로 유지합니다. (Amazon, Walmart, Target 등)
  5. 숫자나 규모는 반드시 유지합니다.
  6. 원제목이 질문이면 한국어 제목도 질문으로 씁니다. 단정문으로 바꾸지 마세요.
     예시: "Will 2027 be Torrid's year?" → "Torrid, 2027년 반등할까"
  7. 영어 문장 구조를 그대로 옮기지 말고 한국어 기사 제목처럼 자연스럽게 씁니다.
     업계 용어는 소리 나는 대로 옮기지 말고 통용 표기를 씁니다 (customer lifetime value → 고객 생애가치(LTV), multiyear → 다년간).
  예시: "Target reduces prices on 3K products" → "Target, 3,000개 상품 가격 인하로 고객 유치 전략 강화"
- 사실 범위: 요약 불렛에는 제목과 "본문 발췌"에 있는 사실만 씁니다. 발췌가 없는 기사는 제목에 있는 사실만 씁니다.
  원문에 없는 수치·원인·반응("업계 관심이 높아지고 있습니다" 등)을 지어내지 마세요. 쓸 사실이 하나뿐이면 불렛을 하나만 써도 됩니다.
  누가 무엇을 했는지(주어) 원문과 같게 옮깁니다.
- 출처 설명 금지: 요약·시사점에 "제목만 보면", "제목상", "제목은 ~ 제기합니다", "기사는", "본문에 따르면" 같은 말을 쓰지 마세요.
  독자는 원문 없이 이 문장만 읽습니다. 매체 이름을 밝히는 것은 괜찮습니다 ("~라고 Bloomberg가 보도했습니다").
- 쓸 사실이 하나뿐이면 불렛을 하나만 씁니다. 같은 사실을 다른 말로 되풀이하는 두 번째 불렛을 만들지 마세요. 예: "cyberattack that employed AI tools" → AI 도구를 쓴 쪽은 공격자입니다.
- 국내 비교: 해외 기사 시사점에 국내 기업을 넣는 것은 같은 사업 구조·같은 이슈로 직접 연결될 때만 합니다.
  연결이 약하면 해외 시장 안에서의 의미만 씁니다. 모든 기사에 "국내 플랫폼의 ○○ 압박이 커질 것" 식 문장을 붙이지 마세요.
  "쿠팡도 ○○하는 추세입니다"처럼 국내 기업의 현재 행동을 사실로 단정하지 마세요. 원문에 없는 내용입니다.
- 시사점은 해석이지만, 그 바탕이 되는 사실(기업의 업종·사업 분야·수치)은 원문에 있는 것만 씁니다.
- 오늘은 {today_str}입니다. 기사는 모두 최근 며칠 안에 나온 것입니다.
- 원문 제목에 없는 연도는 제목·요약·시사점에 쓰지 마세요. "this holiday", "this BFCM"처럼 연도 없이 쓴 기사는 연도 없이 "올해 홀리데이 시즌", "이번 블랙프라이데이"로 옮깁니다.
- 이모지, **, ### 등 특수기호 사용 금지
- 모든 출력은 한국어로 작성

형식 (반드시 준수):
[번호]
제목: (한국어 제목)
소카테고리: (소카테고리명)
요약:
- (핵심 1)
- (핵심 2)
👉 (액션 힌트 포함 1~2문장)

기사 목록:
{titles_block}

각 [번호] 블록을 순서대로 작성하세요."""

    print("  [요약] Claude API 호출 중...")
    response = client.messages.create(
        model=CLAUDE_MODEL,
        max_tokens=16000,  # 최신 모델은 thinking도 이 한도 안에서 쓴다
        messages=[{"role": "user", "content": prompt}],
    )
    if not response.content:
        print("  [경고] Claude 응답이 비어있음 — 요약 건너뜀")
        return articles
    raw = _response_text(response)

    blocks = re.split(r"\[(\d+)\]", raw)
    for i in range(1, len(blocks), 2):
        idx = int(blocks[i]) - 1
        if idx < 0 or idx >= len(articles):
            continue
        text = blocks[i + 1].strip() if i + 1 < len(blocks) else ""

        title_m = re.search(r"제목:\s*(.+)", text)
        articles[idx]["title_ko"] = title_m.group(1).strip() if title_m else articles[idx]["title"]

        subcat_m = re.search(r"소카테고리:\s*(.+)", text)
        if subcat_m:
            articles[idx]["subcategory"] = subcat_m.group(1).strip()

        sum_m = re.search(r"요약:\s*([\s\S]+?)(?=\n👉|\n시사점:|$)", text)
        if sum_m:
            raw = sum_m.group(1).strip()
            bullet_lines = [l for l in raw.splitlines() if re.match(r'^\s*[-•]', l)]
            articles[idx]["summary"] = "\n".join(bullet_lines) if bullet_lines else raw
        else:
            fallback = re.sub(r"(제목|소카테고리|시사점):.+\n?|👉.+\n?", "", text).strip()
            articles[idx]["summary"] = fallback

        ins_m = re.search(r"(?:시사점:|👉)\s*([\s\S]+?)(?=\n\[|\Z)", text)
        if ins_m:
            articles[idx]["insight"] = ins_m.group(1).strip()

    return articles


# ── Claude 자체 판정 제외 ────────────────────────────────────────────────────
def _particle_free_pattern(keyword: str) -> re.Pattern:
    """키워드의 어절 끝 조사(은/는/이/가)를 아무 조사나 받도록 풀어준 정규식.

    Claude는 같은 판정을 '파급력은 제한적' / '파급력이 제한적'처럼 조사만 바꿔 쓴다.
    글자 그대로 비교하면 조사 한 글자 차이로 필터를 통과한다 (2026-09-14 5건 사례).
    """
    parts = []
    for word in keyword.split():
        if len(word) > 1 and word[-1] in "은는이가":
            parts.append(re.escape(word[:-1]) + "[은는이가]")
        else:
            parts.append(re.escape(word))
    return re.compile(r"\s*".join(parts))

# 키워드 목록은 글자 그대로 비교라 Claude가 표현을 조금만 바꿔도 통과한다.
# 2026-10-07: "제외 기준에 해당하여 상세 분석 대상 제외 처리합니다" 5건이 그대로 발송됐다.
# 4월 이후 리포트에서 "제외"가 든 시사점은 전부 이런 판정 문구였지만, "제외" 한 단어로
# 거르면 "규제 대상에서 제외", "쿠팡을 제외한" 같은 정상 기사를 잡는다. 판정 문구 형태만 본다.
# 프롬프트가 제외 기사의 시사점을 "SKIP"으로 쓰게 한다 (2026-10-07~). 아래 문구 패턴은
# Claude가 지시를 어기고 사유를 문장으로 쓸 때를 위한 예비 장치다.
_SELF_EXCLUDE_PATTERNS = [
    r"^\s*\[?\s*SKIP\b",
    r"제외\s*(기준|처리|범위|범주)",                  # 제외 기준에 해당 / 제외 처리합니다 / 제외 범위입니다
    r"제외\s*대상(입니다|이다|에\s*해당)",              # 제외 대상입니다 / 제외 대상에 해당하나
    r"분석\S{0,2}\s*(대상|우선순위)\S{0,3}\s*제외",     # 분석 대상 제외 / 분석의 우선순위에서 제외
    r"뉴스\s*대상\S{0,3}\s*제외",                       # 주요 뉴스 대상에서 제외됩니다
    r"^\s*[\[(]?\s*(대상\s*)?제외",                     # "[제외 - 단순 인사]" / "대상 제외"로 시작
]
_SELF_EXCLUDE_RES = [_particle_free_pattern(kw) for kw in SELF_EXCLUDE_KEYWORDS] + [
    re.compile(p) for p in _SELF_EXCLUDE_PATTERNS
]

def is_self_excluded(article: dict) -> bool:
    """Claude가 이 기사를 제외 판정했는지. kakao_notify도 5선을 고를 때 쓴다."""
    fields = (
        article.get("insight", "") + " " + article.get("title_ko", "")
        + " " + article.get("summary", "")
    )
    return any(r.search(fields) for r in _SELF_EXCLUDE_RES)


def filter_self_excluded(articles: list[dict]) -> list[dict]:
    """insight 또는 title_ko에 제외 판정 키워드가 포함된 기사를 제거한다."""
    kept, skipped = [], []
    for a in articles:
        if is_self_excluded(a):
            skipped.append(a)
        else:
            kept.append(a)
    print(f"  자체 판정 제외 {len(skipped)}개")
    # 제목을 남겨야 SKIP이 너무 엄격하게 걸리는지 Actions 로그에서 점검할 수 있다.
    for a in skipped:
        print(f"    - [{a['source']}] {a['title'][:60]}")
    return kept


# ── 번역 후 2차 인사 기사 필터 ───────────────────────────────────────────────
_HR_POST_PATTERNS = [
    r"최고.{0,8}책임자.{0,10}(임명|영입|선임)",
    r"(임명|영입|선임).{0,15}최고.{0,8}책임자",
    r"경력자를.{0,10}(임명|영입)",
    r"전\s*임원.{0,5}(영입|선임|임명)",
    r"(CEO|CFO|COO|CTO|CMO|CGO).{0,15}(교체|임명|영입|선임)",
    r"(교체|임명|영입|선임).{0,15}(CEO|CFO|COO|CTO|CMO|CGO)",
    r"임원.{0,10}인사",
    r"인사.{0,5}단행",
]
_HR_POST_RE = re.compile("|".join(_HR_POST_PATTERNS), re.IGNORECASE)

def filter_translated_hr(articles: list[dict]) -> list[dict]:
    """Claude 번역 후 한국어 제목(title_ko)에서 인사 기사를 2차 필터링."""
    kept, skipped = [], 0
    for a in articles:
        title_ko = a.get("title_ko") or a["title"]
        if _HR_POST_RE.search(title_ko):
            skipped += 1
        else:
            kept.append(a)
    if skipped:
        print(f"  번역 후 인사 기사 {skipped}개 2차 제거 → {len(kept)}개 유지")
    return kept


# ── 핵심 트렌드 도출 ─────────────────────────────────────────────────────────
def generate_insights(articles: list[dict]) -> list[str]:
    if not CLAUDE_API_KEY:
        return []
    client = anthropic.Anthropic(api_key=CLAUDE_API_KEY, timeout=600.0)  # Sonnet+thinking, 22개 요약은 2분을 넘을 수 있다

    # 제목만 넘기면 Haiku가 기사에 없는 내용을 지어낸다 (2026-11-16: 국내 매장을
    # 해외 진출 사례로, 없는 "명품" 카테고리 추가). 요약 불렛을 같이 넘긴다.
    # 시사점(insight)은 Claude 자신의 해석이라 사실 근거로 쓰지 않으려고 뺀다.
    def _article_block(i: int, a: dict) -> str:
        head = f"[{i+1}] ({a['region']} / {a['subcategory']}) {a.get('title_ko') or a['title']}"
        summary = (a.get("summary") or "").strip()
        return f"{head}\n{summary}" if summary else head

    titles_block = "\n\n".join(_article_block(i, a) for i, a in enumerate(articles))

    prompt = f"""[역할]
당신은 이커머스·리테일 산업을 분석하는 시장 애널리스트입니다.
뉴스를 단순 요약하지 않고 "산업 구조 변화" 관점에서 핵심 트렌드를 도출합니다.

[목표]
여러 뉴스 기사들을 분석해
"오늘의 핵심 트렌드"를 1~5개 도출합니다.

각 트렌드는 산업 변화 또는 전략 방향을 의미합니다.
여러 뉴스에서 공통으로 나타나는 변화도 되고, 기사 하나라도 업계 파급력이 큰 사건이면 트렌드로 씁니다.
근거가 확실한 트렌드만 쓰고, 개수를 억지로 채우지 않습니다.
3개가 안 되면 1~2개만 씁니다. 트렌드 도출이 어렵다는 설명·사유·권고사항은 절대 쓰지 않습니다.
응답은 반드시 ▶ 로 시작하는 트렌드 블록만으로 구성합니다.

[작성 규칙]

1. 기사 내용을 나열하지 말고 산업 변화 중심으로 정리합니다.
2. 하나의 트렌드는 2~3문장으로 작성합니다.
3. 첫 문장은 "시장 구조 변화"를 설명합니다.
4. 두 번째 문장은 그 변화의 산업적 의미를 설명합니다.
5. 필요하면 세 번째 문장에서 경쟁 구도 또는 확산 가능성을 설명합니다.
6. 근거 기사가 하나뿐이면 업계 전체의 흐름처럼 일반화하지 말고, 그 기업·사건이 업계에 주는 의미로 씁니다.
7. 불필요한 배경 설명은 제거합니다.
8. 트렌드 제목 끝에 (근거: [기사번호]) 또는 (근거: [기사번호, 기사번호]) 형식으로 근거 기사 번호를 반드시 표시하세요.
9. 트렌드 제목의 범위는 근거 기사의 지역(괄호 안 국내/글로벌 표시)과 맞춥니다.
    근거가 모두 국내 기사면 "국내", 국내와 글로벌이 섞이면 "국내외"로 씁니다.
    이 범위는 문장 속 단어로 녹여 쓰고, 제목 끝에 "(국내)" 같은 괄호 표시를 붙이지 않습니다.
    쿠팡·네이버·컬리·무신사 같은 국내 기업을 "글로벌 플랫폼"이라고 부르지 않습니다.
    해외 팝업·수출처럼 국내 기업의 해외 진출은 "해외 진출"로 쓰고 "글로벌 플랫폼"으로 부풀리지 않습니다.
10. 본문 사례는 제목의 범위와 맞아야 합니다. 제목이 "국내외"나 "글로벌"이면 본문에 해외 기업 사례도 넣습니다.
11. 각 기사 아래 요약에 있는 사실만 근거로 씁니다. 요약에 없는 기업·카테고리·수치·지역을 덧붙이지 않습니다.

[문장 스타일]

- 모든 문장은 "~합니다 / ~입니다 / ~확대되고 있습니다 / ~나타나고 있습니다" 형태로 끝냅니다.
- "~보인다 / 예상된다 / 필요하다" 사용 금지
- 기사 재서술 금지
- 산업 구조 변화 중심 작성

[좋은 예시]

▶ 패션·이커머스 플랫폼의 뷰티 카테고리 진입이 본격화되고 있습니다.

무신사와 컬리가 뷰티 PB와 직매입 모델을 확대하면서 올리브영 중심의 오프라인 뷰티 유통 구조에 온라인 플랫폼 경쟁이 추가되고 있습니다.
플랫폼이 단순 중개를 넘어 상품 기획과 유통까지 통합하는 구조로 전환되며 뷰티 채널 다변화가 가속화되고 있습니다.

▶ 이커머스 물류 비용 구조 재조정 압력이 커지고 있습니다.

쿠팡과 배송 파트너사 간 단가 협상이 재개되면서 유가·인건비 상승에 따른 배송 단가 인상 요구와 플랫폼의 원가 절감 전략이 충돌하고 있습니다.
빠른 배송 경쟁이 심화된 가운데 물류 비용 구조의 지속 가능성에 대한 업계 재조정 움직임이 확대되는 양상입니다.

[형식] (반드시 준수)

▶ 트렌드 제목 (첫 문장이 곧 제목 — 산업 변화를 한 문장으로)

내용 2~3문장

▶ 트렌드 제목

내용 2~3문장

기사 목록:
{titles_block}"""

    # 2회까지 시도한다. ▶ 형식 트렌드가 끝내 없으면 빈 목록을 돌려준다.
    # Claude의 원문(거절 사유·권고사항 등)을 트렌드 자리에 그대로 넣으면 안 된다
    # — 2026-09-25 "트렌드를 도출하기 어렵습니다" 설명문이 1번 트렌드로 발송된 사례.
    for attempt in range(1, 3):
        print(f"  [인사이트] 핵심 트렌드 도출 중... ({attempt}/2)")
        response = client.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=16000,  # 최신 모델은 thinking도 이 한도 안에서 쓴다
            messages=[{"role": "user", "content": prompt}],
        )
        raw = _response_text(response).strip()
        trends = _parse_trends(raw)
        if trends:
            return trends
        print("  [경고] ▶ 형식 트렌드 없음")
    print("  [경고] 트렌드 도출 실패 — 트렌드 섹션 없이 발송")
    return []


# 트렌드 블록 안에 이런 문구가 있으면 트렌드가 아니라 거절·해명문이다.
_TREND_REFUSAL_RE = re.compile(r"도출하기\s*어렵|도출\s*불가|트렌드화할\s*수\s*없|권고\s*사항")

def _parse_trends(raw: str) -> list[str]:
    """Claude 응답에서 ▶ 트렌드 블록만 뽑는다. 없으면 빈 목록."""
    # 🔑 헤더 제거 후 ▶ 블록 파싱 (제목 + 내용 다중행)
    raw_clean = re.sub(r"🔑[^\n]*\n+", "", raw).strip()
    trends = re.findall(r"(▶\s*.+?)(?=\n\s*▶|\Z)", raw_clean, re.DOTALL)
    trends = [t.strip() for t in trends if t.strip()]
    # 근거 태그 및 trailing --- 제거 (근거:, 근bzw: 등 변형 포함)
    cleaned = [re.sub(r"\s*\(근[^)]*\)", "", t).strip() for t in trends[:5]]
    # 지역 범위 꼬리표 "(국내)" "(국내외)" "(글로벌)" 제거 — 범위 규칙을 곧이곧대로 따라 붙인다
    cleaned = [re.sub(r"\s*\((?:국내외|국내|글로벌|해외)\)", "", t).strip() for t in cleaned]
    cleaned = [re.sub(r"\s*---.*$", "", t, flags=re.DOTALL).strip() for t in cleaned]
    cleaned = [t for t in cleaned if t.lstrip("▶").strip() and not _TREND_REFUSAL_RE.search(t)]
    return [_strip_md(t) for t in cleaned]


# ── 그룹화 헬퍼 ──────────────────────────────────────────────────────────────
def _group_articles(articles: list[dict]):
    grouped = defaultdict(lambda: defaultdict(list))
    for a in articles:
        grouped[a["region"]][a["subcategory"]].append(a)
    return grouped


# ── 파일 저장 ────────────────────────────────────────────────────────────────
def save_to_file(articles: list[dict], date_str: str, insights: list[str]) -> str:
    os.makedirs(TRENDS_DIR, exist_ok=True)
    filepath = os.path.join(TRENDS_DIR, f"trend_{date_str}.txt")

    lines = [
        f"커머스 뉴스 트렌드 | {date_str}",
        "---",
        "",
    ]
    if insights:
        lines += ["🔑 오늘의 핵심 트렌드", ""]
        for trend in insights:
            lines.append(_strip_md(trend))
        lines.append("")

    grouped = _group_articles(articles)
    article_num = 1

    for region in REGIONS:
        if region not in grouped:
            continue
        lines += ["---", region, "---", ""]
        subcats = KR_SUBCATS if region == REGION_KR else GL_SUBCATS
        subcat_groups = grouped[region]
        ordered = [s for s in subcats if s in subcat_groups]
        extra   = [s for s in subcat_groups if s not in subcats]

        for subcat in ordered + extra:
            lines += [f"[ {subcat} ]", ""]
            for a in subcat_groups[subcat]:
                display_title = _strip_md(a.get("title_ko") or a["title"])
                lines += [f"{circle_num(article_num)} {display_title}",
                          f"   출처: {a['source']}", ""]
                for line in a["summary"].splitlines():
                    if line.strip():
                        lines.append(f"   {_strip_md(line.strip())}")
                if a.get("insight"):
                    lines += ["", f"   👉 {_strip_md(a['insight'])}"]
                lines += ["", f"   원문: {a['url']}", "---", ""]
                article_num += 1

    lines.append(f"생성: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")

    with open(filepath, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

    print(f"  [저장] {filepath}")
    return filepath


# ── Notion 헬퍼 ──────────────────────────────────────────────────────────────
def _make_rich_text(text: str) -> list[dict]:
    return [{"type": "text", "text": {"content": text[:2000]}}]

def _make_paragraph(text: str) -> dict:
    return {"object": "block", "type": "paragraph",
            "paragraph": {"rich_text": _make_rich_text(text)}}

def _make_divider() -> dict:
    return {"object": "block", "type": "divider", "divider": {}}

def _make_heading(text: str, level: int = 3) -> dict:
    h = f"heading_{level}"
    return {"object": "block", "type": h, h: {"rich_text": _make_rich_text(text)}}

def _make_callout(text: str, emoji: str = "💡") -> dict:
    return {"object": "block", "type": "callout",
            "callout": {"rich_text": _make_rich_text(text),
                        "icon": {"type": "emoji", "emoji": emoji},
                        "color": "yellow_background"}}

def _make_bold_paragraph(text: str) -> dict:
    return {"object": "block", "type": "paragraph",
            "paragraph": {"rich_text": [{"type": "text",
                                          "text": {"content": text[:2000]},
                                          "annotations": {"bold": True}}]}}

def _make_link_paragraph(text: str, url: str) -> dict:
    return {"object": "block", "type": "paragraph",
            "paragraph": {"rich_text": [{"type": "text",
                                          "text": {"content": text, "link": {"url": url}}}]}}


# ── Notion 업로드 ────────────────────────────────────────────────────────────
def upload_to_notion(articles: list[dict], date_str: str, insights: list[str]):
    if not NOTION_API_KEY:
        print("  [건너뜀] NOTION_API_KEY 없음")
        return

    notion = Client(auth=NOTION_API_KEY)
    blocks: list[dict] = [
        _make_heading(f"커머스 뉴스 트렌드 — {date_str}", level=2),
        _make_divider(),
    ]

    if insights:
        blocks.append(_make_heading("🔑 오늘의 핵심 트렌드", level=2))
        for trend in insights:
            blocks.append(_make_callout(_strip_md(trend)))
        blocks.append(_make_divider())

    grouped = _group_articles(articles)
    article_num = 1

    for region in REGIONS:
        if region not in grouped:
            continue
        blocks.append(_make_heading(region, level=2))
        subcats = KR_SUBCATS if region == REGION_KR else GL_SUBCATS
        subcat_groups = grouped[region]
        ordered = [s for s in subcats if s in subcat_groups]
        extra   = [s for s in subcat_groups if s not in subcats]

        for subcat in ordered + extra:
            blocks.append(_make_heading(f"[ {subcat} ]", level=3))
            for a in subcat_groups[subcat]:
                display_title = _strip_md(a.get("title_ko") or a["title"])
                blocks.append(_make_bold_paragraph(f"{circle_num(article_num)} {display_title}"))
                blocks.append(_make_paragraph(f"출처: {a['source']}"))
                for line in a["summary"].splitlines():
                    if line.strip():
                        blocks.append(_make_paragraph(_strip_md(line.strip())))
                if a.get("insight"):
                    blocks.append(_make_paragraph(f"👉 {_strip_md(a['insight'])}"))
                blocks.append(_make_link_paragraph("원문 보기", a["url"]))
                blocks.append(_make_divider())
                article_num += 1

    if NOTION_DATABASE_ID:
        print("  [Notion] Database에 새 페이지 생성 중...")
        chunk_size = 95
        page = notion.pages.create(
            parent={"database_id": NOTION_DATABASE_ID},
            properties={"Name": {"title": _make_rich_text(f"커머스 뉴스 트렌드 {date_str}")}},
            children=blocks[:chunk_size],
        )
        for start in range(chunk_size, len(blocks), chunk_size):
            notion.blocks.children.append(page["id"], children=blocks[start:start + chunk_size])
        print(f"  [Notion] 완료 → {page['url']}")
        return

    if NOTION_PAGE_ID:
        print("  [Notion] 기존 페이지에 블록 추가 중...")
        chunk_size = 95
        for start in range(0, len(blocks), chunk_size):
            notion.blocks.children.append(NOTION_PAGE_ID, children=blocks[start:start + chunk_size])
        print("  [Notion] 완료")
        return

    print("  [건너뜀] NOTION_DATABASE_ID 또는 NOTION_PAGE_ID를 설정하세요.")


def _safe_url(url: str) -> str:
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https", "mailto"):
            return "#"
    except Exception:
        return "#"
    return url.replace('"', "%22").replace("'", "%27")


# ── 이메일 HTML 헬퍼 ─────────────────────────────────────────────────────────
def _esc(t: str) -> str:
    return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

_HTML_S = "Georgia,'Times New Roman',Times,'Apple SD Gothic Neo','Malgun Gothic',sans-serif"
_HTML_A = "Arial,Helvetica,sans-serif"

_TAG_COLORS: dict[str, tuple[str, str]] = {
    "플랫폼":            ("#EBF4FF", "#1A6BB5"),
    "배송/물류":         ("#FEF3E2", "#A06010"),
    "마케팅":            ("#FFEDEC", "#B83030"),
    "유한킴벌리 경쟁사": ("#F5EDF8", "#7B3FA0"),
    "기타":              ("#F3F4F6", "#6B7280"),
}

_COLOR_GOLD     = "#C8B870"
_COLOR_DARK     = "#0C0C0C"
_COLOR_DARK_ALT = "#1A1A1A"
_COLOR_BG       = "#EDEAE2"
_COLOR_FOOTER   = "#F8F6F0"


def _make_tags(source: str, subcat: str) -> str:
    bg, fg = _TAG_COLORS.get(subcat, ("#F3F4F6", "#6B7280"))
    return (
        f"<table role=\"presentation\" cellpadding=\"0\" cellspacing=\"0\" style=\"margin-bottom:6px;\"><tr>"
        f"<td style=\"background-color:{bg};padding:2px 8px;font-family:{_HTML_A};font-size:12px;"
        f"color:{fg};font-weight:bold;letter-spacing:0.04em;\">{_esc(subcat)}</td>"
        f"<td width=\"6\"></td>"
        f"<td style=\"background-color:#F3F4F6;padding:2px 8px;font-family:{_HTML_A};font-size:12px;"
        f"color:#6B7280;font-weight:bold;letter-spacing:0.04em;\">{_esc(source)}</td>"
        f"</tr></table>"
    )


def _build_highlights_html(insights: list[str]) -> str:
    html = ""
    for i, t in enumerate(insights):
        lines = [l for l in _strip_md(t).splitlines() if l.strip()]
        if not lines:
            continue
        num_str      = str(i + 1)
        num_color    = "#D4C090" if i == 0 else "#DDDDDD"
        title_color  = "#111111" if i == 0 else "#888888"
        title_weight = "bold"    if i == 0 else "normal"
        body_color   = "#555555" if i == 0 else "#888888"
        title_line   = _esc(lines[0].lstrip("▶").strip())
        body_text    = " ".join(_esc(l) for l in lines[1:])
        body_part    = (
            f"<tr><td style=\"font-family:{_HTML_A};font-size:14px;color:{body_color};"
            f"line-height:1.6;padding-top:3px;\">{body_text}</td></tr>"
            if body_text else ""
        )
        html += (
            f"<table role=\"presentation\" width=\"100%\" cellpadding=\"0\" cellspacing=\"0\">"
            f"<tr><td style=\"padding:0 24px 12px 24px;\">"
            f"<table role=\"presentation\" width=\"100%\" cellpadding=\"0\" cellspacing=\"0\"><tr>"
            f"<td width=\"30\" style=\"vertical-align:top;padding-right:10px;\">"
            f"<span style=\"font-family:{_HTML_S};font-size:28px;font-weight:bold;"
            f"color:{num_color};line-height:1;\">{num_str}</span>"
            f"</td>"
            f"<td style=\"vertical-align:top;\">"
            f"<table role=\"presentation\" width=\"100%\" cellpadding=\"0\" cellspacing=\"0\">"
            f"<tr><td style=\"font-family:{_HTML_S};font-size:16px;font-weight:{title_weight};"
            f"color:{title_color};line-height:1.5;\">{title_line}</td></tr>"
            f"{body_part}"
            f"</table>"
            f"</td></tr></table>"
            f"</td></tr></table>"
        )
    return html


def _build_sections_html(grouped: dict) -> str:
    html = ""
    article_num = 1

    for region in REGIONS:
        if region not in grouped:
            continue
        subcats = KR_SUBCATS if region == REGION_KR else GL_SUBCATS
        subcat_groups = grouped[region]
        ordered = [s for s in subcats if s in subcat_groups]
        extra   = [s for s in subcat_groups if s not in subcats]
        flat    = [(s, a) for s in ordered + extra for a in subcat_groups[s]]
        region_count = len(flat)

        # Section header — minimal with extending rule line
        html += (
            f"<tr><td style=\"padding:18px 24px 6px 24px;\">"
            f"<table role=\"presentation\" width=\"100%\" cellpadding=\"0\" cellspacing=\"0\"><tr>"
            f"<td style=\"font-family:{_HTML_A};font-size:13px;font-weight:bold;color:#111111;"
            f"text-transform:uppercase;letter-spacing:0.1em;white-space:nowrap;padding-right:10px;\">{_esc(region)}</td>"
            f"<td style=\"border-bottom:1px solid #E0E0E0;\">&nbsp;</td>"
            f"<td style=\"font-family:{_HTML_A};font-size:12px;color:#CCCCCC;"
            f"white-space:nowrap;padding-left:10px;\">{region_count}건</td>"
            f"</tr></table>"
            f"</td></tr>"
        )

        articles_html = ""
        for idx, (subcat, a) in enumerate(flat):
            is_last = (idx == len(flat) - 1)
            border  = "" if is_last else "border-bottom:1px solid #F4F4F4;"
            display_title = _esc(_strip_md(a.get("title_ko") or a["title"]))
            num_str = f"{article_num:02d}"

            bullets_rows = ""
            for line in a["summary"].splitlines():
                line = line.strip()
                if not line:
                    continue
                content = line[2:] if line.startswith("- ") else line
                bullets_rows += (
                    f"<tr><td style=\"font-family:{_HTML_A};font-size:15px;"
                    f"color:#444444;line-height:1.7;padding:1px 0;\">"
                    f"· {_esc(_strip_md(content))}</td></tr>"
                )

            insight_html = ""
            if a.get("insight", "").strip():
                insight_html = (
                    f"<p style=\"margin:7px 0 0;padding-top:7px;"
                    f"border-top:1px solid #F0F0F0;"
                    f"font-family:{_HTML_A};font-size:15px;color:#333333;"
                    f"line-height:1.5;font-style:italic;\">"
                    f"{_esc(_strip_md(a['insight']))}</p>"
                )

            articles_html += (
                f"<table role=\"presentation\" width=\"100%\" cellpadding=\"0\" cellspacing=\"0\" style=\"{border}\">"
                f"<tr><td style=\"padding:14px 0;\">"
                f"<p style=\"margin:0 0 4px 0;font-family:{_HTML_A};font-size:12px;color:#AAAAAA;\">"
                f"{num_str}&nbsp;&nbsp;"
                f"<span style=\"border-bottom:1px dotted #CCCCCC;color:#AAAAAA;\">{_esc(subcat)}</span></p>"
                f"<p style=\"margin:0 0 6px 0;font-family:{_HTML_S};font-size:17px;"
                f"font-weight:bold;color:#111111;line-height:1.45;word-break:break-word;\">{display_title}</p>"
                f"<table role=\"presentation\" width=\"100%\" cellpadding=\"0\" cellspacing=\"0\">{bullets_rows}</table>"
                f"{insight_html}"
                f"<p style=\"margin:5px 0 0;\">"
                f"<a href=\"{_safe_url(a['url'])}\" style=\"font-family:{_HTML_A};font-size:13px;"
                f"color:#888888;text-decoration:none;display:inline-block;padding:4px 0;\">원문 보기 →</a></p>"
                f"</td></tr></table>"
            )
            article_num += 1

        html += f"<tr><td style=\"padding:0 24px 20px 24px;\">{articles_html}</td></tr>"

    return html


# ── 이메일 HTML ──────────────────────────────────────────────────────────────
def _build_html(articles: list[dict], date_str: str, insights: list[str]) -> str:
    highlights_html = _build_highlights_html(insights)
    sections_html   = _build_sections_html(_group_articles(articles))

    # Preheader: 첫 트렌드 첫 줄 (인박스 미리보기)
    preheader = ""
    if insights:
        first_lines = [l for l in _strip_md(insights[0]).splitlines() if l.strip()]
        if first_lines:
            preheader = _esc(first_lines[0].lstrip("▶").strip())
    preheader_html = (
        f"<div style=\"display:none;max-height:0;overflow:hidden;mso-hide:all;\">"
        f"{preheader}&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;"
        f"</div>"
        if preheader else ""
    )

    # 수신거부 링크 (URL이 설정된 경우만 표시)
    unsubscribe_html = (
        f"<tr><td align=\"center\" style=\"font-family:{_HTML_A};font-size:12px;color:#CCCCCC;"
        f"padding-top:4px;\">"
        f"<a href=\"{_safe_url(EMAIL_UNSUBSCRIBE_URL)}\" style=\"color:#CCCCCC;"
        f"text-decoration:underline;\">수신 거부</a></td></tr>"
        if EMAIL_UNSUBSCRIBE_URL else ""
    )

    # 트렌드가 없으면 highlight strip 전체 숨김
    highlight_strip_html = (
        f"""      <!-- HIGHLIGHT STRIP -->
      <tr><td style="background-color:#F9F7F2;padding:0;border-bottom:1px solid #E0DDD6;">
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>
          <td style="font-family:{_HTML_A};font-size:12px;letter-spacing:0.2em;color:#999999;text-transform:uppercase;font-weight:bold;padding:14px 24px 10px 24px;">오늘의 핵심 트렌드</td>
        </tr></table>
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td style="font-size:0;line-height:0;mso-line-height-rule:exactly;">
        {highlights_html}
        </td></tr></table>
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td style="height:6px;"></td></tr></table>
      </td></tr>"""
        if highlights_html else ""
    )

    return f"""<!DOCTYPE html>
<html lang="ko" xmlns:v="urn:schemas-microsoft-com:vml" xmlns:o="urn:schemas-microsoft-com:office:office">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta http-equiv="X-UA-Compatible" content="IE=edge">
<!--[if gte mso 9]>
<xml><o:OfficeDocumentSettings><o:AllowPNG/><o:PixelsPerInch>96</o:PixelsPerInch></o:OfficeDocumentSettings></xml>
<![endif]-->
<style type="text/css">
  body, table, td, p, a {{ -webkit-text-size-adjust:100%; -ms-text-size-adjust:100%; }}
  table, td {{ mso-table-lspace:0pt; mso-table-rspace:0pt; border-collapse:collapse; }}
  body {{ margin:0; padding:0; background-color:{_COLOR_BG}; }}
  @media only screen and (max-width:480px) {{
    .title-text {{ font-size:26px !important; }}
    .hdr-meta {{ padding-left:8px !important; }}
    .hdr-meta p {{ font-size:11px !important; }}
  }}
</style>
</head>
<body style="margin:0;padding:0;background-color:{_COLOR_BG};">
{preheader_html}
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background-color:{_COLOR_BG};">
  <tr><td align="center" style="padding:28px 16px;">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="width:100%;max-width:760px;background-color:#ffffff;">

      <!-- HEADER -->
      <tr><td style="background-color:#FFFFFF;padding:26px 24px 20px 24px;border-bottom:3px solid #111111;">
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>
          <td style="font-family:{_HTML_A};font-size:12px;letter-spacing:0.2em;color:#999999;text-transform:uppercase;font-weight:bold;">E-Commerce &middot; Retail &middot; Marketing</td>
        </tr></table>
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin-top:12px;"><tr>
          <td class="title-text" style="font-family:{_HTML_S};font-size:36px;font-weight:bold;color:#111111;line-height:1.05;letter-spacing:-0.02em;">Commerce Briefing</td>
          <td class="hdr-meta" align="right" valign="bottom" style="padding-left:16px;white-space:nowrap;">
            <p style="margin:0;font-family:{_HTML_A};font-size:12px;color:#888888;text-align:right;line-height:1.9;">{date_str}</p>
            <p style="margin:0;font-family:{_HTML_A};font-size:12px;color:#AAAAAA;text-align:right;">Mon &middot; Wed &middot; Fri</p>
            <p style="margin:0;font-family:{_HTML_A};font-size:12px;color:#AAAAAA;text-align:right;">AI-curated</p>
          </td>
        </tr></table>
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin-top:10px;border-top:1px solid #EEEEEE;"><tr>
          <td style="font-family:{_HTML_A};font-size:12px;color:#AAAAAA;letter-spacing:0.06em;padding-top:8px;">이커머스 &middot; 리테일 &middot; 마케팅 &nbsp;&middot;&nbsp; AI-curated</td>
        </tr></table>
      </td></tr>

{highlight_strip_html}

      <!-- SECTIONS -->
      {sections_html}

      <!-- FOOTER -->
      <tr><td style="background-color:#FFFFFF;padding:14px 24px;border-top:1px solid #F0F0F0;">
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0">
          <tr><td align="center" style="font-family:{_HTML_A};font-size:12px;color:#CCCCCC;line-height:1.7;letter-spacing:0.06em;">자동 생성 &nbsp;·&nbsp; {date_str} &nbsp;·&nbsp; 커머스 뉴스 아카이버</td></tr>
          {unsubscribe_html}
        </table>
      </td></tr>

    </table>
  </td></tr>
</table>
</body></html>"""


# ── 이메일 발송 ──────────────────────────────────────────────────────────────
def send_email(articles: list[dict], date_str: str, insights: list[str]):
    if not RESEND_API_KEY:
        print("  [건너뜀] RESEND_API_KEY 없음")
        return
    if not EMAIL_FROM or not EMAIL_TO:
        print("  [건너뜀] EMAIL_FROM 또는 EMAIL_TO 없음")
        return

    to_addr  = [e.strip() for e in EMAIL_TO.split(",") if e.strip()]
    bcc_addr = [e.strip() for e in EMAIL_BCC.split(",") if e.strip()]
    resend.api_key = RESEND_API_KEY
    html = _build_html(articles, date_str, insights)

    print(f"  [이메일] to {len(to_addr)}명 / bcc {len(bcc_addr)}명 발송 중...")
    params: resend.Emails.SendParams = {
        "from":     EMAIL_FROM,
        "to":       to_addr,
        "bcc":      bcc_addr,
        "reply_to": "jmyoonkr@gmail.com",
        "subject":  f"📦 커머스 브리핑 | {date_str}",
        "html":     html,
    }
    try:
        result = resend.Emails.send(params)
    except Exception as e:
        print(f"  [이메일] 발송 실패: {e}")
        sys.exit(1)
    if not result.get("id"):
        print(f"  [이메일] 발송 실패 — 응답에 id 없음: {result}")
        sys.exit(1)
    print(f"  [이메일] 완료 → id: {result.get('id', '-')}")


# ── 메인 ─────────────────────────────────────────────────────────────────────
REFILL_ROUNDS = 3  # SKIP으로 빈 자리를 다음 후보로 채우는 최대 횟수


def _summarize_and_filter(articles: list[dict]) -> list[dict]:
    articles = summarize_articles(articles)
    empty = sum(1 for a in articles if not a.get("summary"))
    if empty > len(articles) // 2:
        print(f"  [경고] 요약 파싱 실패 {empty}개 — 1회 재시도...")
        articles = summarize_articles(articles)
    articles = filter_self_excluded(articles)
    return filter_translated_hr(articles)


def main():
    KST =datetime.timezone(datetime.timedelta(hours=9))
    date_str = datetime.datetime.now(KST).strftime("%Y-%m-%d")
    mode_tag = "  [미리보기 모드]" if PREVIEW else ""
    print(f"\n▶ 커머스 뉴스 아카이빙 시작 [{date_str}]{mode_tag}\n")

    print("1/7  뉴스 수집")
    articles = fetch_articles()
    if not articles:
        print("수집된 기사가 없습니다. 종료합니다.")
        sys.exit(1)
    # 2026-10-26: Actions 서버에서 구글 뉴스 피드가 전부 0건이었는데 전문 매체 RSS만으로
    # 10개를 넘겨 해외판 뉴스레터가 그대로 나갔다. 국내 피드는 전부 구글 뉴스라서
    # 국내 0건은 기사가 없는 날이 아니라 수집 실패다. 발송하지 않고 실행을 실패로 끝낸다.
    if not any(a["region"] == REGION_KR for a in articles):
        print("\n[오류] 국내 기사가 0건입니다 — 구글 뉴스 수집 실패로 보고 발송하지 않습니다.")
        sys.exit(1)
    articles = deduplicate_within_session(articles)
    articles = filter_hr_articles(articles)
    articles = filter_ad_articles(articles)

    print("\n2/7  중복 필터링 (최근 3일 리포트 비교)")
    seen_urls, seen_titles = load_seen_records(days=3)
    articles = filter_duplicates(articles, seen_urls, seen_titles)

    if len(articles) < MIN_NEW_ARTICLES:
        print(f"\n발송 조건 미달 (새 뉴스 {len(articles)}개) — 종료합니다.")
        sys.exit(0)

    print("\n3/7  우선순위 정렬 및 최대 22개 제한")
    candidates = articles
    articles = prioritize_and_limit(candidates)

    print("\n4/7  Claude 요약 + 소카테고리 분류")
    tried = {a["url"] for a in articles}
    articles = _summarize_and_filter(articles)
    # SKIP으로 빠진 자리는 다음 순번 후보로 채운다. 전에는 22개를 고른 뒤 빠진 만큼 그대로
    # 발송해서, 새 기사가 60~80개 있어도 10/28·10/30 뉴스레터가 7개씩만 나갔다.
    for rnd in range(1, REFILL_ROUNDS + 1):
        short = KR_MAX + GL_MAX - len(articles)
        if short <= 0:
            break
        batch = prioritize_and_limit([a for a in candidates if a["url"] not in tried], taken=articles)
        if not batch:
            break
        print(f"  [보충 {rnd}회차] 빈자리 {short}개 → 후보 {len(batch)}개 추가 요약")
        tried |= {a["url"] for a in batch}
        articles += _summarize_and_filter(batch)
    print(f"  최종 {len(articles)}개")
    if len(articles) < MIN_NEW_ARTICLES:
        print(f"  [경고] 보충 후에도 {MIN_NEW_ARTICLES}개 미만 — 남은 후보가 없어 그대로 발송합니다.")

    print("\n5/7  핵심 트렌드 도출")
    insights = generate_insights(articles)

    print("\n6/7  파일 저장")
    filepath = save_to_file(articles, date_str, insights)

    if PREVIEW:
        print("\n" + "─" * 60)
        with open(filepath, encoding="utf-8") as f:
            print(f.read())
        print("─" * 60)
        html_path = filepath.replace(".txt", ".html")
        with open(html_path, "w", encoding="utf-8") as f:
            f.write(_build_html(articles, date_str, insights))
        print(f"\n  [HTML 미리보기] {html_path}")
        print("\n[미리보기 모드] Notion 업로드 및 이메일 발송 건너뜀.")
    else:
        print("\n7/7  Notion 업로드 + 이메일 발송")
        try:
            upload_to_notion(articles, date_str, insights)
        except Exception as e:
            print(f"  [오류] Notion 업로드 실패: {e}")
        try:
            send_email(articles, date_str, insights)
        except Exception as e:
            print(f"  [오류] 이메일 발송 실패: {e}")

    print(f"\n✓ 완료! → {filepath}\n")


if __name__ == "__main__":
    main()
