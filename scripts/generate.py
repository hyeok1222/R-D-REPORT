import datetime as dt
import hashlib
import json
import math
import os
import time
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo
from google import genai

MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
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

PROFILE = """[우리 회사 R&D 프로필]
주력 분야: 하수·분뇨·특수폐수 처리 설비 및 공정 고도화, 해외 현지화
핵심 기술:
1) 전처리 스크린(다단·고효율 스크린) 기반 유입부하 경감 (공공하수·분뇨처리시설 현장 맞춤형)
2) 물질분리장치 기반 반송오니 농축 및 최적 하수처리시스템
3) SBR 공법 기반 병원폐수 등 특수폐수 처리 및 동남아 등 해외 현지화"""


def make_id(keyword: str) -> str:
    return "kw_" + hashlib.md5(keyword.encode("utf-8")).hexdigest()[:8]


def search_serper(query: str, num: int = 8, tbs: str | None = None) -> list[dict]:
    api_key = os.environ.get("SERPER_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("SERPER_API_KEY가 깃허브 Secrets 또는 Workflow에 설정되지 않았습니다.")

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
        with urllib.request.urlopen(req, timeout=20) as res:
            data = json.loads(res.read().decode("utf-8"))
            return data.get("organic", [])
    except Exception as e:
        print(f"Serper 검색 오류 ({query}): {e}")
        return []


def collect_web_data(kw: str, year: int) -> tuple[str, str, list[tuple[str, str]]]:
    # 블로그·카페·SNS 등 비공식/홍보성 글 차단
    exclude = "-site:blog.naver.com -site:cafe.naver.com -site:tistory.com -site:youtube.com -site:kin.naver.com"
    # 한국 정부·공공기관 R&D 공고 공식 사이트 지정
    gov_sites = "(site:keiti.re.kr OR site:iris.go.kr OR site:bizinfo.go.kr OR site:me.go.kr OR site:ntis.go.kr OR site:ecosq.or.kr OR site:mss.go.kr)"

    # 1) 최신 뉴스·기술 동향 (최근 1개월)
    news_queries = [
        f'{kw} ("수처리" OR "하수처리" OR "폐수" OR "환경기술" OR "물산업") R&D {year} {exclude}',
        f'{kw} ("전처리" OR "오니" OR "SBR" OR "해외 실증" OR "중소환경기업") {year} {exclude}',
    ]
    # 2) 정부·공공기관 R&D 공고 집중 검색 (최근 3개월)
    gov_queries = [
        f'{kw} ("공고" OR "모집" OR "지원사업" OR "수요조사") {year} {gov_sites}',
        f'("환경기술" OR "중소환경기업" OR "녹색혁신기업" OR "수처리") ("공고" OR "지원사업") {year} {gov_sites}',
    ]

    seen_urls = set()
    news_docs = []
    gov_docs = []
    sources = []

    for q in news_queries:
        for item in search_serper(q, num=6, tbs="qdr:m"):
            url = item.get("link", "").strip()
            title = item.get("title", "제목 없음").strip()
            snippet = item.get("snippet", "").strip()
            date_str = item.get("date", "")
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)
            sources.append((title, url))
            news_docs.append(f"- 제목: {title}\n  날짜: {date_str}\n  URL: {url}\n  요약: {snippet}")

    for q in gov_queries:
        for item in search_serper(q, num=8, tbs="qdr:m3"):
            url = item.get("link", "").strip()
            title = item.get("title", "제목 없음").strip()
            snippet = item.get("snippet", "").strip()
            date_str = item.get("date", "")
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)
            sources.append((f"[공식] {title}", url))
            gov_docs.append(f"- 공고명: {title}\n  날짜: {date_str}\n  URL: {url}\n  요약: {snippet}")

    news_text = "\n\n".join(news_docs) if news_docs else "없음"
    gov_text = "\n\n".join(gov_docs) if gov_docs else "없음"
    return news_text, gov_text, sources


