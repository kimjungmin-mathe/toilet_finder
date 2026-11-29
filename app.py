import html

import folium
import streamlit as st
from streamlit_folium import st_folium

import db
import load_data
import routing

st.set_page_config(page_title="가까운 공공화장실 찾기",
                   page_icon="🚻", layout="wide")

PLACES = {
    "의정부역": (37.7385, 127.0459),
    "수원역": (37.2664, 127.0001),
    "성남 야탑역": (37.4113, 127.1286),
    "고양 정발산역": (37.6597, 126.7733),
    "부산역 (OSM 보충 예시)": (35.1151, 129.0422),
}
KIND_NAMES = {
    "signal": "신호 횡단보도",
    "nosignal": "비신호 횡단보도",
    "nocross": "횡단보도 정보 없는 큰길",
    "overpass": "육교",
    "underpass": "지하보도",
}
KIND_COLORS = {
    "signal": "red",
    "nosignal": "orange",
    "nocross": "black",
    "overpass": "purple",
    "underpass": "brown",
}
REASONS = ["화장실이 존재하지 않음", "폐쇄/이용 불가",
           "위치가 잘못 표시됨", "개방시간이 다름", "기타"]


@st.cache_resource(show_spinner="CSV를 DB에 넣는 중 (1~2분)")
def prepare_db():
    return load_data.load_if_empty()


@st.cache_data(ttl=60)
def get_toilets(lat, lon):
    return db.get_toilets(lat, lon, 1.0)


@st.cache_data(ttl=86400, show_spinner="OSM 화장실을 찾는 중…")
def add_osm_toilets(lat, lon):
    rows = routing.get_osm_toilets(lat, lon)
    if len(rows) > 0:
        db.add_osm_toilets(rows)
    return len(rows)


@st.cache_resource(show_spinner="도로망을 받는 중…", max_entries=3)
def get_road_graph(lat, lon):
    G = routing.get_road_graph(lat, lon)
    crosswalks = db.get_crosswalks(lat, lon, 2.0)
    marks = routing.match_crosswalks(G, crosswalks)
    return G, marks


@st.cache_resource(show_spinner="그래프 만드는 중…", max_entries=3)
def get_corner_graph(lat, lon, speed, signal):
    G, marks = get_road_graph(lat, lon)
    cost = dict(routing.DEFAULT_COST)
    cost["speed"] = speed
    cost["signal"] = signal
    return routing.build_corner_graph(G, marks, cost)


def toilet_color(t):
    if t["flagged"]:
        return "red"
    if t["source"] == "user":
        return "purple"
    if t["source"] == "osm":
        return "gray"
    return "green"


def toilet_popup(t):
    lines = ["<b>" + html.escape(t["name"]) + "</b>"]
    lines.append(html.escape(t["category"] or ""))
    if t["flagged"]:
        lines.append("⚠️ <b>신고가 많은 공공화장실</b>")
    if t["address"]:
        lines.append(html.escape(t["address"]))
    if t["open_hours"]:
        lines.append("개방시간: " + html.escape(t["open_hours"]))
    male, female = t["disabled_male"], t["disabled_female"]
    if male > 0 or female > 0:
        lines.append(f"♿ 장애인 화장실 (남 {male} · 여 {female})")
    lines.append(f"신고 {t['reports']}건")
    return "<br>".join(lines)


prepare_db()

ss = st.session_state
if "start" not in ss:
    ss.start = PLACES["의정부역"]
    ss.last_click = None
    ss.reported = []
    ss.picked = None
    ss.message = None

with st.sidebar:
    st.header("설정")
    place = st.selectbox("출발지 바로가기", list(PLACES))
    if st.button("이 장소로 이동"):
        ss.start = PLACES[place]
        ss.picked = None
    st.caption("지도를 클릭해도 출발지가 바뀝니다.")
    speed_kmh = st.slider("걷는 속도 (km/h)", 3.0, 6.0, 4.5, 0.5)
    signal = st.slider("신호 대기 시간 (초)", 0, 120, 45, 5)
    k = st.slider("찾을 화장실 수", 1, 5, 3)
    skip_flagged = st.checkbox("신고 많은 화장실 제외", True)

st.title("🚻 가까운 공공화장실 찾기")

lat, lon = ss.start
center_lat, center_lon = round(lat, 2), round(lon, 2)

toilets = get_toilets(lat, lon)
public = [t for t in toilets if t["source"] != "osm"]
if len(public) < 3:
    add_osm_toilets(center_lat, center_lon)
    get_toilets.clear()
    toilets = get_toilets(lat, lon)

