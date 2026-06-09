# -*- coding: utf-8 -*-
"""
노인 무임승차 제도 개선 — 데이터 기반 정책 어드바이저
=====================================================
Streamlit + SQLite + Gemini API

- 데이터: 같은 폴더의 subway_data.db (SQLite)를 그대로 읽습니다. (별도 DB 서버 불필요)
- AI 자문: Gemini API 키가 있으면 분석 결과를 바탕으로 정책 제언을 생성합니다.
  키가 없어도 모든 데이터 분석은 정상 작동합니다.
"""

import os
import re
import sqlite3

import pandas as pd
import streamlit as st
import plotly.express as px
import plotly.graph_objects as go

# ──────────────────────────────────────────────────────────────────────────
# 0. 기본 설정
# ──────────────────────────────────────────────────────────────────────────
DB_PATH = os.environ.get("SUBWAY_DB_PATH", "subway_data.db")  # 저장소 루트의 DB 파일
GEMINI_MODEL = "gemini-2.5-flash"  # 필요하면 "gemini-3.5-flash" 등으로 변경 가능

st.set_page_config(
    page_title="노인 무임승차 정책 어드바이저",
    page_icon="🚇",
    layout="wide",
)

# 6시~25시(다음날 1시) 시간대 컬럼 합산식 (컬럼명이 숫자로 시작하므로 큰따옴표 필수)
H_ALL = "+".join(f'"{h}시"' for h in range(6, 26))
H_AM = '"7시"+"8시"+"9시"'                     # 출근 피크
H_MID = '+'.join(f'"{h}시"' for h in range(10, 17))  # 한가 시간(10~16시)
H_PM = '"18시"+"19시"+"20시"'                   # 퇴근 피크

# 역번호 → 호선 교정 매핑.
# (원본 노인이용.호선 컬럼은 5~8호선을 모두 '2호선'으로 잘못 표기하고 있어 직접 보정함)
LINE_CASE = """CASE
  WHEN 역번호 BETWEEN 100 AND 199 THEN '1호선'
  WHEN 역번호 BETWEEN 200 AND 299 THEN '2호선'
  WHEN 역번호 BETWEEN 300 AND 399 THEN '3호선'
  WHEN 역번호 BETWEEN 400 AND 499 THEN '4호선'
  WHEN 역번호 BETWEEN 2500 AND 2599 THEN '5호선'
  WHEN 역번호 BETWEEN 2600 AND 2699 THEN '6호선'
  WHEN 역번호 BETWEEN 2700 AND 2799 THEN '7호선'
  WHEN 역번호 BETWEEN 2800 AND 2899 THEN '8호선'
  ELSE '기타' END"""


# ──────────────────────────────────────────────────────────────────────────
# 1. 데이터 접근 (캐싱)
# ──────────────────────────────────────────────────────────────────────────
@st.cache_data(show_spinner=False)
def run_query(sql: str) -> pd.DataFrame:
    """SQL을 실행해 DataFrame으로 반환. 쿼리 문자열 기준으로 캐싱됨."""
    con = sqlite3.connect(DB_PATH)
    try:
        return pd.read_sql_query(sql, con)
    finally:
        con.close()


def _norm_station(name) -> str:
    """역명 정규화: 괄호 설명·끝의 '역'을 제거해 좌표 테이블과 매칭률을 높임."""
    if not isinstance(name, str):
        return ""
    s = re.sub(r"\(.*?\)", "", name).strip()
    if len(s) > 1 and s.endswith("역"):
        s = s[:-1]
    return s