def build_prompt(kw, bg, title, today, theme, news_text, gov_text):
    bg_section = f"\n[추가 R&D 배경] {bg}" if bg else ""
    return f"""너는 수질·환경 설비 R&D 중소기업의 팩트체크 전문 기술·사업 동향 분석가다.
반드시 아래 제공된 [구글 최신 뉴스·동향 검색 결과]와 [정부·공공기관 R&D 공고 검색 결과]에 적힌 사실만 근거로 보고서를 작성한다. 오늘은 {today:%Y-%m-%d}이다.

{PROFILE}{bg_section}

[이번 회차 주제] {theme}

[구글 최신 뉴스·동향 검색 결과]
{news_text}

[정부·공공기관 R&D 공고 검색 결과]
{gov_text}

[출력 형식 — Markdown]
# {title}
## 1. 최신 기술 및 연구 동향
([구글 최신 뉴스·동향 검색 결과]에서 확인된 구체적 사실 2~4건. 원문에 있는 수치·기관명·날짜와 클릭 가능한 [출처](URL) 필수)
## 2. 주요 기업·기관 움직임
(실제 확인된 기관/기업의 발표·협약·실증 내용과 클릭 가능한 [출처](URL) 필수)
## 3. 우리 R&D 적용 시사점 및 체크포인트
(위 1~2번 팩트를 바탕으로 전처리 스크린, 반송오니 농축·물질분리, SBR 공법·해외 현지화와 연결되는 구체적 아이디어 작성)
## 4. 키워드 관련 R&D 사업 (공식 기관 확인분)
([정부·공공기관 R&D 공고 검색 결과]에서 실제 R&D·지원사업·수요조사 공고만 표로 작성: 사업명 | 주관기관 | 주요 내용·일정 | 링크.
검색 결과에 실제 공고가 없으면 표 대신 "현재 공식 기관에서 확인된 신규 R&D 공고가 없습니다."라고 적는다.)

[절대 엄수 규칙]
1. "확인 불가"라는 표현을 절대 쓰지 않는다. 검색 결과에 없는 사업명·날짜·수치·URL은 아예 쓰지 않는다.
2. 자료에 없는 URL을 지어내지 말고, 반드시 제공된 `URL:` 값을 그대로 `[바로가기](URL)` 형태로 넣는다.
3. 한국어로 작성한다."""


def main():
    now = dt.datetime.now(ZoneInfo("Asia/Seoul"))
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])

    OUT.mkdir(parents=True, exist_ok=True)
    index_path = OUT / "index.json"
    index = json.loads(index_path.read_text("utf-8")) if index_path.exists() else []
    kws = json.loads(KW_PATH.read_text("utf-8")) if KW_PATH.exists() else []

    input_kw = os.environ.get("INPUT_KEYWORD", "").strip()
    input_bg = os.environ.get("INPUT_BACKGROUND", "").strip()

    if input_kw:
        target = next((k for k in kws if k["keyword"] == input_kw), None)
        if not target:
            target = {"id": make_id(input_kw), "keyword": input_kw, "background": input_bg}
            kws.append(target)
        elif input_bg:
            target["background"] = input_bg
        KW_PATH.write_text(json.dumps(kws, ensure_ascii=False, indent=2), "utf-8")
        run_list = [target]
    else:
        run_list = kws

    week_of_month = math.ceil(now.day / 7)
    theme = THEMES[min(week_of_month, 5) - 1]

    for i, k in enumerate(run_list):
        title = f"[{k['keyword']}] 동향 보고서 ({now.month}월 {week_of_month}주차, {now:%Y.%m.%d})"
        rel = f"{k['id']}/{now:%Y-%m-%d}.md"

        if not input_kw and any(e["path"] == rel for e in index):
            continue

        news_text, gov_text, sources = collect_web_data(k["keyword"], now.year)

        resp = client.models.generate_content(
            model=MODEL,
            contents=build_prompt(
                k["keyword"], k.get("background", ""), title, now, theme, news_text, gov_text
            ),
        )
        text = resp.text or "보고서 생성 실패"

        if sources:
            src_lines = [f"- [{t}]({u})" for t, u in sources]
            text += "\n\n## 검증된 출처 목록 (구글 검색 자동 수집)\n" + "\n".join(src_lines)

        (OUT / k["id"]).mkdir(parents=True, exist_ok=True)
        (OUT / rel).write_text(text, "utf-8")

        if not any(e["path"] == rel for e in index):
            index.append(
                {
                    "id": k["id"],
                    "keyword": k["keyword"],
                    "date": f"{now:%Y-%m-%d}",
                    "title": title,
                    "path": rel,
                }
            )

        if i < len(run_list) - 1:
            time.sleep(10)

    index.sort(key=lambda e: e["date"], reverse=True)
    index_path.write_text(json.dumps(index, ensure_ascii=False, indent=2), "utf-8")


if __name__ == "__main__":
    main()