candidates = []
for t in toilets:
    if skip_flagged and t["flagged"]:
        continue
    candidates.append(t)

speed = speed_kmh / 3.6
graph = get_corner_graph(center_lat, center_lon, speed, signal)
routes = routing.find_routes(graph, (lat, lon), candidates, k)

left, right = st.columns([3, 2])

with left:
    m = folium.Map(location=[lat, lon], zoom_start=16)
    icon = folium.Icon(color="blue", icon="user")
    folium.Marker([lat, lon], tooltip="출발지", icon=icon).add_to(m)
    for t in toilets:
        folium.Marker(
            [t["lat"], t["lon"]],
            tooltip=html.escape(t["name"]),
            popup=folium.Popup(toilet_popup(t), max_width=260),
            icon=folium.Icon(color=toilet_color(t), icon="info-sign"),
        ).add_to(m)
    for i in range(len(routes) - 1, 0, -1):
        folium.PolyLine(routes[i]["points"], color="gray", weight=4,
                        dash_array="6 8").add_to(m)
    if len(routes) > 0:
        best = routes[0]
        folium.PolyLine(best["points"], color="#2563eb",
                        weight=7).add_to(m)
        for p, kind in best["crossings"]:
            color = KIND_COLORS[kind]
            folium.CircleMarker(p, radius=7, color=color, fill=True,
                                fill_color=color,
                                tooltip=KIND_NAMES[kind]).add_to(m)

    out = st_folium(m, height=560, use_container_width=True,
                    returned_objects=["last_clicked"], key="map")
    click = out.get("last_clicked") if out else None
    if click and click != ss.last_click:
        ss.last_click = click
        ss.start = (click["lat"], click["lng"])
        ss.picked = ss.start
        st.rerun()

with right:
    st.subheader("가장 빨리 갈 수 있는 화장실")
    if len(candidates) == 0 and len(toilets) > 0:
        st.warning("주변 화장실이 모두 신고가 많아 제외됐습니다.")
    elif len(routes) == 0:
        st.warning("1km 안에서 갈 수 있는 화장실을 찾지 못했습니다.")
    for i in range(len(routes)):
        r = routes[i]
        t = r["toilet"]
        minutes = r["seconds"] / 60
        st.markdown(f"**{i + 1}. {t['name']}** — {minutes:.1f}분")
        names = [KIND_NAMES[kind] for p, kind in r["crossings"]]
        if names:
            st.caption("건너는 곳: " + ", ".join(names))
        else:
            st.caption("길을 건너지 않아요")
    st.caption("🟢 공공데이터 · 🟣 사용자 등록 · ⚪ OSM · 🔴 신고 많음")

    tab1, tab2 = st.tabs(["➕ 화장실 등록", "🚩 잘못된 정보 신고"])
    with tab1:
        if ss.message:
            st.success(ss.message)
            ss.message = None
        if ss.picked is None:
            st.info("먼저 지도에서 화장실 위치를 클릭하세요.")
        else:
            reg_lat, reg_lon = ss.picked
            st.write(f"클릭한 위치 ({reg_lat:.5f}, {reg_lon:.5f})")
            name = st.text_input("화장실 이름", max_chars=50)
            hours = st.text_input("개방시간 (예: 09:00~18:00)")
            disabled = st.checkbox("장애인 화장실 있음")
            if st.button("등록하기"):
                if name.strip() == "":
                    st.error("화장실 이름을 입력해 주세요.")
                else:
                    db.add_toilet(name.strip(), reg_lat, reg_lon,
                                  hours.strip(), disabled)
                    get_toilets.clear()
                    ss.picked = None
                    ss.message = "등록했습니다!"
                    st.rerun()
    with tab2:
        if len(toilets) == 0:
            st.write("주변에 신고할 화장실이 없습니다.")
        else:
            options = {}
            for t in toilets:
                label = f"{t['name']} (#{t['id']})"
                options[label] = t["id"]
            choice = st.selectbox("화장실", list(options))
            reason = st.selectbox("신고 사유", REASONS)
            if st.button("신고하기"):
                toilet_id = options[choice]
                if toilet_id in ss.reported:
                    st.warning("이미 신고한 화장실입니다.")
                else:
                    db.add_report(toilet_id, reason)
                    ss.reported.append(toilet_id)
                    get_toilets.clear()
                    st.success("신고했습니다.")

st.caption("데이터: 경기도 공중화장실 현황(제공표준) · "
           "전국횡단보도표준데이터 · © OpenStreetMap contributors")
