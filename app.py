from __future__ import annotations

import html
import uuid

import folium
import streamlit as st
from streamlit_folium import st_folium

import db
import routing
from routing import CostParams, KIND_LABELS

st.set_page_config(page_title="가까운 공공화장실 찾기", page_icon="🚻", layout="wide")

DEFAULT_START = (37.5663, 126.9779)
GRID_DEG = 0.005
SEARCH_RADIUS_M = 1500
GRAPH_DIST_M = SEARCH_RADIUS_M + 500

SEGMENT_COLORS = {
    routing.KIND_WALK: "#2563eb",
    routing.KIND_CROSSWALK: "#dc2626",
    routing.KIND_CROSSWALK_UNSIG: "#f59e0b",
    routing.KIND_ALLEY_CROSS: "#10b981",
    routing.KIND_OVERPASS: "#9333ea",
    routing.KIND_UNDERPASS: "#92400e",
    routing.KIND_STEPS: "#db2777",
}

ss = st.session_state
ss.setdefault("start", DEFAULT_START)
ss.setdefault("reporter_id", str(uuid.uuid4()))
ss.setdefault("last_click", None)
ss.setdefault("reg_point", None)
ss.setdefault("reg_last_click", None)


def grid_center(lat: float, lon: float) -> tuple[float, float]:
    return round(round(lat / GRID_DEG) * GRID_DEG, 6), round(round(lon / GRID_DEG) * GRID_DEG, 6)


@st.cache_resource(show_spinner="보행 네트워크를 만드는 중… (지역별 첫 실행만 오래 걸려요)", max_entries=8)
def get_graph(center_lat: float, center_lon: float, dist_m: int, corner_mode: bool):
    crosswalks = []
    if corner_mode:
        try:
            crosswalks = db.fetch_crosswalks_near(center_lat, center_lon, dist_m * 1.5)
        except Exception:
            crosswalks = []
    G = routing.build_walk_graph(center_lat, center_lon, dist_m, crosswalks=crosswalks, corner_mode=corner_mode)
    return G, routing.EdgeSnapper(G), len(crosswalks)


@st.cache_data(ttl=60, show_spinner=False)
def get_toilets(lat: float, lon: float, radius_m: float) -> list[dict]:
    return db.fetch_toilets_near(lat, lon, radius_m)


def refresh_toilets() -> None:
    get_toilets.clear()
    ss.pop("route_cache", None)


def toilet_popup(t: dict) -> str:
    e = html.escape
    flag = (
        f"<div style='color:#b91c1c;font-weight:700'>⚠️ 신고가 많은 공공화장실 ({t['report_count']}건)</div>"
        if t["flagged"]
        else (f"<div style='color:#6b7280'>신고 {t['report_count']}건</div>" if t["report_count"] else "")
    )
    src = {"public": "공공데이터", "osm": "OpenStreetMap", "user": "사용자 등록"}[t["source"]]
    extras = []
    if t.get("has_disabled"):
        extras.append("♿ 장애인 화장실")
    if t.get("has_diaper"):
        extras.append("🍼 기저귀교환대")
    if t.get("is_unisex"):
        extras.append("남녀공용")
    return (
        f"<b>{e(t['name'])}</b><br>"
        f"{e(t.get('address') or '')}<br>"
        f"개방시간: {e(t.get('open_hours') or '정보 없음')}<br>"
        f"{' · '.join(extras)}<br>"
        f"<span style='color:#6b7280'>출처: {src}"
        f"{' / ' + e(t['created_by']) if t.get('created_by') else ''}</span>"
        f"{flag}"
    )


def add_toilet_markers(m: folium.Map, toilets: list[dict], highlight_ids: set = frozenset()) -> None:
    for t in toilets:
        if t["flagged"]:
            color, icon = "red", "exclamation-triangle"
            tip = f"⚠️ 신고가 많은 공공화장실 · {t['name']}"
        elif t["source"] == "user":
            color, icon, tip = "purple", "user", t["name"]
        else:
            color, icon, tip = ("green" if t["id"] in highlight_ids else "cadetblue"), "info-sign", t["name"]
        folium.Marker(
            [t["lat"], t["lon"]],
            tooltip=html.escape(tip),
            popup=folium.Popup(toilet_popup(t), max_width=280),
            icon=folium.Icon(color=color, icon=icon, prefix="fa" if icon != "info-sign" else "glyphicon"),
        ).add_to(m)


