import datetime as dt
import hashlib
import json
import math
import os
import re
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


def search_serper(query: str, num: int = 10, tbs: str | None = None) -> list[dict]:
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
        with urllib.request.urlopen(req, timeout=25) as res:
            data = json.loads(res.read().decode("utf-8"))
            return data.get("organic", [])
    except Exception as e:
        print(f"Serper 검색 오류 ({query}): {e}")
        return []


def collect_web_data(kw: str) -> tuple[str, str, list[tuple[str, str]], set[str]]:
    exclude = "-site:blog.naver.com -site:cafe.naver.com -site:tistory.com -site:youtube.com -site:kin.naver.com"
    gov_sites = (
        "(site:keiti.re.kr OR site:iris.go.kr OR site:bizinfo.go.kr OR "
        "site:me.go.kr OR site:ntis.go.kr OR site:k-startup.go.kr OR "
        "site:mss.go.kr OR site:motie.go.kr OR site:kipot.or.kr)"
    )

    # 1) 기술·산업·실증 동향 검색 (최근 3개월 + 기간 제한 없는 핵심 검색 병행)
    news_queries = [
        (f'{kw} ("수처리" OR "하수" OR "폐수" OR "오니" OR "스크린" OR "SBR" OR "환경") {exclude}', "qdr:m3"),
        (f'{kw} ("실증" OR "상용화" OR "특허" OR "기술개발" OR "해외진출") {exclude}', None),
    ]

    # 2) R&D 사업·지원공고 상세 검색 (기간 제한 없이 폭넓게 수집 후 날짜로 진행/경과 구분)
    gov_queries = [
        (f'{kw} ("공고" OR "모집" OR "지원사업" OR "과제" OR "수요조사" OR "R&D") {gov_sites}', None),
        (f'{kw} ("연구개발" OR "기술개발사업" OR "실증지원" OR "중소기업") ("공고" OR "접수" OR "마감" OR "신청기간") {exclude}', None),
        (f'("수처리" OR "하수처리" OR "폐수처리" OR "환경기술" OR "물산업") ("R&D" OR "연구개발" OR "지원사업" OR "공고") {gov_sites}', "qdr:m6"),
    ]

    seen_urls: set[str] = set()
    news_docs: list[str] = []
    gov_docs: list[str] = []
    sources: list[tuple[str, str]] = []

    for q, tbs in news_queries:
        for item in search_serper(q, num=8, tbs=tbs):
            url = (item.get("link") or "").strip()
            title = (item.get("title") or "").strip()
            snippet = (item.get("snippet") or "").strip()
            date_str = (item.get("date") or "").strip()
            if not url.startswith("http") or not title or url in seen_urls:
                continue
            seen_urls.add(url)
            sources.append((title, url))
            news_docs.append(
                f"- 제목: {title}\n"
                f"  검색표시날짜: {date_str or '미표기'}\n"
                f"  URL: {url}\n"
                f"  요약발췌: {snippet or '요약 없음'}"
            )
        time.sleep(0.5)

    for q, tbs in gov_queries:
        for item in search_serper(q, num=10, tbs=tbs):
            url = (item.get("link") or "").strip()
            title = (item.get("title") or "").strip()
            snippet = (item.get("snippet") or "").strip()
            date_str = (item.get("date") or "").strip()
            if not url.startswith("http") or not title or url in seen_urls:
                continue
            seen_urls.add(url)
            sources.append((f"[공고/자료] {title}", url))
            gov_docs.append(
                f"- 공고/문서명: {title}\n"
                f"  검색표시날짜: {date_str or '미표기'}\n"
                f"  URL: {url}\n"
                f"  요약발췌: {snippet or '요약 없음'}"
            )
        time.sleep(0.5)

    news_text = "\n\n".join(news_docs) if news_docs else "검색된 자료 없음"
    gov_text = "\n\n".join(gov_docs) if gov_docs else "검색된 공고 자료 없음"
    return news_text, gov_text, sources, seen_urls


def sanitize_unverified_links(markdown_text: str, allowed_urls: set[str]) -> str:
    """검색 결과에 실제 등장하지 않은 URL 링크는 제거하여 출처 날조를 차단합니다."""
    def replace_link(match: re.Match) -> str:
        label = match.group(1)
        url = match.group(2).strip()
        if url in allowed_urls:
            return f"[{label}]({url})"
        return label

    return re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", replace_link, markdown_text)


