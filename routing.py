from __future__ import annotations

import heapq
import itertools
import math
from collections import defaultdict
from dataclasses import dataclass, field

import networkx as nx
from shapely.geometry import LineString, Point
from shapely.ops import substring
from shapely.strtree import STRtree

PED_HIGHWAYS = {"footway", "steps", "path", "pedestrian", "cycleway", "corridor", "bridleway"}
MAJOR_HIGHWAYS = {
    "motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link",
    "secondary", "secondary_link", "tertiary", "tertiary_link",
}
FALSY_TAGS = {None, "", "no", "false", "0"}
UNSIGNALIZED_CROSSING = {"uncontrolled", "marked", "zebra", "unmarked", "no", "informal", "island"}

KIND_WALK = "walk"
KIND_STEPS = "steps"
KIND_CROSSWALK = "crosswalk"
KIND_CROSSWALK_UNSIG = "crosswalk_unsig"
KIND_ALLEY_CROSS = "alley_cross"
KIND_OVERPASS = "overpass"
KIND_UNDERPASS = "underpass"
KIND_CONNECT = "connect"

KIND_LABELS = {
    KIND_WALK: "보행로",
    KIND_CROSSWALK: "신호 횡단보도",
    KIND_CROSSWALK_UNSIG: "비신호 횡단보도",
    KIND_ALLEY_CROSS: "골목 횡단",
    KIND_OVERPASS: "육교",
    KIND_UNDERPASS: "지하보도",
    KIND_STEPS: "계단",
}
CROSSWALK_KINDS = {KIND_CROSSWALK, KIND_CROSSWALK_UNSIG}
PENALTY_KINDS = CROSSWALK_KINDS | {KIND_ALLEY_CROSS, KIND_OVERPASS, KIND_UNDERPASS}
SNAPPABLE_KINDS = {KIND_WALK, KIND_STEPS}


@dataclass(frozen=True)
class CostParams:
    walk_speed_mps: float = 1.25
    crosswalk_penalty_s: float = 45.0
    unsignalized_crosswalk_penalty_s: float = 15.0
    alley_cross_penalty_s: float = 5.0
    overpass_penalty_s: float = 75.0
    underpass_penalty_s: float = 60.0
    stairs_factor: float = 2.0

    def penalty(self, kind: str) -> float:
        return {
            KIND_CROSSWALK: self.crosswalk_penalty_s,
            KIND_CROSSWALK_UNSIG: self.unsignalized_crosswalk_penalty_s,
            KIND_ALLEY_CROSS: self.alley_cross_penalty_s,
            KIND_OVERPASS: self.overpass_penalty_s,
            KIND_UNDERPASS: self.underpass_penalty_s,
        }.get(kind, 0.0)


def _as_set(val) -> set[str]:
    if val is None:
        return set()
    if isinstance(val, float) and math.isnan(val):
        return set()
    if isinstance(val, (list, tuple, set)):
        return {str(v).lower() for v in val}
    return {str(val).lower()}


def _truthy(val) -> bool:
    return bool(_as_set(val) - FALSY_TAGS)


def road_class(data: dict) -> str:
    hw = _as_set(data.get("highway"))
    if hw & MAJOR_HIGHWAYS:
        return "major"
    if hw and hw <= PED_HIGHWAYS:
        return "ped"
    if hw & PED_HIGHWAYS and not (hw - PED_HIGHWAYS):
        return "ped"
    return "minor"


def classify_edge(data: dict) -> str:
    hw = _as_set(data.get("highway"))
    fw = _as_set(data.get("footway"))
    is_ped = bool(hw & PED_HIGHWAYS)
    if is_ped and _truthy(data.get("bridge")):
        return KIND_OVERPASS
    if is_ped and _truthy(data.get("tunnel")):
        return KIND_UNDERPASS
    if "crossing" in fw or "crossing" in hw or (is_ped and _truthy(data.get("crossing"))):
        if _as_set(data.get("crossing")) & UNSIGNALIZED_CROSSING:
            return KIND_CROSSWALK_UNSIG
        return KIND_CROSSWALK
    if "steps" in hw:
        return KIND_STEPS
    return KIND_WALK


