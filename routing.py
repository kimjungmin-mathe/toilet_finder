import heapq
import math

import numpy as np
import osmnx as ox

node_tags = ox.settings.useful_tags_node
if "crossing" not in node_tags:
    node_tags = node_tags + ["crossing"]
ox.settings.useful_tags_node = node_tags

MAJOR_ROADS = ["trunk", "trunk_link", "primary", "primary_link",
               "secondary", "secondary_link",
               "tertiary", "tertiary_link"]
WALK_ROADS = ["footway", "pedestrian", "path", "steps",
              "corridor", "cycleway", "track"]

DEFAULT_COST = {
    "speed": 1.25,
    "signal": 45,
    "nosignal": 15,
    "nocross": 180,
    "alley": 5,
    "overpass": 75,
    "underpass": 60,
    "stairs": 2.0,
}
MAJOR_WIDTH = 20
MINOR_WIDTH = 6
CROSSWALK_MATCH_M = 30
M_PER_LAT = 111000
M_PER_LON = 88000
CROSSING_KINDS = ["signal", "nosignal", "nocross",
                  "overpass", "underpass"]


class Dijkstra:
    def __init__(self):
        self.g = {}
        self.pos = {}
        self.info = {}

    def addNode(self, name, lat, lon):
        if name not in self.g:
            self.g[name] = {}
            self.pos[name] = (lat, lon)

    def setEdge(self, a, b, w, kind, points):
        if b in self.g[a] and self.g[a][b] <= w:
            return
        self.g[a][b] = w
        self.g[b][a] = w
        self.info[(a, b)] = (kind, points)
        self.info[(b, a)] = (kind, points[::-1])

    def getPath(self, starts, goals, k=3):
        dist = {"START": [0, None]}
        heap = []
        for node, w in starts.items():
            dist[node] = [w, "START"]
            heapq.heappush(heap, (w, node))
        visits = set()
        found = []
        while heap and len(found) < k:
            cost, curNode = heapq.heappop(heap)
            if curNode in visits:
                continue
            visits.add(curNode)
            if curNode.startswith("T"):
                found.append(curNode)
                continue
            neighbors = dict(self.g[curNode])
            for toilet, w in goals.get(curNode, []):
                neighbors[toilet] = w
            for node, w in neighbors.items():
                new_cost = cost + w
                if node not in dist:
                    dist[node] = [float("inf"), None]
                if new_cost < dist[node][0]:
                    dist[node] = [new_cost, curNode]
                    heapq.heappush(heap, (new_cost, node))
        return found, dist

    def makePath(self, dist, end):
        path = [end]
        while dist[path[-1]][1] is not None:
            path.append(dist[path[-1]][1])
        return path[::-1]


def tag(data, key):
    v = data.get(key, "")
    if isinstance(v, list):
        v = v[0]
    return str(v)


def road_type(data):
    hw = tag(data, "highway")
    if hw in WALK_ROADS:
        return "walk"
    if hw in MAJOR_ROADS:
        return "major"
    return "minor"


def walk_kind(data):
    hw = tag(data, "highway")
    if hw in WALK_ROADS and tag(data, "bridge") == "yes":
        return "overpass"
    if hw in WALK_ROADS and tag(data, "tunnel") == "yes":
        return "underpass"
    if hw == "steps":
        return "stairs"
    return "walk"


def walk_seconds(data, kind, cost):
    sec = data["length"] / cost["speed"]
    if kind == "stairs":
        sec = sec * cost["stairs"]
    elif kind != "walk":
        sec = sec + cost[kind]
    return sec


def cross_seconds(G, n, data, marks, cost):
    t = road_type(data)
    if t == "walk":
        return "connect", 0
    if t == "minor":
        sec = MINOR_WIDTH / cost["speed"] + cost["alley"]
        return "alley", sec
    node = G.nodes[n]
    if n in marks:
        signal = marks[n]
    elif node.get("highway") == "traffic_signals":
        signal = True
    elif node.get("highway") == "crossing":
        signal = node.get("crossing") == "traffic_signals"
    else:
        sec = MAJOR_WIDTH / cost["speed"] + cost["nocross"]
        return "nocross", sec
    if signal:
        kind = "signal"
    else:
        kind = "nosignal"
    sec = MAJOR_WIDTH / cost["speed"] + cost[kind]
    return kind, sec


def edge_points(G, u, v, data):
    pu = (G.nodes[u]["y"], G.nodes[u]["x"])
    pv = (G.nodes[v]["y"], G.nodes[v]["x"])
    if "geometry" not in data:
        return [pu, pv]
    points = [(y, x) for x, y in data["geometry"].coords]
    if math.dist(points[0], pu) > math.dist(points[-1], pu):
        points = points[::-1]
    return points


def direction(points):
    (lat0, lon0), (lat1, lon1) = points[0], points[1]
    return math.atan2(lat1 - lat0, lon1 - lon0)


def corner(n, i):
    return f"{n}-{i}"


def get_road_graph(lat, lon, dist=2000):
    G = ox.graph_from_point((lat, lon), dist=dist,
                            network_type="walk")
    return ox.convert.to_undirected(G)