def build_prompt(kw, bg, title, today, theme, news_text, gov_text):
    bg_section = f"\n[추가 R&D 배경] {bg}" if bg else ""
    today_str = today.strftime("%Y-%m-%d")
    return f"""너는 수질·환경 설비 R&D 중소기업의 팩트체크 전문 기술·R&D 사업 분석가다.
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
- [기술·동향 검색 결과]에서 확인된 구체적 사실만 작성한다.
- 각 항목마다 실제 확인된 수치·기술명·기관명·날짜와 함께 제공된 URL을 `[출처](URL)` 형태로 반드시 표기한다.
- 검색 결과에 없는 내용이나 출처 URL이 없는 사실은 적지 않는다.

## 2. 주요 기업·기관 움직임
- 실제 검색 결과에서 확인된 기업·기관·연구기관의 동향(실증, 협약, 기술개발, 특허, 사업화 등)을 작성한다.
- 각 항목에 `[출처](URL)`을 반드시 포함한다.

## 3. 우리 R&D 적용 시사점 및 체크포인트
- 위 1~2번에서 확인된 실제 팩트와 연결하여, 우리 회사의 주력 분야(하수·분뇨·특수폐수, 전처리 스크린, 물질분리장치·반송오니 농축, SBR 공법·동남아 등 해외 현지화) 관점에서 검토할 기술적 포인트와 적용 아이디어를 정리한다.
- 근거가 된 1~2번 항목의 출처 URL을 함께 연결한다.

## 4-1. 진행·예정 R&D 사업 (공식 출처 확인분)
- 기준일({today_str}) 시점에 접수 중이거나, 접수 예정이거나, 마감일이 지나지 않았거나 아직 마감일이 명시되지 않은 R&D·지원사업 공고만 표로 정리한다.
- 열 구성: `| 사업명 | 주관·공고기관 | 지원내용·규모·기간 | 신청기간·상태 | 출처 |`
- 검색 결과에서 확인된 정보만 넣고, 스니펫에 없는 항목(예: 지원금액)은 임의로 지어내지 말고 `공고 원문 확인 필요` 또는 `미기재`로 적는다.
- 해당하는 사업이 없으면 표 대신 `현재 검색 결과에서 확인된 진행·예정 R&D 사업 공고가 없습니다.`라고만 적는다.

## 4-2. 신청기간 경과 / 지난 R&D 사업 (참고용)
- 검색 결과의 날짜·공고 기간을 보았을 때 기준일({today_str}) 이전에 신청기간이 종료되었거나 지난 회차/과거 공고로 확인되는 사업은 이 표에 별도로 모은다.
- 열 구성: `| 사업명 (지난 과제) | 주관·공고기관 | 주요 내용 | 확인된 일정·기간 | 출처 |`
- 해당하는 사업이 없으면 표 대신 `기준일({today_str}) 기준 신청기간이 지난 것으로 확인된 별도 공고가 없습니다.`라고만 적는다.

[절대 엄수 규칙]
1. 출처 URL이 없는 문장이나 검색 결과에 없는 사업명·날짜·수치·기관명은 절대 작성하지 않는다.
2. 링크 URL은 반드시 위 검색 결과에 나온 `URL:` 값을 한 글자도 바꾸지 않고 그대로 사용한다.
3. 추측성 문장이나 "확인 불가" 같은 모호한 변명 문구를 남발하지 말고, 확인된 사실 중심으로 간결하고 정확하게 한국어로 작성한다."""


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

        news_text, gov_text, sources, allowed_urls = collect_web_data(k["keyword"])

        resp = client.models.generate_content(
            model=MODEL,
            contents=build_prompt(
                k["keyword"], k.get("background", ""), title, now, theme, news_text, gov_text
            ),
        )
        raw_text = resp.text or "보고서 생성 실패"
        text = sanitize_unverified_links(raw_text, allowed_urls)

        if sources:
            src_lines = [f"- [{t}]({u})" for t, u in sources]
            text += "\n\n## 검증된 출처 목록 (검색 수집 URL)\n" + "\n".join(src_lines)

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