def _node_crossing_tag(attrs: dict) -> tuple[bool, bool]:
    hw = _as_set(attrs.get("highway"))
    cr = _as_set(attrs.get("crossing"))
    if "traffic_signals" in hw or "traffic_signals" in cr:
        return True, True
    if "crossing" in hw or (cr - FALSY_TAGS):
        return True, not bool(cr & UNSIGNALIZED_CROSSING) and bool(cr)
    return False, False


def _special_group(data: dict, kind: str):
    if kind not in PENALTY_KINDS:
        return None
    osmid = data.get("osmid")
    if isinstance(osmid, (list, tuple, set)):
        osmid = tuple(sorted(map(str, osmid)))
    return (kind, osmid)


def annotate_graph(G: nx.MultiDiGraph) -> nx.MultiDiGraph:
    for _, _, _, data in G.edges(keys=True, data=True):
        kind = classify_edge(data)
        data["kind"] = kind
        data["group"] = _special_group(data, kind)
        data.setdefault("length", 0.0)
    return G


def edge_cost(data: dict, current_group, params: CostParams) -> float:
    t = float(data["length"]) / params.walk_speed_mps
    kind = data["kind"]
    if kind == KIND_STEPS:
        t *= params.stairs_factor
    group = data["group"]
    if group is not None and group != current_group:
        t += params.penalty(kind)
    return t


def _next_group(data: dict, current_group):
    return current_group if data["kind"] == KIND_CONNECT else data["group"]


class LocalProj:
    def __init__(self, lat0: float, lon0: float):
        self.lat0, self.lon0 = lat0, lon0
        self.kx = 111_320.0 * math.cos(math.radians(lat0))
        self.ky = 110_540.0

    @classmethod
    def for_graph(cls, G) -> "LocalProj":
        ys = [d["y"] for _, d in G.nodes(data=True)]
        xs = [d["x"] for _, d in G.nodes(data=True)]
        return cls(sum(ys) / len(ys), sum(xs) / len(xs))

    def xy(self, lat: float, lon: float) -> tuple[float, float]:
        return ((lon - self.lon0) * self.kx, (lat - self.lat0) * self.ky)

    def latlon(self, x: float, y: float) -> tuple[float, float]:
        return (self.lat0 + y / self.ky, self.lon0 + x / self.kx)

    def line_to_lonlat(self, coords) -> LineString:
        return LineString([(lambda ll: (ll[1], ll[0]))(self.latlon(x, y)) for x, y in coords])


def _node_xy(G, n, proj):
    return proj.xy(G.nodes[n]["y"], G.nodes[n]["x"])


def _edge_line_xy(G, u, v, data, proj) -> LineString:
    ux, uy = _node_xy(G, u, proj)
    vx, vy = _node_xy(G, v, proj)
    geom = data.get("geometry")
    if geom is not None:
        pts = [proj.xy(lat, lon) for lon, lat in geom.coords]
        if math.dist(pts[0], (ux, uy)) > math.dist(pts[-1], (ux, uy)):
            pts.reverse()
        pts[0], pts[-1] = (ux, uy), (vx, vy)
    else:
        pts = [(ux, uy), (vx, vy)]
    return LineString(pts)


def _edge_sig(u, v, data):
    a, b = (u, v) if repr(u) <= repr(v) else (v, u)
    osmid = data.get("osmid")
    if isinstance(osmid, (list, tuple, set)):
        osmid = tuple(sorted(map(str, osmid)))
    return (a, b, str(osmid), round(float(data.get("length", 0.0)), 1))