# ── 5가지 분석 함수 (각각 캐싱됨) ──────────────────────────────────────────
@st.cache_data(show_spinner=False)
def f1_time_alignment() -> pd.DataFrame:
    """[기능1] 시간대별 노인 승차량 vs 평균 혼잡도."""
    senior = run_query(
        f'SELECT SUM({H_AM}) am, SUM({H_MID}) mid, SUM({H_PM}) pm '
        f"FROM 노인이용 WHERE 승하차='승차'"
    ).iloc[0]
    cong = run_query(
        f"SELECT AVG(({H_AM})/3.0) am, AVG(({H_MID})/7.0) mid, AVG(({H_PM})/3.0) pm "
        f"FROM 혼잡도"
    ).iloc[0]
    return pd.DataFrame({
        "시간대": ["출근피크(7-9시)", "한가시간(10-16시)", "퇴근피크(18-20시)"],
        "노인_승차_연간": [int(senior.am), int(senior.mid), int(senior.pm)],
        "평균_혼잡도": [round(cong.am, 1), round(cong.mid, 1), round(cong.pm, 1)],
    })


@st.cache_data(show_spinner=False)
def f2_facility() -> pd.DataFrame:
    """[기능2] 역세권 시설 유형별 노인 평균 이용량."""
    sql = f"""
    WITH 노인합 AS (
        SELECT 역번호, SUM({H_ALL}) AS 이용 FROM 노인이용 GROUP BY 역번호
    ),
    분류 AS (
        SELECT DISTINCT 역번호,
          CASE
            WHEN 역주변 LIKE '%병원%' OR 역주변 LIKE '%의원%' OR 역주변 LIKE '%보건%' THEN '의료'
            WHEN 역주변 LIKE '%시장%' OR 역주변 LIKE '%전통%'                         THEN '전통시장'
            WHEN 역주변 LIKE '%복지%' OR 역주변 LIKE '%경로%'                         THEN '복지시설'
            WHEN 역주변 LIKE '%공원%' OR 역주변 LIKE '%관광%'                         THEN '공원·여가'
            ELSE '기타'
          END AS 시설유형
        FROM 역세권
    )
    SELECT s.시설유형,
           COUNT(DISTINCT s.역번호)   AS 역수,
           ROUND(AVG(n.이용))         AS 역평균_노인이용
    FROM 분류 s JOIN 노인합 n ON s.역번호 = n.역번호
    WHERE s.시설유형 <> '기타'
    GROUP BY s.시설유형
    ORDER BY 역평균_노인이용 DESC
    """
    return run_query(sql)


@st.cache_data(show_spinner=False)
def f3_hotspots(top_n: int = 15) -> pd.DataFrame:
    """[기능3] 노인 이용 상위 역 + 좌표(정규화 매칭)."""
    use = run_query(
        f"SELECT 역명, SUM({H_ALL}) AS 노인_연간이용 "
        f"FROM 노인이용 GROUP BY 역명 ORDER BY 노인_연간이용 DESC"
    )
    coords = run_query("SELECT 역명, 위도, 경도 FROM 역좌표 WHERE 역명 IS NOT NULL")
    coords["key"] = coords["역명"].map(_norm_station)
    coords = coords.drop_duplicates("key")
    cmap = coords.set_index("key")[["위도", "경도"]].to_dict("index")

    use["key"] = use["역명"].map(_norm_station)
    use["lat"] = use["key"].map(lambda k: cmap.get(k, {}).get("위도"))
    use["lon"] = use["key"].map(lambda k: cmap.get(k, {}).get("경도"))
    use["lat"] = pd.to_numeric(use["lat"], errors="coerce")
    use["lon"] = pd.to_numeric(use["lon"], errors="coerce")
    return use.head(top_n).reset_index(drop=True)


@st.cache_data(show_spinner=False)
def f4_conflict() -> pd.DataFrame:
    """[기능4] 노인 피크 승차 + 피크 혼잡도(역별)."""
    sql = f"""
    WITH 노인피크 AS (
        SELECT 역번호, MAX(역명) AS 역명,
               SUM("7시"+"8시"+"9시"+"18시"+"19시"+"20시") AS 노인_피크승차
        FROM 노인이용 WHERE 승하차='승차' GROUP BY 역번호
    ),
    혼잡피크 AS (
        SELECT 역번호, MAX(MAX("8시","18시")) AS 피크혼잡
        FROM 혼잡도 GROUP BY 역번호
    )
    SELECT n.역명,
           n.노인_피크승차,
           ROUND(c.피크혼잡, 1) AS 피크혼잡
    FROM 노인피크 n JOIN 혼잡피크 c ON n.역번호 = c.역번호
    ORDER BY n.노인_피크승차 DESC
    """
    return run_query(sql)


