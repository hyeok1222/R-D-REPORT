import datetime as dt
import hashlib
import html
import json
import math
import os
import re
import time
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo
from google import genai

MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash")
DEFAULT_AUTO_KEYWORD = "물분야"

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "reports"
KW_PATH = ROOT / "keywords.json"

THEMES = [
    "기반 기술·연구 지형 스캔",
    "주요 기업·기관 상용화 동향",
    "성능 한계·구현 난제 점검",
    "표준화·규제·파트너십 분석",
    "로드맵 종합·R&D 적용 전략",
]

PROFILE = """[기준 기업·기술 프로필: ㈜에싸 (ESSA, www.essa.co.kr)]
주력 분야: 하수·분뇨·특수폐수 처리 설비 및 공정 고도화, 해외 현지화
공식 핵심 기술 및 사업 영역:
- 에싸플러스 공법
- 물질분리장치
- 스크린
- 압력식 여과기
- 환경전문공사업
- 개인하수처리시설
- 공공하수도 관리대행업"""


def make_id(keyword: str) -> str:
    return "kw_" + hashlib.md5(keyword.encode("utf-8")).hexdigest()[:8]


def search_serper(query: str, num: int = 10, tbs: str | None = None) -> list[dict]:
    api_key = os.environ.get("SERPER_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("SERPER_API_KEY가 설정되지 않았습니다.")

    body = {
        "q": query,
        "gl": "kr",
        "hl": "ko",
        "num": num,
    }
    if tbs:
        body["tbs"] = tbs

    req = urllib.request.Request(
        "https://google.serper.dev/search",
        data=json.dumps(body).encode("utf-8"),
        headers={
            "X-API-KEY": api_key,
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as res:
            data = json.loads(res.read().decode("utf-8"))
            return data.get("organic", [])
    except Exception as e:
        print(f"Serper 검색 오류 ({query}): {e}")
        return []


def fetch_page_date_context(url: str) -> str:
    """공고 원문 페이지에 가볍게 접속해 날짜·접수기간 주변 텍스트를 추출"""
    if re.search(r"\.(pdf|hwp|hwpx|zip|xlsx?|docx?)($|\?)", url, re.IGNORECASE):
        return ""
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
            },
        )
        with urllib.request.urlopen(req, timeout=8) as res:
            content_type = res.headers.get("Content-Type", "")
            if "text/html" not in content_type and "text/plain" not in content_type:
                return ""
            raw = res.read(150_000).decode("utf-8", errors="ignore")

        cleaned = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw, flags=re.DOTALL | re.IGNORECASE)
        cleaned = re.sub(r"<[^>]+>", " ", cleaned)
        cleaned = html.unescape(cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()

        snippets: list[str] = []
        for m in re.finditer(r"(접수기간|신청기간|접수\s*마감|공고기간|공고\s*등록일|모집기간|제출기한)", cleaned):
            start = max(0, m.start() - 30)
            end = min(len(cleaned), m.end() + 120)
            chunk = cleaned[start:end].strip()
            if chunk and chunk not in snippets:
                snippets.append(chunk)
            if len(snippets) >= 3:
                break

        return " / ".join(snippets)
    except Exception:
        return ""


def build_expanded_gov_queries(kw: str, year: int) -> list[tuple[str, str | None]]:
    """입력 키워드 + 우리 회사 도메인(수처리/환경/실증)을 결합한 다중 R&D 검색 쿼리 생성"""
    exclude = "-site:blog.naver.com -site:cafe.naver.com -site:tistory.com -site:youtube.com -site:kin.naver.com"
    core_gov = "(site:iris.go.kr OR site:keiti.re.kr OR site:bizinfo.go.kr OR site:ntis.go.kr OR site:k-startup.go.kr)"
    ministry_gov = "(site:me.go.kr OR site:mss.go.kr OR site:motie.go.kr OR site:kipot.or.kr OR site:kiat.or.kr OR site:keit.re.kr OR site:kwater.or.kr OR site:keco.or.kr OR site:kwcc.or.kr OR site:kwp.or.kr)"

    domain_terms = '("수처리" OR "하수" OR "폐수" OR "환경기술" OR "물산업" OR "녹색기술")'
    target_clause = domain_terms if kw in ("물분야", "환경", "수처리", "폐수", "하수", "물") else f'("{kw}" OR {domain_terms})'

    return [
        (f'"{kw}" {year} ("모집공고" OR "신규과제" OR "지원사업" OR "수요조사" OR "시행계획") {core_gov}', "qdr:y"),
        (f'"{kw}" {target_clause} ("R&D" OR "기술개발" OR "실증" OR "사업화") ("공고" OR "모집") {year} {exclude}', "qdr:y"),
        (f'{target_clause} ("신규과제" OR "모집공고" OR "통합공고" OR "지원사업") {year} {ministry_gov}', "qdr:m6"),
        (f'("해외 현지실증" OR "녹색기술" OR "환경산업" OR "물산업") ("신규과제" OR "모집공고" OR "지원사업") {year} {exclude}', "qdr:m6"),
    ]


def classify_date_status(text: str, today: dt.date) -> str:
    """제목·발췌·원문 추출 텍스트를 기준으로 공고 일정 상태 판별"""
    past_years = [str(y) for y in range(2015, today.year)]
    has_past_year = any(re.search(rf"(?<!\d){y}(?:[년.\-/]|\s|$)", text) for y in past_years)
    has_current_year = bool(re.search(rf"(?<!\d){today.year}(?:[년.\-/]|\s|$)", text))

    found_dates: list[dt.date] = []
    for m in re.finditer(r"(20\d{2})[.\-/](\d{1,2})[.\-/](\d{1,2})", text):
        try:
            found_dates.append(dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))))
        except ValueError:
            continue

    if found_dates:
        max_date = max(found_dates)
        if max_date < dt.date(today.year, 1, 1) and not has_current_year:
            return "과거_확실(이전연도)"
        if re.search(r"(마감|접수기간|신청기간|제출기한|종료)", text):
            if any(d >= today for d in found_dates):
                return "진행_또는_예정_가능"
            if any(d < today for d in found_dates):
                return "마감_경과"

    if has_past_year and not has_current_year:
        return "과거_연도_포함"

    if re.search(r"(접수마감|모집마감|공고종료|선정결과|결과발표)", text):
        return "종료_또는_결과안내"

    return "일정_확인필요"