def _undirected_edges(G, proj) -> dict:
    out = {}
    for u, v, _k, d in G.edges(keys=True, data=True):
        if u == v:
            continue
        sig = _edge_sig(u, v, d)
        if sig not in out:
            out[sig] = {"u": u, "v": v, "data": d, "line": _edge_line_xy(G, u, v, d, proj)}
    return out


def _bearing(coords) -> float:
    x0, y0 = coords[0]
    for x, y in coords[1:]:
        if math.hypot(x - x0, y - y0) > 0.5:
            return math.atan2(y - y0, x - x0)
    x, y = coords[-1]
    return math.atan2(y - y0, x - x0)


def _road_width_m(data: dict, default: float) -> float:
    lanes = _as_set(data.get("lanes"))
    try:
        return max(float(min(lanes, key=float)) * 3.2, 6.0) if lanes else default
    except ValueError:
        return default


def _split_edge(G, e: dict, items: list[tuple[float, dict]], proj) -> None:
    u, v, d, line = e["u"], e["v"], e["data"], e["line"]
    L = line.length
    items = sorted(items, key=lambda x: x[0])
    cuts, cws = [], []
    for s, cw in items:
        if cuts and s - cuts[-1] < 5.0:
            continue
        cuts.append(s)
        cws.append(cw)
    sig = _edge_sig(u, v, d)
    for a, b in ((u, v), (v, u)):
        for key in [k for k, dd in G[a][b].items() if _edge_sig(a, b, dd) == sig] if G.has_edge(a, b) else []:
            G.remove_edge(a, b, key)

    next_id = max((n for n in G.nodes if isinstance(n, int)), default=0) + 1
    chain = [u]
    for s, cw in zip(cuts, cws):
        x, y = line.interpolate(s).coords[0]
        lat, lon = proj.latlon(x, y)
        G.add_node(next_id, x=lon, y=lat, highway="crossing",
                   crossing="traffic_signals" if cw.get("signal") else "uncontrolled")
        chain.append(next_id)
        next_id += 1
    chain.append(v)
    bounds = [0.0, *cuts, L]
    base = {k: val for k, val in d.items() if k != "geometry"}
    for (a, b), (s0, s1) in zip(zip(chain, chain[1:]), zip(bounds, bounds[1:])):
        part = substring(line, s0, s1)
        length = float(d["length"]) * (s1 - s0) / L if L else 0.0
        fwd = proj.line_to_lonlat(part.coords)
        bwd = LineString(list(fwd.coords)[::-1])
        G.add_edge(a, b, **{**base, "length": length, "geometry": fwd})
        G.add_edge(b, a, **{**base, "length": length, "geometry": bwd})


def _apply_crosswalks(G, proj, crosswalks, max_dist=15.0, end_radius=20.0) -> dict:
    marks: dict = {}
    if not crosswalks:
        return marks

    def majors():
        und = _undirected_edges(G, proj)
        lst = [(sig, e) for sig, e in und.items() if road_class(e["data"]) == "major"]
        return lst, (STRtree([e["line"] for _, e in lst]) if lst else None)

    def nearby(tree, lst, p):
        if tree is None:
            return
        for i in tree.query(p.buffer(max_dist)):
            sig, e = lst[int(i)]
            if e["line"].distance(p) <= max_dist:
                yield sig, e

    pts = [(Point(proj.xy(c["lat"], c["lon"])), c) for c in crosswalks]

    lst, tree = majors()
    splits = defaultdict(list)
    for p, cw in pts:
        for sig, e in nearby(tree, lst, p):
            s, L = e["line"].project(p), e["line"].length
            if s > end_radius and L - s > end_radius:
                splits[sig].append((s, cw))
    if splits:
        und = {sig: e for sig, e in lst}
        for sig, items in splits.items():
            _split_edge(G, und[sig], items, proj)

    lst, tree = majors()
    for p, cw in pts:
        for sig, e in nearby(tree, lst, p):
            line = e["line"]
            s, L = line.project(p), line.length
            if (s <= 0.01 or s >= L - 0.01) and line.distance(p) > 3.0:
                continue
            node = e["u"] if s <= L - s else e["v"]
            if min(s, L - s) > end_radius + 1.0:
                continue
            prev = marks.get((node, sig), {"signal": False, "length": None})
            length = cw.get("length_m") or prev["length"]
            marks[(node, sig)] = {"signal": prev["signal"] or bool(cw.get("signal")), "length": length}
    return marks


