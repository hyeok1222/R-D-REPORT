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
3) SBR 공법 기반 병원폐수 등 특수폐수 처리 및 동남아 등 해외 현지화
정부지원 수행 역량:
- 환경부(기후에너지환경부)·한국환경산업기술원(KEITI) 주관 환경기술 개발 및 실증·사업화 과제 다수 수행
- 녹색기업 기술혁신·성장지원, 중소환경기업 사업화, 해외 현지화 공동사업화 분야 경험 보유"""


def make_id(keyword: str) -> str:
    return "kw_" + hashlib.md5(keyword.encode("utf-8")).hexdigest()[:8]


def search_tavily(query: str, max_results: int = 5) -> list[dict]:
    api_key = os.environ.get("TAVILY_API_KEY", "").strip()
    if not api_key:
        print("경고: TAVILY_API_KEY가 설정되지 않았습니다.")
        return []

    payload = json.dumps({
        "api_key": api_key,
        "query": query,
        "search_depth": "basic",
        "max_results": max_results,
        "include_answer": False,
    }).encode("utf-8")

    req = urllib.request.Request(
        "https://api.tavily.com/search",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as res:
            data = json.loads(res.read().decode("utf-8"))
            return data.get("results", [])
    except Exception as e:
        print(f"Tavily 검색 오류 ({query}): {e}")
        return []


def collect_web_data(kw: str, year: int) -> tuple[str, list[tuple[str, str]]]:
    queries = [
        f"{kw} 수처리 하수처리 폐수 환경기술 R&D 동향 {year}",
        f"{kw} 환경부 KEITI 한국환경산업기술원 IRIS R&D 지원사업 공고 {year}",
        f"{kw} 전처리 스크린 반송오니 SBR 물산업 해외 실증 {year}",
    ]

    seen_urls = set()
    docs = []
    sources = []

    for q in queries:
        for item in search_tavily(q, max_results=5):
            url = item.get("url", "").strip()
            title = item.get("title", "제목 없음").strip()
            content = item.get("content", "").strip()
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)
            sources.append((title, url))
            docs.append(f"- 제목: {title}\n  URL: {url}\n  내용: {content[:600]}")

    if not docs:
        return "검색된 웹 자료가 없습니다.", []
    return "\n\n".join(docs), sources


def build_prompt(kw, bg, title, today, theme, web_context):
    bg_section = f"\n[추가 R&D 배경] {bg}" if bg else ""
    return f"""너는 수질·환경 설비 R&D 중소기업의 전담 기술·사업 동향 분석가다.
반드시 아래 제공된 [실제 웹 검색 결과]만을 근거로 보고서를 작성한다. 오늘은 {today:%Y-%m-%d}이다.

{PROFILE}{bg_section}

[이번 회차 주제] {theme}

[실제 웹 검색 결과]
{web_context}

[출력 형식 — Markdown]
# {title}
## 1. 최신 기술 및 연구 동향
([실제 웹 검색 결과]에서 확인된 구체적 사실 2~4건. 예산·지원금·효율(%)·연도 등 구체적 수치와 출처 링크 필수)
## 2. 주요 기업·기관 움직임
(실제 발표·협약·실증·지원사업을 추진한 기관/기업의 구체적 움직임과 출처 링크)
## 3. 우리 R&D 적용 시사점 및 체크포인트
(위 1~2번 팩트를 바탕으로 전처리 스크린, 반송오니 농축·물질분리, SBR 공법·해외 현지화와 연결되는 구체적 R&D 기획·실증 아이디어를 작성. 관련 없는 기술은 생략)
## 4. 키워드 관련 R&D 사업
(표: 사업명 | 주관기관 | 지원 규모·내용 | 공고·접수 기간 | 링크. 환경부·KEITI 주관 실증·사업화, 녹색혁신기업, 중소환경기업, 해외 현지화 과제를 최상단에 배치. 검색 결과에 실제 R&D 공고가 없으면 표 대신 "해당 기간 내 확인된 신규 R&D 공고 없음"으로 표기)

[엄수 규칙]
- [실제 웹 검색 결과]에 없는 기사, 수치, 사업명, 날짜, URL을 절대 창작하지 않는다.
- 실제 확인된 URL이 없는 기사나 공고는 본문과 표에서 제외한다. "[URL 확인 불가]", "[링크 확인 불가]" 같은 표기는 절대 쓰지 않는다.
- "효율 극대화", "중요성 강조", "추세임" 같은 원론적·추상적 문장을 피하고, 원문의 구체적 수치와 기관명을 적는다.
- 한국어로 작성한다."""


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

        web_context, sources = collect_web_data(k["keyword"], now.year)

        resp = client.models.generate_content(
            model=MODEL,
            contents=build_prompt(
                k["keyword"], k.get("background", ""), title, now, theme, web_context
            ),
        )
        text = resp.text or "확인 불가"

        if sources:
            src_lines = [f"- [{t}]({u})" for t, u in sources]
            text += "\n\n## 출처 목록 (자동 수집)\n" + "\n".join(src_lines)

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