def collect_web_data(kw: str, today: dt.date) -> tuple[str, str, list[tuple[str, str, str]], set[str]]:
    exclude = "-site:blog.naver.com -site:cafe.naver.com -site:tistory.com -site:youtube.com -site:kin.naver.com"

    news_queries = [
        (f'"{kw}" ("수처리" OR "하수" OR "폐수" OR "오니" OR "스크린" OR "여과기" OR "환경") {exclude}', "qdr:w"),
        (f'"{kw}" ("수처리" OR "하수" OR "폐수" OR "실증" OR "상용화" OR "기술개발") {today.year} {exclude}', "qdr:m3"),
    ]
    gov_queries = build_expanded_gov_queries(kw, today.year)

    seen_urls: set[str] = set()
    news_docs: list[str] = []
    gov_docs: list[str] = []
    sources: list[tuple[str, str, str]] = []

    for q, tbs in news_queries:
        for item in search_serper(q, num=8, tbs=tbs):
            url = (item.get("link") or "").strip()
            title = (item.get("title") or "").strip()
            snippet = (item.get("snippet") or "").strip()
            date_str = (item.get("date") or "").strip()
            if not url.startswith("http") or not title or url in seen_urls:
                continue
            seen_urls.add(url)
            sources.append((title, url, date_str or "확인 불가"))
            news_docs.append(
                f"- 제목: {title}\n"
                f"  검색표시날짜: {date_str or '확인 불가'}\n"
                f"  URL: {url}\n"
                f"  요약발췌: {snippet or '요약 없음'}"
            )
        time.sleep(0.4)

    raw_gov_items: list[dict] = []
    for q, tbs in gov_queries:
        for item in search_serper(q, num=8, tbs=tbs):
            url = (item.get("link") or "").strip()
            title = (item.get("title") or "").strip()
            if not url.startswith("http") or not title or url in seen_urls:
                continue
            seen_urls.add(url)
            raw_gov_items.append(item)
        time.sleep(0.4)

    for idx, item in enumerate(raw_gov_items[:15]):
        url = (item.get("link") or "").strip()
        title = (item.get("title") or "").strip()
        snippet = (item.get("snippet") or "").strip()
        date_str = (item.get("date") or "").strip()

        page_date_info = fetch_page_date_context(url) if idx < 10 else ""
        full_check_text = f"{title} {snippet} {date_str} {page_date_info}"
        status_hint = classify_date_status(full_check_text, today)

        if status_hint == "과거_확실(이전연도)":
            continue

        sources.append((f"[공고/자료] {title}", url, date_str or "확인 불가"))
        gov_docs.append(
            f"- 공고/문서명: {title}\n"
            f"  1차날짜판별: {status_hint}\n"
            f"  검색표시날짜: {date_str or '확인 불가'}\n"
            f"  원문일정발췌: {page_date_info or '원문 일정 미추출'}\n"
            f"  URL: {url}\n"
            f"  요약발췌: {snippet or '요약 없음'}"
        )

    news_text = "\n\n".join(news_docs) if news_docs else "검색된 자료 없음"
    gov_text = "\n\n".join(gov_docs) if gov_docs else "검색된 공고 자료 없음"
    return news_text, gov_text, sources, seen_urls