_KIND_RANK = {KIND_CONNECT: 0, KIND_ALLEY_CROSS: 1, KIND_CROSSWALK_UNSIG: 2, KIND_CROSSWALK: 3}


def build_corner_graph(
    G: nx.MultiDiGraph,
    crosswalks: list[dict] | None = None,
    side_offset_m: float = 4.0,
    unmarked_major: str | bool = "auto",
) -> nx.MultiDiGraph:
    G = G.copy()
    proj = LocalProj.for_graph(G)
    crosswalks = list(crosswalks or [])
    marks = _apply_crosswalks(G, proj, crosswalks)
    allow_unmarked = unmarked_major is True or (unmarked_major == "auto" and not crosswalks)

    und = _undirected_edges(G, proj)
    inc: dict = defaultdict(list)
    for sig, e in und.items():
        cs = list(e["line"].coords)
        inc[e["u"]].append((_bearing(cs), sig))
        inc[e["v"]].append((_bearing(cs[::-1]), sig))

    H = nx.MultiDiGraph()
    H.graph.update(G.graph)
    H.graph["corner_mode"] = True
    H.graph["n_crosswalk_points"] = len(crosswalks)

    nsec: dict = {}
    pos, corner_xy = {}, {}
    for n, lst in inc.items():
        lst.sort()
        d = len(lst)
        nx_, ny_ = _node_xy(G, n, proj)
        if d == 1 and road_class(und[lst[0][1]]["data"]) == "major" and not _node_crossing_tag(G.nodes[n])[0]:
            b, sig = lst[0]
            nsec[n] = 2
            pos[(n, sig)] = 0
            for i, ang in ((0, b + math.pi / 2), (1, b - math.pi / 2)):
                cx, cy = nx_ + side_offset_m * math.cos(ang), ny_ + side_offset_m * math.sin(ang)
                corner_xy[(n, i)] = (cx, cy)
                lat, lon = proj.latlon(cx, cy)
                H.add_node((n, i), x=lon, y=lat, orig=n)
            continue
        nsec[n] = d
        for i, (b, sig) in enumerate(lst):
            pos[(n, sig)] = i
            theta = ((lst[(i + 1) % d][0] - b) % (2 * math.pi)) if d > 1 else 2 * math.pi
            theta = theta or 2 * math.pi
            mid = b + theta / 2
            r = min(side_offset_m / max(math.sin(theta / 2), 1e-6), 3 * side_offset_m)
            cx, cy = nx_ + r * math.cos(mid), ny_ + r * math.sin(mid)
            corner_xy[(n, i)] = (cx, cy)
            lat, lon = proj.latlon(cx, cy)
            H.add_node((n, i), x=lon, y=lat, orig=n)

    def add_both(a, b, line_xy_coords, attrs):
        fwd = proj.line_to_lonlat(line_xy_coords)
        H.add_edge(a, b, **{**attrs, "geometry": fwd})
        H.add_edge(b, a, **{**attrs, "geometry": LineString(list(fwd.coords)[::-1])})

    for sig, e in und.items():
        u, v, d, line = e["u"], e["v"], e["data"], e["line"]
        du, dv = nsec[u], nsec[v]
        i, j = pos[(u, sig)], pos[(v, sig)]
        left = ((u, i), (v, (j - 1) % dv))
        right = ((u, (i - 1) % du), (v, j))
        base = {k: val for k, val in d.items() if k != "geometry"}
        sides = [(+1, left)] if {left[0], left[1]} == {right[0], right[1]} else [(+1, left), (-1, right)]
        for sign, (a, b) in sides:
            try:
                off = line.offset_curve(sign * side_offset_m)
                cs = list(off.coords) if off.geom_type == "LineString" and not off.is_empty else list(line.coords)
            except Exception:
                cs = list(line.coords)
            if len(cs) < 2:
                cs = list(line.coords)
            cs[0], cs[-1] = corner_xy[a], corner_xy[b]
            add_both(a, b, cs, {**base, "side": sign})

    for n, lst in inc.items():
        d = len(lst)
        if d < 2:
            continue
        has_crossing_ways = any(und[s]["data"]["kind"] in CROSSWALK_KINDS for _, s in lst)
        tag_cross, tag_signal = _node_crossing_tag(G.nodes[n])
        best: dict = {}
        for i, (_, sig) in enumerate(lst):
            a, b = (n, (i - 1) % d), (n, i)
            if a == b:
                continue
            data = und[sig]["data"]
            rc = road_class(data)
            if rc == "ped" or data["kind"] not in SNAPPABLE_KINDS:
                kind, length = KIND_CONNECT, 0.0
            elif rc == "minor":
                kind, length = KIND_ALLEY_CROSS, _road_width_m(data, 6.0)
            else:
                mk = marks.get((n, sig))
                width = _road_width_m(data, 15.0)
                if has_crossing_ways:
                    kind, length = KIND_CONNECT, 0.0
                elif mk:
                    kind = KIND_CROSSWALK if mk["signal"] else KIND_CROSSWALK_UNSIG
                    length = mk["length"] or width
                elif tag_cross:
                    kind = KIND_CROSSWALK if tag_signal else KIND_CROSSWALK_UNSIG
                    length = width
                elif allow_unmarked and d >= 3:
                    kind, length = KIND_CROSSWALK, width
                else:
                    continue
            key = frozenset((a, b))
            if key not in best or _KIND_RANK[kind] < _KIND_RANK[best[key][0]]:
                best[key] = (kind, length, (a, b))
        for key, (kind, length, (a, b)) in best.items():
            attrs = {
                "kind": kind,
                "length": float(length),
                "group": ("x", n, tuple(sorted(key, key=repr))) if kind in PENALTY_KINDS else None,
                "highway": "generated_crossing",
            }
            add_both(a, b, [corner_xy[a], corner_xy[b]], attrs)
    return H