def draw_route(m: folium.Map, r: routing.RouteResult, best: bool) -> None:
    if not best:
        folium.PolyLine(r.coords, color="#6b7280", weight=4, opacity=0.6, dash_array="6 8").add_to(m)
        return
    for seg in r.segments:
        folium.PolyLine(
            seg["coords"],
            color=SEGMENT_COLORS.get(seg["kind"], "#2563eb"),
            weight=7,
            opacity=0.9,
            tooltip=KIND_LABELS.get(seg["kind"], ""),
        ).add_to(m)
    folium.PolyLine(r.coords[:2], color="#2563eb", weight=4, dash_array="4 6").add_to(m)
    folium.PolyLine(r.coords[-2:], color="#2563eb", weight=4, dash_array="4 6").add_to(m)


def legend_html() -> str:
    items = "".join(
        f"<span style='display:inline-block;margin-right:12px'>"
        f"<span style='display:inline-block;width:18px;height:5px;background:{c};vertical-align:middle'></span> "
        f"{KIND_LABELS[k]}</span>"
        for k, c in SEGMENT_COLORS.items()
    )
    return f"<div style='font-size:0.9rem'>{items}</div>"


with st.sidebar:
    st.header("📍 출발지")
    st.caption("지도를 클릭하면 출발지가 바뀝니다.")
    try:
        from streamlit_js_eval import get_geolocation

        if st.checkbox("브라우저 위치 사용 (GPS)"):
            loc = get_geolocation()
            if loc and "coords" in loc:
                new = (loc["coords"]["latitude"], loc["coords"]["longitude"])
                if new != ss.start:
                    ss.start = new
    except ImportError:
        pass

    c1, c2 = st.columns(2)
    lat_in = c1.number_input("위도", value=float(ss.start[0]), format="%.6f")
    lon_in = c2.number_input("경도", value=float(ss.start[1]), format="%.6f")
    if st.button("이 좌표로 설정", width="stretch"):
        ss.start = (lat_in, lon_in)

    st.header("⏱️ 비용(시간) 설정")
    corner_mode = st.checkbox(
        "블럭 모서리 그래프 사용", value=True,
        help="교차로를 블럭 모서리 노드로 나눠 '길 건너기'를 엣지로 표현합니다. 끄면 OSM 중심선 그래프 그대로 사용.",
    )
    speed_kmh = st.slider("보행 속도 (km/h)", 2.0, 6.0, 4.5, 0.1)
    cross_s = st.slider("신호 횡단보도 페널티 (초)", 0, 180, 45, 5, help="평균 신호 대기 + 횡단")
    unsig_s = st.slider("비신호 횡단보도 페널티 (초)", 0, 120, 15, 5, help="좌우 확인 + 횡단")
    alley_s = st.slider("골목 횡단 페널티 (초)", 0, 60, 5, 1, help="이면도로·골목길을 건너는 시간")
    over_s = st.slider("육교 페널티 (초)", 0, 300, 75, 5, help="계단 오르내리기 시간")
    under_s = st.slider("지하보도 페널티 (초)", 0, 300, 60, 5)
    stairs_f = st.slider("계단 시간 배수", 1.0, 4.0, 2.0, 0.1)
    k = st.slider("후보 화장실 수", 1, 5, 3)
    exclude_flagged = st.checkbox("신고 많은 화장실은 길찾기에서 제외", value=False)

params = CostParams(
    walk_speed_mps=speed_kmh / 3.6,
    crosswalk_penalty_s=cross_s,
    unsignalized_crosswalk_penalty_s=unsig_s,
    alley_cross_penalty_s=alley_s,
    overpass_penalty_s=over_s,
    underpass_penalty_s=under_s,
    stairs_factor=stairs_f,
)

st.title("🚻 가까운 공공화장실 최단시간 길찾기")

start_lat, start_lon = ss.start
try:
    toilets = get_toilets(start_lat, start_lon, SEARCH_RADIUS_M)
except Exception as exc:
    st.error(f"DB 연결 실패: {exc}")
    st.stop()

tab_route, tab_add, tab_report = st.tabs(["🧭 길찾기", "➕ 화장실 등록", "🚩 잘못된 정보 신고"])