def match_crosswalks(G, crosswalks):
    marks = {}
    nodes = list(G.nodes)
    ys = np.array([G.nodes[n]["y"] for n in nodes])
    xs = np.array([G.nodes[n]["x"] for n in nodes])
    for c in crosswalks:
        dy = (ys - c["lat"]) * M_PER_LAT
        dx = (xs - c["lon"]) * M_PER_LON
        dist = np.sqrt(dx * dx + dy * dy)
        near = np.where(dist <= CROSSWALK_MATCH_M)[0]
        for i in near:
            n = nodes[i]
            marks[n] = marks.get(n, False) or c["signal"]
    return marks


def build_corner_graph(G, marks, cost):
    d = Dijkstra()
    roads = {n: [] for n in G.nodes}
    for u, v, key, data in G.edges(keys=True, data=True):
        if u == v:
            continue
        points = edge_points(G, u, v, data)
        e = (u, v, key)
        roads[u].append((direction(points), e))
        roads[v].append((direction(points[::-1]), e))

    position = {}
    for n in roads:
        roads[n].sort()
        lat, lon = G.nodes[n]["y"], G.nodes[n]["x"]
        for i in range(len(roads[n])):
            position[(n, roads[n][i][1])] = i
            d.addNode(corner(n, i), lat, lon)

    for u, v, key, data in G.edges(keys=True, data=True):
        if u == v:
            continue
        e = (u, v, key)
        i = position[(u, e)]
        j = position[(v, e)]
        du = len(roads[u])
        dv = len(roads[v])
        kind = walk_kind(data)
        sec = walk_seconds(data, kind, cost)
        pts = edge_points(G, u, v, data)
        left_u, left_v = corner(u, i), corner(v, (j - 1) % dv)
        right_u, right_v = corner(u, (i - 1) % du), corner(v, j)
        d.setEdge(left_u, left_v, sec, kind, pts)
        d.setEdge(right_u, right_v, sec, kind, pts)

    for n in roads:
        dn = len(roads[n])
        if dn < 2:
            continue
        p = (G.nodes[n]["y"], G.nodes[n]["x"])
        for i in range(dn):
            u, v, key = roads[n][i][1]
            data = G.edges[u, v, key]
            kind, sec = cross_seconds(G, n, data, marks, cost)
            a, b = corner(n, (i - 1) % dn), corner(n, i)
            d.setEdge(a, b, sec, kind, [p, p])

    return {"G": G, "roads": roads, "dijkstra": d, "cost": cost}


def corner_of(graph, n, lat, lon):
    G = graph["G"]
    angles = [a for a, e in graph["roads"][n]]
    if len(angles) == 0:
        return None
    dy = lat - G.nodes[n]["y"]
    dx = lon - G.nodes[n]["x"]
    a = math.atan2(dy, dx)
    count = 0
    for x in angles:
        if x <= a:
            count += 1
    return corner(n, (count - 1) % len(angles))


def find_routes(graph, start, toilets, k=3):
    G = graph["G"]
    d = graph["dijkstra"]
    speed = graph["cost"]["speed"]
    if len(toilets) == 0:
        return []

    lats = [start[0]] + [t["lat"] for t in toilets]
    lons = [start[1]] + [t["lon"] for t in toilets]
    nodes, dists = ox.distance.nearest_nodes(G, lons, lats,
                                             return_dist=True)
    start_corner = corner_of(graph, nodes[0], start[0], start[1])
    if start_corner is None:
        return []
    starts = {start_corner: dists[0] / speed}

    goals = {}
    by_name = {}
    for i in range(len(toilets)):
        t = toilets[i]
        c = corner_of(graph, nodes[i + 1], t["lat"], t["lon"])
        if c is None:
            continue
        name = "T" + str(t["id"])
        sec = dists[i + 1] / speed
        goals.setdefault(c, []).append((name, sec))
        by_name[name] = t
    found, dist = d.getPath(starts, goals, k)

    routes = []
    for name in found:
        path = d.makePath(dist, name)
        sec = dist[name][0]
        routes.append(make_route(d, path, sec, start, by_name[name]))
    return routes


def make_route(d, path, seconds, start, toilet):
    points = [start, d.pos[path[1]]]
    crossings = []
    for a, b in zip(path[1:-2], path[2:-1]):
        kind, seg = d.info[(a, b)]
        points = points + seg[1:]
        if kind in CROSSING_KINDS:
            crossings.append((seg[0], kind))
    points.append((toilet["lat"], toilet["lon"]))
    return {"toilet": toilet, "seconds": seconds,
            "points": points, "crossings": crossings}


def text(row, key):
    v = row.get(key)
    if isinstance(v, str):
        return v
    return None


def get_osm_toilets(lat, lon, dist=2000):
    try:
        tags = {"amenity": "toilets"}
        gdf = ox.features_from_point((lat, lon), tags, dist=dist)
    except Exception:
        return []
    rows = []
    for idx, row in gdf.iterrows():
        p = row.geometry.centroid
        osm_id = f"{idx[0]}/{idx[1]}"
        name = text(row, "name") or "OSM 화장실"
        hours = text(row, "opening_hours")
        wheel = 1 if text(row, "wheelchair") == "yes" else 0
        rows.append(("osm", osm_id, "OSM", name, hours,
                     wheel, wheel, p.y, p.x))
    return rows