def configure_osmnx() -> None:
    import osmnx as ox

    way_tags = set(ox.settings.useful_tags_way) | {"footway", "bridge", "tunnel", "crossing", "layer", "sidewalk", "lanes"}
    node_tags = set(ox.settings.useful_tags_node) | {"highway", "crossing"}
    ox.settings.useful_tags_way = sorted(way_tags)
    ox.settings.useful_tags_node = sorted(node_tags)
    ox.settings.use_cache = True
    ox.settings.log_console = False
    ox.settings.requests_timeout = 60


def download_centerline_graph(lat: float, lon: float, dist_m: int = 1500) -> nx.MultiDiGraph:
    import osmnx as ox

    configure_osmnx()
    G = ox.graph_from_point((lat, lon), dist=dist_m, network_type="walk", simplify=False)
    try:
        G = ox.simplify_graph(
            G,
            node_attrs_include=["highway", "crossing"],
            edge_attrs_differ=["highway", "footway", "bridge", "tunnel", "crossing"],
        )
    except TypeError:
        G = ox.simplify_graph(G)
    return annotate_graph(G)


def build_walk_graph(
    lat: float,
    lon: float,
    dist_m: int = 1500,
    crosswalks: list[dict] | None = None,
    corner_mode: bool = True,
) -> nx.MultiDiGraph:
    G = download_centerline_graph(lat, lon, dist_m)
    return build_corner_graph(G, crosswalks) if corner_mode else G


def _coords_part(line: LineString, a: float, b: float) -> list[tuple[float, float]]:
    part = substring(line, a, b)
    return list(part.coords) if part.geom_type == "LineString" else [part.coords[0]]