def sanitize_unverified_links(markdown_text: str, allowed_urls: set[str]) -> str:
    def replace_link(match: re.Match) -> str:
        label = match.group(1).replace("\\|", "|").strip()
        url = match.group(2).strip()
        if url in allowed_urls:
            return f"[{label}]({url})"
        return label

    cleaned = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", replace_link, markdown_text)
    cleaned = cleaned.replace("\\|", "|")
    return cleaned


def build_prompt(kw, bg, title, today, theme, news_text, gov_text):
    bg_section = f"\n[추가 R&D 배경] {bg}" if bg else ""
    today_str = today.strftime("%Y-%m-%d")
    return f"""너는 수질·환경 설비 R&D 중소기업(㈜에싸)의 팩트체크 전문 기술·R&D 사업 분석가다.
기준일은 오늘({today_str})이다.
반드시 아래 제공된 [기술·동향 검색 결과]와 [R&D 사업·공고 검색 결과]에 명시된 사실과 URL만 근거로 작성하라.

{PROFILE}{bg_section}

[이번 회차 주제] {theme}

[기술·동향 검색 결과]
{news_text}

[R&D 사업·공고 검색 결과]
{gov_text}

[출력 형식 — Markdown]
# {title}

## 1. 최신 기술 및 연구 동향
- 기준일({today_str}) 기준 최근 3~4일 이내 신규 동향을 최우선으로 반영하고, 검색 결과에서 확인된 구체적 사실만 작성한다.
- 가독성을 위해 본문 문장 뒤에는 긴 URL을 직접 넣지 말고, 각 항목 끝에 `[1-1]`, `[1-2]`처럼 짧은 번호를 붙인다.

## 2. 주요 기업·기관 움직임
- 실제 확인된 기업·기관·연구기관의 동향을 작성한다.
- 본문 문장 뒤에는 긴 URL을 직접 넣지 말고, 각 항목 끝에 `[2-1]`, `[2-2]`처럼 짧은 번호를 붙인다.

## 3. ㈜에싸 R&D 적용 시사점 및 체크포인트
- 타사 사례나 무관한 외부 이슈를 억지로 끌어오지 말고, ㈜에싸 보유 기술 및 사업 영역(에싸플러스 공법, 물질분리장치, 스크린, 압력식 여과기, 환경전문공사업, 개인하수처리시설, 공공하수도 관리대행업)과 물분야 중심으로 차기 R&D 기획, 공정 고도화, 실증·사업화 아이디어 및 실행 체크포인트를 작성한다.
- 각 항목 끝에는 관련 근거 번호(`[1-1]`, `[2-1]` 등)를 붙이되, 검색 결과에 없는 외부 사례나 추측은 쓰지 않는다.

## 4. 키워드 관련 R&D 사업
### 4-1. 접수 진행 중 또는 일정 확인 사업 (기준일: {today_str})
- 기후에너지환경부(환경부)·한국환경산업기술원(KEITI) 주관 중소기업 적합 과제를 최상단에 배치하고, 기준일({today_str}) 기준 마감일이 지나지 않았거나 진행·예정인 사업만 표로 작성한다.
- 열 구성: `| 사업명 | 주관기관 | 공고·접수 기간 | 링크 |`
- 공고·접수 기간 열에는 `공고일: ... / 접수 시작일: ... / 접수 마감일: ...` 형태로 상세히 적고, 누락된 항목은 `'확인 불가'`로 표기한다.
- 링크 열에는 반드시 검색 결과에서 확인된 실제 URL을 `[상세보기](URL)` 형태로 넣는다.
- 없으면 `현재 검색 결과에서 확인된 진행·예정 R&D 사업 공고가 없습니다.`라고 적는다.

### 4-2. 마감일 경과 및 과거 공고 (별도 분리 표기)
- 기준일({today_str}) 이전 접수 마감일이 지났거나 과거 회차·연도 공고는 이 표에 별도로 모은다.
- 열 구성: `| 사업명 | 주관기관 | 공고·접수 기간 | 링크 |`
- 공고·접수 기간 열에는 `공고일: ... / 접수 시작일: ... / 접수 마감일: ...` 형태로 적고, 실제로 마감일이 지났음이 확인된 경우에만 `(마감 경과)`를 붙인다. 누락된 항목은 `'확인 불가'`로 표기한다.
- 링크 열에는 반드시 검색 결과에서 확인된 실제 URL을 `[상세보기](URL)` 형태로 넣는다.
- 없으면 `기준일({today_str}) 기준 신청기간이 지난 것으로 확인된 별도 공고가 없습니다.`라고 적는다.

## 전체 출처 목록
- 본문(1~4번)에 사용된 모든 출처를 빠짐없이 정리한다.
- 각 줄마다 **어느 항목(`1-1`, `2-1`, `3-1`, `4-1`, `4-2` 등)의 어떤 내용에 쓰인 출처인지**를 먼저 적고, 제목, 발행일, URL을 표기한다.
- 형식: `- **[1-1] (어떤 내용의 출처인지 요약)** — [제목](URL) | 발행일: YYYY-MM-DD(또는 확인 불가)`

[절대 엄수 규칙]
1. 검색 결과에 없는 사실·사업명·날짜·수치·URL·발행일은 절대 지어내지 않는다. 한 스니펫의 내용을 다른 출처에 잘못 연결하지 않는다.
2. 1·2·3번 본문에는 `https://` 전체 주소를 길게 나열하지 말고, 출처는 반드시 하단 `전체 출처 목록`에 위치·내용 설명과 함께 모은다.
3. 표의 링크 열과 `전체 출처 목록`의 URL은 반드시 검색 결과에 나온 값만 그대로 사용하고, 한국어로 작성한다."""