@st.cache_data(show_spinner=False)
def f5_by_line() -> pd.DataFrame:
    """[기능5] 호선별 노인 이용·혼잡 부담 (호선 교정 적용)."""
    sql = f"""
    SELECT n.호선,
           COUNT(DISTINCT c.역번호)        AS 역수,
           ROUND(SUM(n.이용))              AS 노인_연간이용_합계,
           ROUND(AVG(n.이용))              AS 역평균_노인이용,
           ROUND(AVG(c.피크혼잡), 1)        AS 노선평균_피크혼잡
    FROM (
        SELECT 역번호, AVG(("8시"+"18시")/2.0) AS 피크혼잡
        FROM 혼잡도 GROUP BY 역번호
    ) c
    JOIN (
        SELECT 역번호, {LINE_CASE} AS 호선, SUM({H_ALL}) AS 이용
        FROM 노인이용 GROUP BY 역번호
    ) n ON c.역번호 = n.역번호
    GROUP BY n.호선
    ORDER BY 노인_연간이용_합계 DESC
    """
    return run_query(sql)


# ──────────────────────────────────────────────────────────────────────────
# 2. Gemini AI 자문
# ──────────────────────────────────────────────────────────────────────────
def get_api_key() -> str | None:
    """Streamlit secrets → 환경변수 → 사이드바 입력 순으로 키를 찾음."""
    try:
        if "GEMINI_API_KEY" in st.secrets:
            return st.secrets["GEMINI_API_KEY"]
    except Exception:
        pass
    env = os.environ.get("GEMINI_API_KEY")
    if env:
        return env
    return st.session_state.get("manual_api_key")


def generate_advice(api_key: str, context: str) -> str:
    """분석 결과(context)를 바탕으로 Gemini가 정책 제언을 생성."""
    from google import genai  # 지연 import: 키가 없으면 라이브러리도 필요 없음

    client = genai.Client(api_key=api_key)
    prompt = f"""당신은 대중교통 정책을 분석하는 데이터 분석가입니다.
아래는 서울 지하철 노인 무임승차 및 혼잡도 데이터에서 도출한 실제 분석 결과입니다.

{context}

이 데이터에 근거하여 '노인 무임승차 제도 개선'을 위한 자문 보고서를 작성하세요.
다음 구조를 따르되, 반드시 위 수치에 근거해서 서술하세요:

1. **핵심 진단** — 데이터가 보여주는 가장 중요한 사실 3가지
2. **정책 대안** — 서로 다른 접근(예: 시간대 차등, 역·노선별 차등, 시설 연계 등)을
   2~3가지 제시하고 각각의 장점과 한계를 함께 적으세요.
3. **우선 개입 대상** — 데이터상 가장 먼저 검토해야 할 역/노선
4. **유의점** — 효율성과 복지·형평성 관점을 모두 균형 있게 언급

특정 입장을 단정적으로 주장하지 말고, 의사결정자가 판단할 수 있도록
선택지와 근거를 제시하는 톤으로 작성하세요. 한국어로, 마크다운 형식으로 답하세요."""

    resp = client.models.generate_content(model=GEMINI_MODEL, contents=prompt)
    return resp.text