class EdgeSnapper:
    def __init__(self, G: nx.MultiDiGraph):
        self.G = G
        self.proj = LocalProj.for_graph(G)
        self.edges, self.lines = [], []
        for u, v, k, d in G.edges(keys=True, data=True):
            if d.get("kind") not in SNAPPABLE_KINDS:
                continue
            self.edges.append((u, v, k))
            self.lines.append(_edge_line_xy(G, u, v, d, self.proj))
        if not self.lines:
            raise ValueError("붙일 수 있는 보행 엣지가 없습니다.")
        self.tree = STRtree(self.lines)

    def snap_full(self, lat: float, lon: float) -> dict:
        p = Point(self.proj.xy(lat, lon))
        i = int(self.tree.nearest(p))
        line = self.lines[i]
        u, v, k = self.edges[i]
        s, L = line.project(p), line.length
        perp = line.distance(p)
        scale = float(self.G.edges[u, v, k]["length"]) / L if L > 0 else 1.0

        def ll(cs):
            return [self.proj.latlon(x, y) for x, y in cs]

        forward = repr(u) <= repr(v)
        return {
            "perp": perp,
            "ends": [
                (u, s * scale, ll(_coords_part(line, s, 0.0))),
                (v, (L - s) * scale, ll(_coords_part(line, s, L))),
            ],
            "edge_key": (u, v) if forward else (v, u),
            "pos_m": (s if forward else L - s) * scale,
            "point": self.proj.latlon(*line.interpolate(s).coords[0]),
        }

    def snap(self, lat: float, lon: float):
        r = self.snap_full(lat, lon)
        return r["perp"], r["ends"]


@dataclass
class RouteResult:
    toilet: dict
    total_time_s: float
    total_length_m: float
    coords: list[tuple[float, float]]
    segments: list[dict] = field(default_factory=list)
    counts: dict = field(default_factory=dict)

    @property
    def crosswalk_count(self) -> int:
        return self.counts.get(KIND_CROSSWALK, 0) + self.counts.get(KIND_CROSSWALK_UNSIG, 0)


def dijkstra_nearest_toilets(
    G: nx.MultiDiGraph,
    snapper: EdgeSnapper,
    start_lat: float,
    start_lon: float,
    toilets: list[dict],
    params: CostParams = CostParams(),
    k: int = 3,
    max_time_s: float = 3600.0,
    max_snap_m: float = 150.0,
) -> list[RouteResult]:
    if not toilets:
        return []
    speed = params.walk_speed_mps

    s_snap = snapper.snap_full(start_lat, start_lon)
    perp, ends = s_snap["perp"], s_snap["ends"]
    counter = itertools.count()
    dist, parent, head = {}, {}, {}
    heap = []
    for node, along, coords in ends:
        state = (node, None)
        c = (perp + along) / speed
        if c < dist.get(state, math.inf):
            dist[state], parent[state] = c, None
            head[state] = ([(start_lat, start_lon), *coords], perp + along)
            heapq.heappush(heap, (c, next(counter), state))

    targets: dict = defaultdict(list)
    best: dict = {}
    for t in toilets:
        t_snap = snapper.snap_full(t["lat"], t["lon"])
        tperp, tends = t_snap["perp"], t_snap["ends"]
        if tperp > max_snap_m:
            continue
        for node, along, coords in tends:
            tail = ([*coords[::-1], (t["lat"], t["lon"])], tperp + along)
            targets[node].append((t, (tperp + along) / speed, tail))
        if t_snap["edge_key"] == s_snap["edge_key"]:
            meters = perp + abs(t_snap["pos_m"] - s_snap["pos_m"]) + tperp
            direct = [(start_lat, start_lon), s_snap["point"], t_snap["point"], (t["lat"], t["lon"])]
            best[t.get("id", id(t))] = (meters / speed, t, None, (direct, meters))
    done: set = set()
    while heap:
        cost, _, state = heapq.heappop(heap)
        if state in done:
            continue
        done.add(state)
        if cost > max_time_s:
            break
        if len(best) >= k and cost >= sorted(b[0] for b in best.values())[k - 1]:
            break

        node, group = state
        for toilet, extra, tail in targets.get(node, ()):
            tid = toilet.get("id", id(toilet))
            total = cost + extra
            if tid not in best or total < best[tid][0]:
                best[tid] = (total, toilet, state, tail)

        for _, v, key, data in G.out_edges(node, keys=True, data=True):
            new_state = (v, _next_group(data, group))
            if new_state in done:
                continue
            new_cost = cost + edge_cost(data, group, params)
            if new_cost < dist.get(new_state, math.inf):
                dist[new_state] = new_cost
                parent[new_state] = (state, node, v, key)
                heapq.heappush(heap, (new_cost, next(counter), new_state))

    ordered = sorted(best.values(), key=lambda b: b[0])[:k]
    return [_reconstruct(G, parent, head, st, total, toilet, tail) for total, toilet, st, tail in ordered]