def main():
    now = dt.datetime.now(ZoneInfo("Asia/Seoul"))
    today = now.date()
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])

    OUT.mkdir(parents=True, exist_ok=True)
    index_path = OUT / "index.json"
    index = json.loads(index_path.read_text("utf-8")) if index_path.exists() else []
    kws = json.loads(KW_PATH.read_text("utf-8")) if KW_PATH.exists() else []

    input_kw = os.environ.get("INPUT_KEYWORD", "").strip()
    input_bg = os.environ.get("INPUT_BACKGROUND", "").strip()

    active_kw = input_kw if input_kw else DEFAULT_AUTO_KEYWORD

    target = next((k for k in kws if k["keyword"] == active_kw), None)
    if not target:
        target = {"id": make_id(active_kw), "keyword": active_kw, "background": input_bg}
        kws.append(target)
    elif input_bg:
        target["background"] = input_bg

    KW_PATH.write_text(json.dumps(kws, ensure_ascii=False, indent=2), "utf-8")

    week_of_month = math.ceil(now.day / 7)
    theme = THEMES[min(week_of_month, 5) - 1]

    title = f"[{target['keyword']}] 동향 보고서 ({now.month}월 {week_of_month}주차, {now:%Y.%m.%d})"
    stamp = now.strftime("%Y-%m-%d-%H%M%S") if input_kw else now.strftime("%Y-%m-%d")
    rel = f"{target['id']}/{stamp}.md"

    news_text, gov_text, sources, allowed_urls = collect_web_data(target["keyword"], today)

    resp = client.models.generate_content(
        model=MODEL,
        contents=build_prompt(
            target["keyword"], target.get("background", ""), title, now, theme, news_text, gov_text
        ),
    )
    raw_text = resp.text or "보고서 생성 실패"
    text = sanitize_unverified_links(raw_text, allowed_urls)

    if "## 전체 출처 목록" not in text and sources:
        src_lines = [
            f"- **[수집자료] 검색 수집 출처** — [{t}]({u}) | 발행일: {d}"
            for t, u, d in sources
        ]
        text += "\n\n## 전체 출처 목록\n" + "\n".join(src_lines)

    (OUT / target["id"]).mkdir(parents=True, exist_ok=True)
    (OUT / rel).write_text(text, "utf-8")

    if not any(e["path"] == rel for e in index):
        index.append(
            {
                "id": target["id"],
                "keyword": target["keyword"],
                "date": f"{now:%Y-%m-%d}",
                "title": title,
                "path": rel,
            }
        )

    index.sort(key=lambda e: (e["date"], e["path"]), reverse=True)
    index_path.write_text(json.dumps(index, ensure_ascii=False, indent=2), "utf-8")


if __name__ == "__main__":
    main()