def build_context() -> str:
    """5가지 분석 결과를 요약해 AI에 전달할 텍스트로 만듦."""
    f1, f2, f4, f5 = f1_time_alignment(), f2_facility(), f4_conflict(), f5_by_line()
    parts = ["[시간대별 노인 승차 vs 혼잡도]"]
    for _, r in f1.iterrows():
        parts.append(f"- {r['시간대']}: 노인승차 {int(r['노인_승차_연간']):,}건, 평균혼잡도 {r['평균_혼잡도']}")

    parts.append("\n[역세권 시설유형별 역평균 노인이용]")
    for _, r in f2.iterrows():
        parts.append(f"- {r['시설유형']}: {int(r['역평균_노인이용']):,} (역 {int(r['역수'])}개)")

    parts.append("\n[호선별 부담 — 노인 연간이용 합계 / 평균 피크혼잡]")
    for _, r in f5.iterrows():
        parts.append(
            f"- {r['호선']}: 합계 {int(r['노인_연간이용_합계']):,}, "
            f"역평균 {int(r['역평균_노인이용']):,}, 평균피크혼잡 {r['노선평균_피크혼잡']}"
        )

    parts.append("\n[정책충돌 핫스팟 — 노인 피크승차·피크혼잡 상위]")
    for _, r in f4.head(8).iterrows():
        parts.append(f"- {r['역명']}: 노인피크승차 {int(r['노인_피크승차']):,}, 피크혼잡 {r['피크혼잡']}")
    return "\n".join(parts)