with tab_route:
    candidates = [t for t in toilets if not (exclude_flagged and t["flagged"])]
    results: list[routing.RouteResult] = []
    if not candidates:
        st.warning(f"반경 {SEARCH_RADIUS_M/1000:.1f}km 안에 등록된 화장실이 없습니다. 직접 등록해 주세요!")
    else:
        cache_key = (round(start_lat, 6), round(start_lon, 6), params, k, exclude_flagged, len(candidates), corner_mode)
        if ss.get("route_cache", (None,))[0] == cache_key:
            results, n_cw = ss.route_cache[1]
        else:
            try:
                G, snapper, n_cw = get_graph(*grid_center(start_lat, start_lon), GRAPH_DIST_M, corner_mode)
                with st.spinner("다익스트라로 최단시간 경로 계산 중…"):
                    results = routing.dijkstra_nearest_toilets(
                        G, snapper, start_lat, start_lon, candidates, params=params, k=k
                    )
                ss.route_cache = (cache_key, (results, n_cw))
            except Exception as exc:
                st.error(f"경로 계산 실패: {exc}")
                n_cw = 0
        if corner_mode:
            if n_cw:
                st.caption(f"🚸 이 지역 횡단보도 데이터 {n_cw:,}개를 반영했습니다. 횡단보도가 없는 큰길은 건너지 않습니다.")
            else:
                st.caption(
                    "🚸 이 지역에는 횡단보도 데이터가 없어 큰길 교차로 횡단을 모두 '신호 횡단보도'로 가정했습니다. "
                    "`load_public_data.py crosswalk` 로 전국횡단보도표준데이터를 적재하면 더 정확해집니다."
                )

    m = folium.Map(location=[start_lat, start_lon], zoom_start=16, tiles="OpenStreetMap")
    for i, r in reversed(list(enumerate(results))):
        draw_route(m, r, best=(i == 0))
    add_toilet_markers(m, toilets, highlight_ids={r.toilet["id"] for r in results})
    folium.Marker(
        [start_lat, start_lon], tooltip="출발지", icon=folium.Icon(color="black", icon="street-view", prefix="fa")
    ).add_to(m)

    col_map, col_list = st.columns([3, 2])
    with col_map:
        out = st_folium(m, key="route_map", height=580, use_container_width=True, returned_objects=["last_clicked"])
        st.markdown(legend_html(), unsafe_allow_html=True)
        click = (out or {}).get("last_clicked")
        if click and click != ss.last_click:
            ss.last_click = click
            ss.start = (click["lat"], click["lng"])
            st.rerun()

    with col_list:
        if results:
            st.subheader("가장 빨리 갈 수 있는 화장실")
            for i, r in enumerate(results):
                t = r.toilet
                mins = r.total_time_s / 60
                badge = " ⚠️ **신고가 많은 공공화장실**" if t["flagged"] else ""
                with st.container(border=True):
                    st.markdown(f"**{i + 1}. {html.escape(t['name'])}**{badge}")
                    c = r.counts
                    st.markdown(
                        f"⏱️ 약 **{mins:.1f}분** · 🚶 {r.total_length_m:.0f}m  \n"
                        f"횡단보도 {r.crosswalk_count}회"
                        f" (신호 {c[routing.KIND_CROSSWALK]} · 비신호 {c[routing.KIND_CROSSWALK_UNSIG]}) · "
                        f"골목 횡단 {c[routing.KIND_ALLEY_CROSS]}회 · "
                        f"육교 {c[routing.KIND_OVERPASS]}회 · 지하보도 {c[routing.KIND_UNDERPASS]}회"
                    )
                    if t.get("address"):
                        st.caption(t["address"])
                    if t.get("open_hours"):
                        st.caption(f"개방시간: {t['open_hours']}")
            st.caption("1순위 경로는 색으로 구간을 표시하고, 나머지 후보는 회색 점선으로 표시합니다.")
        elif candidates:
            st.info("보행 네트워크로 연결된 화장실을 찾지 못했습니다. 출발지를 바꿔 보세요.")