def _edge_coords(G, u, v, key) -> list[tuple[float, float]]:
    data = G.edges[u, v, key]
    geom = data.get("geometry")
    if geom is not None:
        pts = [(y, x) for x, y in geom.coords]
        ux, uy = G.nodes[u]["x"], G.nodes[u]["y"]
        if (pts[0][1] - ux) ** 2 + (pts[0][0] - uy) ** 2 > (pts[-1][1] - ux) ** 2 + (pts[-1][0] - uy) ** 2:
            pts.reverse()
        return pts
    return [(G.nodes[u]["y"], G.nodes[u]["x"]), (G.nodes[v]["y"], G.nodes[v]["x"])]


def _reconstruct(G, parent, head, end_state, total_time, toilet, tail) -> RouteResult:
    if end_state is None:
        direct, meters = tail
        return RouteResult(
            toilet=toilet, total_time_s=total_time, total_length_m=meters, coords=list(direct),
            segments=[{"kind": KIND_WALK, "coords": list(direct)}],
            counts={kd: 0 for kd in KIND_LABELS if kd != KIND_WALK},
        )
    edges = []
    s = end_state
    while parent.get(s) is not None:
        prev, u, v, key = parent[s]
        edges.append((u, v, key))
        s = prev
    edges.reverse()

    head_coords, head_m = head[s]
    tail, tail_m = tail
    coords = list(head_coords)
    segments: list[dict] = [{"kind": KIND_WALK, "coords": list(head_coords)}]
    counts = {kd: 0 for kd in KIND_LABELS if kd != KIND_WALK}
    length = head_m + tail_m
    group, prev_kind = None, None

    for u, v, key in edges:
        data = G.edges[u, v, key]
        pts = _edge_coords(G, u, v, key)
        length += float(data["length"])
        kind = data["kind"]
        if data["group"] is not None and data["group"] != group:
            counts[kind] += 1
        elif kind == KIND_STEPS and prev_kind != KIND_STEPS:
            counts[KIND_STEPS] += 1
        group = _next_group(data, group)
        if kind != KIND_CONNECT:
            prev_kind = kind
        draw_kind = KIND_WALK if kind == KIND_CONNECT else kind
        if segments[-1]["kind"] == draw_kind:
            segments[-1]["coords"].extend(pts[1:])
        else:
            segments.append({"kind": draw_kind, "coords": [segments[-1]["coords"][-1], *pts[1:]]})
        coords.extend(pts[1:])

    if segments[-1]["kind"] == KIND_WALK:
        segments[-1]["coords"].extend(tail[1:])
    else:
        segments.append({"kind": KIND_WALK, "coords": [coords[-1], *tail[1:]]})
    coords.extend(tail[1:])
    return RouteResult(
        toilet=toilet,
        total_time_s=total_time,
        total_length_m=length,
        coords=coords,
        segments=segments,
        counts=counts,
    )
