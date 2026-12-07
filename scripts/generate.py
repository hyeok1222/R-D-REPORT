import datetime as dt
import hashlib
import json
import math
import os
import time
from pathlib import Path
from zoneinfo import ZoneInfo
from google import genai
from google.genai import types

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


def build_prompt(kw, bg, title, today, theme):
    bg_section = f"\n[추가 R&D 배경] {bg}" if bg else ""
    return f"""너는 수질·환경 설비 R&D 중소기업의 전담 기술·사업 동향 분석가다.
키워드 "{kw}"에 대해 구글 검색으로 확인되는 사실만 근거로 보고서를 작성한다. 오늘은 {today:%Y-%m-%d}이다.

{PROFILE}{bg_section}

[이번 회차 주제] {theme}

[출력 형식 — Markdown]
# {title}
## 1. 최신 기술 및 연구 동향
## 2. 주요 기업·기관 움직임
## 3. 우리 R&D 적용 시사점 및 체크포인트
(전처리 스크린, 반송오니 농축·물질분리, SBR 공법·해외 현지화와 연계해 차기 R&D 기획, 공정 고도화, 실증·사업화 아이디어를 구체적으로)
## 4. 키워드 관련 R&D 사업
(표: 사업명 | 주관기관 | 공고·접수 기간 | 링크. 환경부(기후에너지환경부)·한국환경산업기술원(KEITI) 주관의 실증·사업화, 녹색혁신기업, 중소환경기업 사업화, 해외 현지화(동남아 등) 과제를 최상단에 배치)
## 출처 목록
(제목, 발행일, URL)

[엄수 규칙]
- 검색으로 확인되는 사실만 쓰고, 확인되지 않은 수치·일정·출처는 추측하지 말고 반드시 "확인 불가"로 표기한다.
- 본문 핵심 내용마다 출처를 표기하고, 맨 아래 출처 목록을 정리한다.
- 지난 보고 이후(최근 3~4일 이내) 새로 나온 동향과 공고를 최우선으로 반영한다.
- 한국어로 작성한다."""


def main():
    now = dt.datetime.now(ZoneInfo("Asia/Seoul"))
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    cfg = types.GenerateContentConfig(
        tools=[types.Tool(google_search=types.GoogleSearch())]
    )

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
        if any(e["path"] == rel for e in index):
            continue

        resp = client.models.generate_content(
            model=MODEL,
            contents=build_prompt(
                k["keyword"], k.get("background", ""), title, now, theme
            ),
            config=cfg,
        )
        text = resp.text or "확인 불가"

        try:
            chunks = resp.candidates[0].grounding_metadata.grounding_chunks or []
            src = [f"- [{c.web.title}]({c.web.uri})" for c in chunks if c.web]
            if src:
                text += "\n\n## 검색 근거(자동 수집)\n" + "\n".join(src)
        except Exception:
            pass

        (OUT / k["id"]).mkdir(parents=True, exist_ok=True)
        (OUT / rel).write_text(text, "utf-8")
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