with tab_add:
    st.subheader("미등록 공공화장실 등록")
    st.caption("지도에서 화장실 위치를 클릭한 뒤 정보를 입력하세요.")
    center = ss.reg_point or ss.start
    m2 = folium.Map(location=list(center), zoom_start=17)
    add_toilet_markers(m2, toilets)
    if ss.reg_point:
        folium.Marker(ss.reg_point, tooltip="등록할 위치", icon=folium.Icon(color="orange", icon="plus", prefix="fa")).add_to(m2)
    out2 = st_folium(m2, key="reg_map", height=420, use_container_width=True, returned_objects=["last_clicked"])
    click2 = (out2 or {}).get("last_clicked")
    if click2 and click2 != ss.reg_last_click:
        ss.reg_last_click = click2
        ss.reg_point = (click2["lat"], click2["lng"])
        st.rerun()

    if not ss.reg_point:
        st.info("먼저 지도를 클릭해 위치를 선택해 주세요.")
    else:
        rlat, rlon = ss.reg_point
        st.write(f"선택한 위치: `{rlat:.6f}, {rlon:.6f}`")
        nearby = [t for t in get_toilets(rlat, rlon, 30)]
        if nearby:
            st.warning(
                "30m 안에 이미 등록된 화장실이 있습니다: "
                + ", ".join(f"{t['name']} ({t['dist_m']:.0f}m)" for t in nearby[:3])
            )
        with st.form("add_toilet", clear_on_submit=True):
            name = st.text_input("화장실 이름 *", max_chars=100, placeholder="예) ○○공원 화장실")
            address = st.text_input("주소 (선택)", max_chars=200)
            hours = st.text_input("개방시간 (선택)", max_chars=100, placeholder="예) 24시간 / 06:00~22:00")
            c1, c2, c3 = st.columns(3)
            unisex = c1.checkbox("남녀공용")
            disabled = c2.checkbox("장애인 화장실")
            diaper = c3.checkbox("기저귀교환대")
            note = st.text_area("메모 (선택)", max_chars=500, placeholder="건물 2층, 비밀번호 없음 등")
            nickname = st.text_input("닉네임 (선택)", max_chars=30)
            confirm_dup = st.checkbox("근처 화장실과 다른 화장실이 맞습니다") if nearby else True
            submitted = st.form_submit_button("등록하기", type="primary")
        if submitted:
            if not name.strip():
                st.error("화장실 이름을 입력해 주세요.")
            elif not confirm_dup:
                st.error("근처에 이미 등록된 화장실이 있습니다. 다른 화장실이 맞다면 확인란을 체크해 주세요.")
            else:
                try:
                    new_id = db.add_user_toilet(
                        name=name, lat=rlat, lon=rlon, address=address, open_hours=hours,
                        is_unisex=unisex, has_disabled=disabled, has_diaper=diaper,
                        note=note, created_by=nickname,
                    )
                    refresh_toilets()
                    ss.reg_point = None
                    st.success(f"등록되었습니다! (id={new_id}) 길찾기에 바로 반영됩니다.")
                except Exception as exc:
                    st.error(f"등록 실패: {exc}")

with tab_report:
    st.subheader("잘못된 화장실 정보 신고")
    st.caption(
        f"신고가 {db.REPORT_THRESHOLD}건 이상 쌓이면 지도에 '⚠️ 신고가 많은 공공화장실'로 표시됩니다. "
        "같은 화장실은 한 번만 신고할 수 있어요."
    )
    if not toilets:
        st.info("출발지 주변에 화장실이 없습니다.")
    else:
        options = {
            t["id"]: f"{t['name']} · {t['dist_m']:.0f}m · 신고 {t['report_count']}건"
            + (" ⚠️" if t["flagged"] else "")
            for t in toilets
        }
        with st.form("report", clear_on_submit=True):
            tid = st.selectbox("신고할 화장실 (출발지에서 가까운 순)", list(options), format_func=options.get)
            reason = st.selectbox("신고 사유", db.REPORT_REASONS)
            detail = st.text_area("상세 내용 (선택)", max_chars=500)
            sent = st.form_submit_button("신고하기", type="primary")
        if sent:
            try:
                ok, msg = db.add_report(tid, reason, ss.reporter_id, detail)
                (st.success if ok else st.warning)(msg)
                if ok:
                    refresh_toilets()
            except Exception as exc:
                st.error(f"신고 실패: {exc}")