# ──────────────────────────────────────────────────────────────────────────
# 3. 화면 구성
# ──────────────────────────────────────────────────────────────────────────
def main():
    # --- DB 존재 확인 ---
    if not os.path.exists(DB_PATH):
        st.error(
            f"데이터베이스 파일 `{DB_PATH}` 을(를) 찾을 수 없습니다.\n\n"
            "GitHub 저장소에 **app.py 와 같은 위치**로 subway_data.db 를 올렸는지 확인하세요."
        )
        st.stop()

    # --- 사이드바 ---
    with st.sidebar:
        st.header("🚇 분석 메뉴")
        st.caption("서울 지하철 1~8호선 · 365일 데이터")
        st.divider()
        st.subheader("🤖 Gemini API")
        key_now = get_api_key()
        if key_now:
            st.success("API 키 연결됨 — AI 자문 사용 가능")
        else:
            st.info("AI 자문을 쓰려면 키를 입력하세요. (분석은 키 없이도 작동)")
            manual = st.text_input("Gemini API Key", type="password",
                                   help="aistudio.google.com 에서 발급")
            if manual:
                st.session_state["manual_api_key"] = manual
                st.rerun()
        st.divider()
        st.caption(
            "본 도구는 데이터 기반 **분석·참고용**이며, "
            "정책 결정은 추가 검토가 필요합니다."
        )

    # --- 헤더 & 요약 지표 ---
    st.title("🚇 노인 무임승차 제도 개선 어드바이저")
    st.markdown(
        "서울 지하철 **노인 이용·혼잡도·역세권** 데이터를 교차 분석해 "
        "*‘누가 · 언제 · 어디서 · 왜’* 타는지 보고, 개입 우선순위를 제안합니다."
    )

    f5 = f5_by_line()
    f1 = f1_time_alignment()
    total_use = int(f5["노인_연간이용_합계"].sum())
    busiest_line = f5.iloc[0]["호선"]
    pm_vs_am = f1.loc[2, "노인_승차_연간"] - f1.loc[0, "노인_승차_연간"]

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("노인 연간 이용(전체)", f"{total_use:,}")
    c2.metric("분석 대상 호선", f"{len(f5)}개")
    c3.metric("최다 이용 호선", busiest_line)
    c4.metric("퇴근−출근 승차차", f"+{pm_vs_am:,}",
              help="노인 승차는 출근보다 퇴근 시간대에 더 많음")

    st.divider()

    tabs = st.tabs([
        "① 시간대 정합성", "② 역세권 시설", "③ 수요 핫스팟",
        "④ 정책충돌 핫스팟", "⑤ 호선별 부담", "🤖 AI 정책 자문",
    ])

    # ── 탭1: 시간대 정합성 ──
    with tabs[0]:
        st.subheader("① 노인은 언제 타고, 그때 열차는 얼마나 붐비나")
        fig = go.Figure()
        fig.add_bar(x=f1["시간대"], y=f1["노인_승차_연간"],
                    name="노인 승차(연간)", marker_color="#2E86C1")
        fig.add_scatter(x=f1["시간대"], y=f1["평균_혼잡도"], name="평균 혼잡도",
                        yaxis="y2", mode="lines+markers", marker_color="#E74C3C")
        fig.update_layout(
            yaxis=dict(title="노인 승차(연간)"),
            yaxis2=dict(title="평균 혼잡도", overlaying="y", side="right"),
            legend=dict(orientation="h", y=1.12), height=420,
            margin=dict(t=40),
        )
        st.plotly_chart(fig, use_container_width=True)
        st.info(
            "**핵심:** 노인 승차는 출근(7-9시)보다 **퇴근·한가 시간대에 더 집중**됩니다. "
            "반면 열차 혼잡은 출퇴근에 쏠려 있어, 노인 이용과 혼잡 피크의 시간대가 "
            "완전히 겹치지는 않습니다 → **시간대 차등 정책**의 근거가 됩니다."
        )
        st.dataframe(f1, use_container_width=True, hide_index=True)

    # ── 탭2: 역세권 시설 ──
    with tabs[1]:
        st.subheader("② 왜 타는가 — 역 주변 시설 유형과 노인 수요")
        f2 = f2_facility()
        fig = px.bar(f2, x="역평균_노인이용", y="시설유형", orientation="h",
                     color="시설유형", text="역평균_노인이용")
        fig.update_traces(texttemplate="%{text:,.0f}", textposition="outside")
        fig.update_layout(showlegend=False, height=380, yaxis=dict(title=""),
                          margin=dict(t=20))
        st.plotly_chart(fig, use_container_width=True)
        top_fac = f2.iloc[0]["시설유형"]
        st.info(
            f"**핵심:** **{top_fac}** 인접 역의 노인 평균 이용이 가장 높습니다. "
            "병원·복지시설·전통시장 등 **생활밀착형 목적지**가 노인 이동 수요의 핵심 동인이며, "
            "이런 역은 단순 혼잡 관리가 아니라 **접근성 보장**의 관점이 필요합니다."
        )
        st.dataframe(f2, use_container_width=True, hide_index=True)

    # ── 탭3: 수요 핫스팟(지도) ──
    with tabs[2]:
        st.subheader("③ 어디서 타는가 — 노인 이용 상위 역 지도")
        top_n = st.slider("표시할 상위 역 수", 5, 30, 15, key="hot_n")
        f3 = f3_hotspots(top_n)
        mapped = f3.dropna(subset=["lat", "lon"])
        col_map, col_tbl = st.columns([3, 2])
        with col_map:
            if not mapped.empty:
                st.map(mapped.rename(columns={"lat": "latitude", "lon": "longitude"}),
                       size="노인_연간이용", color="#C0392B")
            else:
                st.warning("좌표 매칭된 역이 없습니다.")
        with col_tbl:
            st.dataframe(
                f3[["역명", "노인_연간이용"]], use_container_width=True, hide_index=True,
                column_config={"노인_연간이용": st.column_config.NumberColumn(format="%d")},
            )
        miss = int(f3["lat"].isna().sum())
        if miss:
            st.caption(f"※ 좌표 정보가 없는 역 {miss}곳은 지도에서 제외되었습니다.")

    # ── 탭4: 정책충돌 핫스팟 ──
    with tabs[3]:
        st.subheader("④ 어디에 개입할까 — 노인↑ & 혼잡↑ 동시 발생 역")
        f4 = f4_conflict()
        thr = st.slider("혼잡도 기준선", 80, 130, 95, 5, key="conf_thr",
                        help="이 값 이상을 '혼잡 심각'으로 봅니다.")
        med_use = f4["노인_피크승차"].median()
        fig = px.scatter(
            f4, x="피크혼잡", y="노인_피크승차", hover_name="역명",
            color=(f4["피크혼잡"] >= thr).map({True: "혼잡 심각", False: "보통"}),
            color_discrete_map={"혼잡 심각": "#C0392B", "보통": "#95A5A6"},
        )
        fig.add_vline(x=thr, line_dash="dash", line_color="#C0392B")
        fig.add_hline(y=med_use, line_dash="dot", line_color="#7F8C8D")
        fig.update_layout(height=440, legend_title="", margin=dict(t=20),
                          xaxis_title="피크 혼잡도", yaxis_title="노인 피크 승차(연간)")
        st.plotly_chart(fig, use_container_width=True)

        conflict = (f4[(f4["피크혼잡"] >= thr) & (f4["노인_피크승차"] >= med_use)]
                    .sort_values("노인_피크승차", ascending=False))
        st.markdown(f"**우상단(노인 多 + 혼잡 심각) 역: {len(conflict)}곳**")
        st.dataframe(conflict.head(12), use_container_width=True, hide_index=True)
        st.info(
            "오른쪽 위에 위치한 역일수록 **노인 무임승차와 혼잡 부담이 정면충돌**합니다. "
            "이런 역은 시간대 안내·동선 분리·우대 환승 등 **선별적 개입의 1순위** 후보입니다."
        )

    # ── 탭5: 호선별 부담 ──
    with tabs[4]:
        st.subheader("⑤ 누가 비용을 지나 — 호선별 노인 이용·혼잡")
        st.caption("※ 원본 데이터의 호선 분류 오류(5~8호선이 2호선으로 표기됨)를 역번호 기준으로 교정했습니다.")
        fig = go.Figure()
        fig.add_bar(x=f5["호선"], y=f5["노인_연간이용_합계"],
                    name="노인 연간이용 합계", marker_color="#2874A6")
        fig.add_scatter(x=f5["호선"], y=f5["노선평균_피크혼잡"], name="평균 피크혼잡",
                        yaxis="y2", mode="lines+markers", marker_color="#E67E22")
        fig.update_layout(
            yaxis=dict(title="노인 연간이용 합계"),
            yaxis2=dict(title="평균 피크혼잡", overlaying="y", side="right"),
            legend=dict(orientation="h", y=1.12), height=420, margin=dict(t=40),
        )
        st.plotly_chart(fig, use_container_width=True)
        st.info(
            "**핵심:** 절대 이용량은 **2호선**이 가장 크지만, **역당 평균 이용**은 "
            "역 수가 적고 거점성이 강한 **1호선**이 가장 높습니다. "
            "이용량과 혼잡이 함께 높은 노선이 **재정·혼잡 부담을 동시에** 집니다."
        )
        st.dataframe(f5, use_container_width=True, hide_index=True)

    # ── 탭6: AI 정책 자문 ──
    with tabs[5]:
        st.subheader("🤖 AI 정책 자문 (Gemini)")
        st.markdown(
            "위 5가지 분석 결과를 **그대로 근거로 삼아** Gemini가 정책 제언 초안을 작성합니다."
        )
        key = get_api_key()
        if not key:
            st.warning("왼쪽 사이드바에서 Gemini API 키를 입력하면 자문을 생성할 수 있습니다.")
        else:
            if st.button("📝 정책 자문 생성하기", type="primary"):
                with st.spinner("Gemini가 분석 결과를 검토하는 중..."):
                    try:
                        advice = generate_advice(key, build_context())
                        st.session_state["advice"] = advice
                    except Exception as e:
                        st.error(f"자문 생성 중 오류가 발생했습니다: {e}")
            if st.session_state.get("advice"):
                st.markdown("---")
                st.markdown(st.session_state["advice"])

        with st.expander("AI에게 전달되는 분석 요약 데이터 보기"):
            st.code(build_context(), language="text")


if __name__ == "__main__":
    main()
