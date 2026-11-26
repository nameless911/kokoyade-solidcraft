"""SolidCraft sketch ID overlay.

Draws sketch curve / point ids (l12, a1, c1, p8 ...) over the SolidCraft
viewport while a sketch is being edited. Read-only: it only calls
sketch.inspect, selection.get and ui.worldToScreen on the control port.

Hotkeys (global):
  Ctrl+Alt+L  labels on/off
  Ctrl+Alt+P  point labels on/off
  Ctrl+Alt+Q  quit
A tray icon offers the same.
"""
import ctypes
import ctypes.wintypes as W
import json
import math
import os
import socket
import sys
import threading
import time

os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "0")  # draw in physical pixels

from PySide6.QtCore import QObject, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QAction, QColor, QFont, QFontMetrics, QIcon, QPainter,
                           QPen, QPixmap, QRegion)
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon, QWidget

user32 = ctypes.windll.user32
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass

CONTROL_DIR = os.path.join(os.environ["LOCALAPPDATA"], "SolidCraft", "control")
# Written by sc_point.py (or any agent):
# {"marks": [{"key", "ids": [...], "note", "color", "sketch"?, "until"?: epoch}]}
HIGHLIGHT_FILE = os.path.join(os.environ["LOCALAPPDATA"], "sc_id_overlay", "highlight.json")

NAMED_COLORS = {
    "pink": (255, 40, 200), "red": (235, 50, 50), "blue": (40, 130, 255),
    "green": (30, 180, 90), "orange": (255, 140, 0), "purple": (150, 80, 255),
}


# ---------------------------------------------------------------- bubble layout

PRIORITY_BY_COLOR = {"red": 4, "blue": 3, "pink": 3, "purple": 2, "green": 2, "orange": 1}


def bubble_priority(mark, asking):
    """Red (now) and blue (next) are placed first and drawn on top; orange
    (still free) gives way to them."""
    p = PRIORITY_BY_COLOR.get(mark.get("color") or "pink", 2)
    return p + (1.5 if asking else 0)


def _orient(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def segments_cross(p1, p2, p3, p4):
    """Proper crossing of two segments (touching at an end doesn't count)."""
    d1, d2 = _orient(p3, p4, p1), _orient(p3, p4, p2)
    d3, d4 = _orient(p1, p2, p3), _orient(p1, p2, p4)
    return ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)) and 0 not in (d1, d2, d3, d4)


def segment_hits_rect(a, b, r):
    """Whether segment a-b passes through rectangle r (shrunk a little)."""
    r = r.adjusted(2, 2, -2, -2)
    if r.contains(a[0], a[1]) or r.contains(b[0], b[1]):
        return True
    corners = [(r.left(), r.top()), (r.right(), r.top()), (r.right(), r.bottom()), (r.left(), r.bottom())]
    return any(segments_cross(a, b, corners[i], corners[(i + 1) % 4]) for i in range(4))


def leader_end(anchor, box):
    """The point of the box's border nearest the anchor: where its line ends."""
    x = min(max(anchor[0], box.left()), box.right())
    y = min(max(anchor[1], box.top()), box.bottom())
    if box.contains(anchor[0], anchor[1]):
        return (box.center().x(), box.bottom())
    return (x, y)


DIRECTIONS = [(1, -1), (-1, -1), (0, -1), (1, 1), (-1, 1), (0, 1), (1, 0), (-1, 0)]
DISTANCES = (55, 95, 145, 210)
PLACE_FILTER = {"top": lambda dx, dy: dy < 0, "bottom": lambda dx, dy: dy > 0,
                "left": lambda dx, dy: dx < 0, "right": lambda dx, dy: dx > 0}


def bubble_candidates(r, view):
    ax, ay = r["anchor"]
    w, h = r["w"], r["h"]
    keep = PLACE_FILTER.get(r.get("place"), lambda dx, dy: True)
    out = []
    for d in DISTANCES:
        for dx, dy in DIRECTIONS:
            if not keep(dx, dy):
                continue
            x = ax + dx * d - (w if dx < 0 else 0 if dx > 0 else w / 2)
            y = ay + dy * d * 0.6 - (h if dy < 0 else 0 if dy > 0 else h / 2)
            out.append(((d, dx, dy), QRectF(x, y, w, h)))
    return out


def layout_bubbles(reqs, obstacles, view, memory):
    """Place every bubble so that no two leader lines cross, no line runs
    through another bubble, bubbles don't overlap, and they keep off the
    dimension texts and id labels as far as they can.

    Greedy, highest priority first (then left to right, for a stable order),
    each bubble taking its best scoring candidate. memory keeps last frame's
    choice per bubble; it is kept while it is nearly as good, so bubbles don't
    jump about as the view turns."""
    inside = view.adjusted(4, 4, -4, -4)
    anchors = [r["anchor"] for r in reqs]
    placed = []            # (box, leader a, leader b)
    out = {}
    for r in sorted(reqs, key=lambda r: (-r["prio"], r["anchor"][0], r["key"])):
        a = r["anchor"]
        best = None
        scored = []
        for cid, box in bubble_candidates(r, view):
            end = leader_end(a, box)
            s = cid[0] * 0.4
            if not inside.contains(box):
                s += 4000
            for pbox, pa, pb in placed:
                if box.intersects(pbox.adjusted(-4, -4, 4, 4)):
                    s += 3000
                if segments_cross(a, end, pa, pb):
                    s += 2500
                if segment_hits_rect(a, end, pbox):
                    s += 2000
                if segment_hits_rect(pa, pb, box):
                    s += 2000
            for ob in obstacles:
                if box.intersects(ob):
                    s += 120
            for other in anchors:
                if other is not a and box.contains(other[0], other[1]):
                    s += 600
            scored.append((s, cid, box, end))
            if best is None or s < best[0]:
                best = (s, cid, box, end)
        prev = memory.get(r["key"])
        if prev is not None:
            for s, cid, box, end in scored:
                if cid == prev and s <= best[0] + 150:
                    best = (s, cid, box, end)
                    break
        memory[r["key"]] = best[1]
        placed.append((best[2], a, best[3]))
        out[r["key"]] = best[2]
    return out


def mark_color(mark):
    if (mark or {}).get("done"):
        return QColor(*NAMED_COLORS["green"])
    c = (mark or {}).get("color") or "pink"
    if c in NAMED_COLORS:
        return QColor(*NAMED_COLORS[c])
    q = QColor(c)
    return q if q.isValid() else QColor(*NAMED_COLORS["pink"])


def read_highlight(sketch_name):
    """Marks still in force for this sketch, by id: {id: mark}."""
    try:
        with open(HIGHLIGHT_FILE, encoding="utf-8") as f:
            h = json.load(f)
    except (OSError, ValueError):
        return {}
    marks = h.get("marks")
    if marks is None and h.get("ids"):          # the first, single-mark format
        marks = [h]
    out = {}
    now = time.time()
    for i, m in enumerate(marks or []):
        if m.get("until") and now > m["until"]:
            continue
        if m.get("sketch") and m["sketch"] != sketch_name:
            continue
        m["_i"] = i
        for x in m.get("ids") or []:
            out.setdefault(x, m)
    return out
PROJECT_HZ = 30        # camera follow rate
SKETCH_EVERY = 0.4     # seconds between sketch / selection reads

# ---------------------------------------------------------------- control port


class Control:
    def __init__(self):
        self.sock = None
        self.f = None
        self.n = 0

    def connect(self):
        port = int(open(os.path.join(CONTROL_DIR, "current.port")).read().strip())
        token = open(os.path.join(CONTROL_DIR, f"{port}.token")).read().strip()
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.f = self.sock.makefile("rwb")
        self.n = 0
        self._token = token

    def close(self):
        try:
            if self.sock:
                self.sock.close()
        finally:
            self.sock = self.f = None

    def call(self, method, params=None):
        if self.f is None:
            self.connect()
        self.n += 1
        req = {"id": self.n, "method": method, "params": params or {}}
        if self.n == 1:
            req["token"] = self._token
        try:
            self.f.write((json.dumps(req) + "\n").encode())
            self.f.flush()
            line = self.f.readline()
        except OSError:
            self.close()
            raise
        if not line:
            self.close()
            raise ConnectionError("closed")
        return json.loads(line)

    def engine(self, command, params=None):
        # animate: false keeps the app's agent cursor from gliding to the
        # command's ribbon button on every poll (and answers at once)
        return self.call("engine.execute", {"command": command, "params": params or {},
                                            "animate": False})


# ---------------------------------------------------------------- sketch model


def to_world(plane, at):
    o, x, y = plane["origin"], plane["x_dir"], plane["y_dir"]
    return [o[i] + at[0] * x[i] + at[1] * y[i] for i in range(3)]


def curve_anchor(c):
    """A 2D point on the curve where its label goes, plus an extra point that
    gives the curve's direction there (for offsetting the label)."""
    t = c.get("type")
    if t == "line" and c.get("start_at") and c.get("end_at"):
        s, e = c["start_at"], c["end_at"]
        return [(s[0] + e[0]) / 2, (s[1] + e[1]) / 2], s, e
    if t == "arc" and c.get("center_at") and c.get("start_at") and c.get("end_at"):
        cx, cy = c["center_at"]
        s, e = c["start_at"], c["end_at"]
        r = c.get("radius") or math.hypot(s[0] - cx, s[1] - cy)
        a0 = math.atan2(s[1] - cy, s[0] - cx)
        a1 = math.atan2(e[1] - cy, e[0] - cx)
        sweep = (a1 - a0) % (2 * math.pi)  # counter-clockwise from start to end
        am = a0 + sweep / 2
        m = [cx + r * math.cos(am), cy + r * math.sin(am)]
        d = 0.05
        p = [cx + r * math.cos(am - d), cy + r * math.sin(am - d)]
        q = [cx + r * math.cos(am + d), cy + r * math.sin(am + d)]
        return m, p, q
    if t == "circle" and c.get("center_at"):
        cx, cy = c["center_at"]
        r = c["radius"]
        am = math.radians(45)
        m = [cx + r * math.cos(am), cy + r * math.sin(am)]
        p = [cx + r * math.cos(am - 0.05), cy + r * math.sin(am - 0.05)]
        q = [cx + r * math.cos(am + 0.05), cy + r * math.sin(am + 0.05)]
        return m, p, q
    if t == "spline" and c.get("points_at"):
        pts = [p for p in c["points_at"] if p]
        if pts:
            i = len(pts) // 2
            j = min(i + 1, len(pts) - 1)
            k = max(i - 1, 0)
            return pts[i], pts[k], pts[j]
    for key in ("center_at", "start_at", "apex_at"):
        if c.get(key):
            p = c[key]
            return p, p, [p[0] + 1, p[1]]
    return None


class Label:
    __slots__ = ("text", "kind", "world", "dir_a", "dir_b", "construction",
                 "fixed", "free", "selected", "target")

    def __init__(self, text, kind, world, dir_a=None, dir_b=None, construction=False,
                 fixed=False, free=False):
        self.text = text
        self.kind = kind          # "curve" or "point"
        self.world = world
        self.dir_a = dir_a
        self.dir_b = dir_b
        self.construction = construction
        self.fixed = fixed
        self.free = free          # not fully constrained
        self.selected = False
        self.target = None        # the mark pointing at it from outside ("ここやで")


def build_labels(sk):
    plane = sk.get("world_plane") or sk["plane"]
    labels = []
    for c in sk.get("curves", []):
        a = curve_anchor(c)
        if not a:
            continue
        m, p, q = a
        labels.append(Label(c["id"], "curve", to_world(plane, m), to_world(plane, p),
                            to_world(plane, q), c.get("construction", False),
                            c.get("fixed", False), not c.get("fully_constrained", True)))
    for p in sk.get("points", []):
        w = p.get("world") or to_world(plane, p["at"])
        labels.append(Label(p["id"], "point", w, fixed=p.get("fixed", False),
                            free=not p.get("fully_constrained", True)))
    return labels


def selected_ids(sel):
    out = set()
    if not sel:
        return out
    for it in sel.get("items", []):
        if isinstance(it, dict):
            for k in ("id", "curve", "point"):
                v = it.get(k)
                if isinstance(v, str):
                    out.add(v)
        elif isinstance(it, str):
            out.add(it.split()[-1])
    return out


# ---------------------------------------------------------------- poller


GEOMETRY_EVERY = 2.0   # seconds between model.edges / model.faces reads


def split_top(name):
    """'A(x|y)|B' -> ['A(x|y)', 'B']: split on | outside brackets."""
    out, depth, cur = [], 0, ""
    for ch in name:
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        if ch == "|" and depth == 0:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    out.append(cur)
    return out


def parse_geo_id(gid):
    """body:Body1 / face:Body1:12 / face:Body1:F14:start / edge:Body1:5
    -> (kind, body, which) or None for a sketch id."""
    for kind in ("body", "face", "edge"):
        if gid.startswith(kind + ":"):
            rest = gid[len(kind) + 1:]
            if kind == "body":
                return (kind, rest, None)
            body, _, which = rest.partition(":")
            if body and which:
                return (kind, body, which)
    return None


def edge_polyline(e, n=12):
    """World points along an edge: a straight segment, or the circle through
    start, mid and end."""
    s, m, t = e.get("start"), e.get("mid"), e.get("end")
    if not (s and m and t):
        return None
    sub = lambda a, b: [a[0] - b[0], a[1] - b[1], a[2] - b[2]]
    cross = lambda a, b: [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]
    dot = lambda a, b: a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
    a, b = sub(s, m), sub(t, m)
    w = cross(a, b)
    ww = dot(w, w)
    chord = math.sqrt(dot(sub(t, s), sub(t, s)))
    if ww < 1e-12 * max(chord, 1e-9) ** 4:
        # straight, or a full circle (start == end) whose plane 3 points can't give
        return [s, m, t]
    # circumcentre of s, m, t
    aa, bb = dot(a, a), dot(b, b)
    cvec = cross([aa * b[i] - bb * a[i] for i in range(3)], w)
    c = [m[i] + cvec[i] / (2 * ww) for i in range(3)]
    u = sub(s, c)
    r = math.sqrt(dot(u, u))
    nrm = [w[i] / math.sqrt(ww) for i in range(3)]
    v = cross(nrm, u)
    ang = lambda p: math.atan2(dot(sub(p, c), v), dot(sub(p, c), u))
    am, at = ang(m) % (2 * math.pi), ang(t) % (2 * math.pi)
    sweep = at if am < at else at - 2 * math.pi   # the way round that passes mid
    pts = []
    for k in range(n + 1):
        q = sweep * k / n
        pts.append([c[i] + u[i] * math.cos(q) + v[i] * math.sin(q) for i in range(3)])
    return pts


def update_marks(change):
    """Read highlight.json, let change(marks) edit the list, write it back."""
    try:
        with open(HIGHLIGHT_FILE, encoding="utf-8") as f:
            h = json.load(f)
    except (OSError, ValueError):
        return
    h["marks"] = change(h.get("marks", []))
    tmp = HIGHLIGHT_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(h, f, ensure_ascii=False, indent=1)
    os.replace(tmp, HIGHLIGHT_FILE)


def remove_mark(key):
    update_marks(lambda ms: [m for m in ms if m.get("key") != key])


def stale_reason(ref, gid, mark, geo):
    """Why a face/edge mark no longer points where it was meant to, or None.

    A face or edge given by its number is pinned to the name it had when the
    overlay first saw it (kept in the mark as pins); when the model changes and
    that number now holds another face, the mark is stale. One given by its
    name follows the name, and is stale once the name is gone."""
    kind, body, which = ref
    if kind == "body":
        return None
    items = geo["faces"] if kind == "face" else geo["edges"]
    word = "面" if kind == "face" else "辺"
    if not which.isdigit():
        if any(i.get("name") == which for i in items):
            return None
        return f"{body} の{word}「{which}」がなくなったので、印を消しました"
    item = next((i for i in items if str(i.get("index")) == which), None)
    pins = mark.setdefault("pins", {})
    if gid not in pins:
        if item is None:
            return f"{body} に{word}の番号 {which} がないので、印を消しました"
        pins[gid] = item.get("name")
        key = mark.get("key")

        def pin(ms):
            for m in ms:
                if m.get("key") == key:
                    m.setdefault("pins", {})[gid] = item.get("name")
            return ms
        update_marks(pin)
        return None
    if item is None or item.get("name") != pins[gid]:
        return f"{body} の{word}の番号が変わったので、{word} {which} の印を消しました"
    return None


class Geo:
    __slots__ = ("text", "kind", "world", "lines", "target")

    def __init__(self, text, kind, world, lines):
        self.text, self.kind, self.world, self.lines = text, kind, world, lines
        self.target = None


def build_geo(ref, gid, geo):
    kind, body, which = ref
    edges, faces = geo["edges"], geo["faces"]
    if kind == "body":
        lines = [pl for pl in (edge_polyline(e, 6) for e in edges) if pl]
        if not lines:
            return None
        mids = [e["mid"] for e in edges if e.get("mid")]
        c = [sum(p[i] for p in mids) / len(mids) for i in range(3)]
        return Geo(body, "body", c, lines)
    if kind == "edge":
        e = next((e for e in edges if str(e.get("index")) == which or e.get("name") == which), None)
        pl = e and edge_polyline(e, 24)
        return Geo(f"{body} e{e['index']}", "edge", e["mid"], [pl]) if pl else None
    f = next((f for f in faces if str(f.get("index")) == which or f.get("name") == which), None)
    if not f:
        return None
    lines = [pl for pl in (edge_polyline(e) for e in edges
                           if f["name"] in split_top(e.get("name", ""))) if pl]
    return Geo(f"{body} f{f['index']}", "face", f.get("point") or f["centroid"], lines)


class PartyJudge:
    """Decides when a sketch really got fully constrained by someone fixing it.

    Celebrates only when, in the same sketch:
      - it sat with dof > 0 for a while (STEADY s), then
      - constraints were added (more than in that state), and
      - dof is 0 and stays 0 for STEADY s,
      - with a set of constraints never celebrated before, and
      - not within COOLDOWN s of the last party for that sketch.
    So undo/redo, rollbacks, an agent's trial edits and simply opening a
    finished sketch don't set it off."""

    STEADY = 1.0
    COOLDOWN = 60.0

    def __init__(self):
        self.sketch = None
        self.cur = None          # (dof, n constraints, signature, since)
        self.open_state = None   # the last steady state with dof > 0: n constraints
        self.done = set()        # signatures already celebrated
        self.last_party = {}

    def see(self, sk, now):
        sid = sk.get("id")
        cons = sk.get("constraints", [])
        sig = (sid, tuple(sorted(c.get("id", "") for c in cons)))
        dof = sk.get("dof")
        if sid != self.sketch:
            self.sketch, self.cur, self.open_state = sid, None, None
        if self.cur is None or self.cur[2] != sig or self.cur[0] != dof:
            self.cur = (dof, len(cons), sig, now)
            return False
        steady = now - self.cur[3] >= self.STEADY
        if not steady:
            return False
        if dof:
            self.open_state = len(cons)
            return False
        if (self.open_state is not None and len(cons) > self.open_state
                and sig not in self.done
                and now - self.last_party.get(sid, -1e9) > self.COOLDOWN):
            self.done.add(sig)
            self.last_party[sid] = now
            self.open_state = None
            return True
        if self.open_state is not None and sig in self.done:
            self.open_state = None
        return False


class Poller(QObject):
    frame = Signal(object)    # (labels, screen positions, viewport, geos) or None
    celebrate = Signal(str)   # a sketch just reached 0 degrees of freedom
    notice = Signal(str)      # a short message for the corner of the view
    dims = Signal(object)     # [(x, y)] of the dimension texts on screen
    status = Signal(str)

    def __init__(self):
        super().__init__()
        self.running = True
        self.ctl = Control()
        self.note = ""

    def body_geometry(self, body, cache, now):
        """model.edges / model.faces of a body, refreshed every GEOMETRY_EVERY s."""
        hit = cache.get(body)
        if hit and now - hit[0] < GEOMETRY_EVERY:
            return hit[1]
        e = self.ctl.engine("model.edges", {"body": body})
        f = self.ctl.engine("model.faces", {"body": body})
        geo = None
        if e.get("ok") and f.get("ok"):
            geo = {"edges": e["result"].get("edges", []), "faces": f["result"].get("faces", [])}
        # a body that isn't there is not asked again until the model changes,
        # so a wrong name doesn't keep raising error toasts in the app
        cache[body] = (now if geo else now + 1e9, geo)
        return geo

    def run(self):
        labels, geos, feats, last_sketch = [], [], [], 0.0
        viewport, have_sketch = None, None
        cache, revision, party = {}, None, PartyJudge()
        while self.running:
            t0 = time.time()
            try:
                if t0 - last_sketch > SKETCH_EVERY:
                    last_sketch = t0
                    # ask whether a sketch is open first: a failing sketch.inspect
                    # would show an error toast in the app
                    doc = self.ctl.call("document.inspect", {
                        "measure": False, "sketches": False, "timeline": "summary",
                        "bodies": False, "joints": False})
                    d = doc.get("result") or {}
                    if d.get("revision") != revision:
                        revision = d.get("revision")
                        cache.clear()          # the model changed: re-read edges/faces
                    sk = None
                    if d.get("active_sketch") is not None:
                        r = self.ctl.engine("sketch.inspect", {"sketch": d["active_sketch"]})
                        sk = r["result"] if r.get("ok") else None
                    targets = read_highlight(sk.get("name") if sk else None)
                    if sk:
                        # "l7 を水平に" style marks: done once the constraint is there
                        for m in {id(m): m for m in targets.values()}.values():
                            if (not m.get("done") and not m.get("ask")
                                    and expectation_met(m, sk)):
                                record_done(m.get("key"))
                                m["done"] = True
                    labels = build_labels(sk) if sk else []
                    if sk:
                        sel = self.ctl.engine("selection.get")
                        ids = selected_ids(sel.get("result") if sel.get("ok") else None)
                        for lb in labels:
                            lb.selected = lb.text in ids
                            lb.target = targets.get(lb.text)
                    geos = []
                    for gid, mark in targets.items():
                        ref = parse_geo_id(gid)
                        if not ref:
                            continue
                        geo = self.body_geometry(ref[1], cache, t0)
                        if not geo:
                            continue      # rolled back or not built: keep the mark
                        why = stale_reason(ref, gid, mark, geo)
                        if why:
                            remove_mark(mark.get("key"))
                            self.notice.emit(why)
                            continue
                        g = build_geo(ref, gid, geo)
                        if g:
                            g.target = mark
                            geos.append(g)
                    # the history bar: feature marks, and a badge on every suppressed feature
                    timeline = d.get("timeline") or []
                    fmarks = {fid: m for fid, m in targets.items() if fid.startswith("feature:")}
                    feats = []
                    if fmarks or any(f.get("suppressed") for f in timeline):
                        for m in {id(m): m for m in fmarks.values()}.values():
                            if (not m.get("done") and not m.get("ask")
                                    and feature_expect_met(m, timeline)):
                                record_done(m.get("key"))
                                m["done"] = True
                        hs = self.ctl.call("ui.handles")
                        feats = build_feats(fmarks, timeline,
                                            hs.get("result") if hs.get("ok") else [])
                    if viewport is None or have_sketch != bool(sk):
                        ui = self.ctl.call("ui.inspect")
                        if ui.get("ok"):
                            viewport = ui["result"].get("viewport")
                        have_sketch = bool(sk)
                    if sk:
                        if party.see(sk, t0):
                            self.celebrate.emit(sk.get("name") or "")
                            # fully constrained: nothing left to point at in this sketch
                            here = {e["id"] for e in sk.get("curves", []) + sk.get("points", [])}
                            for m in {id(m): m for m in targets.values()}.values():
                                ids = set(m.get("ids") or [])
                                if (ids and ids <= here and not m.get("done")
                                        and not (m.get("ask") and not m.get("answer"))):
                                    record_done(m.get("key"))
                                    m["done"] = True
                        self.status.emit(f"{sk.get('name')}: 線 {len(sk.get('curves', []))} 本")
                    else:
                        self.status.emit("スケッチの編集中ではありません")
                if labels or geos or feats:
                    pts = []
                    for lb in labels:
                        pts.append(lb.world)
                        if lb.kind == "curve":
                            pts.append(lb.dir_a)
                            pts.append(lb.dir_b)
                    for g in geos:
                        pts.append(g.world)
                        for line in g.lines:
                            pts.extend(line)
                    # the app answers a limited number of points per call
                    scr = []
                    for k in range(0, len(pts), 500) if pts else ():
                        r = self.ctl.call("ui.worldToScreen", {"points": pts[k:k + 500]})
                        if not r.get("ok") or len(r["result"]) != len(pts[k:k + 500]):
                            scr = None
                            break
                        scr.extend(r["result"])
                    if scr is not None:
                        # where the sketch's dimension texts are, for bubbles to keep off
                        dims = []
                        if labels and any(t.get("note") for t in targets.values()):
                            us = self.ctl.call("ui.selection")
                            if us.get("ok"):
                                dims = [(d["x"], d["y"]) for d in us["result"].get("dimensions", [])
                                        if "x" in d and "y" in d]
                        self.dims.emit(dims)
                        self.frame.emit((labels, scr, viewport, geos, feats))
                else:
                    self.frame.emit(None)
                    time.sleep(SKETCH_EVERY)
                    continue
            except (OSError, ConnectionError, ValueError) as e:
                self.ctl.close()
                labels, geos, viewport = [], [], None
                cache.clear()
                self.frame.emit(None)
                self.status.emit(f"SolidCraft に接続できません: {e}")
                time.sleep(2)
                continue
            dt = time.time() - t0
            time.sleep(max(0.0, 1.0 / PROJECT_HZ - dt))


# ---------------------------------------------------------------- window tracking


def solidcraft_windows():
    """(main hwnd, [other visible top-level hwnds of the app])."""
    try:
        pid = int(open(os.path.join(CONTROL_DIR, "current.pid")).read().strip())
    except (OSError, ValueError):
        return None, []
    found = []

    @ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
    def cb(h, _):
        p = W.DWORD()
        user32.GetWindowThreadProcessId(h, ctypes.byref(p))
        if p.value == pid and user32.IsWindowVisible(h):
            r = W.RECT()
            user32.GetClientRect(h, ctypes.byref(r))
            if r.right > 0 and r.bottom > 0:
                found.append((r.right * r.bottom, h))
        return True

    user32.EnumWindows(cb, 0)
    if not found:
        return None, []
    found.sort(reverse=True)
    return found[0][1], [h for _, h in found[1:]]


def client_rect_on_screen(h):
    r = W.RECT()
    user32.GetClientRect(h, ctypes.byref(r))
    pt = W.POINT(0, 0)
    user32.ClientToScreen(h, ctypes.byref(pt))
    return QRect(pt.x, pt.y, r.right, r.bottom)


def window_rect(h):
    r = W.RECT()
    user32.GetWindowRect(h, ctypes.byref(r))
    return QRect(r.left, r.top, r.right - r.left, r.bottom - r.top)


def app_is_foreground(main, others):
    if os.environ.get("SC_OVERLAY_ALWAYS"):
        return True
    fg = user32.GetForegroundWindow()
    if not fg:
        return False
    p_fg, p_main = W.DWORD(), W.DWORD()
    user32.GetWindowThreadProcessId(fg, ctypes.byref(p_fg))
    user32.GetWindowThreadProcessId(main, ctypes.byref(p_main))
    if p_fg.value == p_main.value:
        return True
    # our own overlay or tray menu
    return p_fg.value == os.getpid()


# ---------------------------------------------------------------- overlay


COL = {
    "curve": QColor(255, 255, 255),
    "construction": QColor(255, 170, 60),
    "fixed": QColor(200, 150, 255),
    "point": QColor(150, 220, 255),
    "bg": QColor(20, 22, 28, 190),
    "sel_bg": QColor(255, 215, 0, 235),
    "sel_fg": QColor(0, 0, 0),
    "free": QColor(110, 200, 255),
}


# ---------------------------------------------------------------- expected constraints

DIMENSION_TYPES = {"length", "distance", "distance_x", "distance_y", "diameter", "radius",
                   "line_angle", "angle", "offset_distance"}
EXPECT_ALIASES = {"coincident": {"coincident", "point_on_curve"},
                  "dimension": DIMENSION_TYPES}


def constraint_refs(c, curves, points):
    """The ids a constraint ties: its l/c/a/b fields index curves, p/q points."""
    out = set()
    for k, v in c.items():
        if not isinstance(v, int) or isinstance(v, bool):
            continue
        if k in ("l", "c", "a", "b") and 0 <= v < len(curves):
            out.add(curves[v]["id"])
        elif k in ("p", "q") and 0 <= v < len(points):
            out.add(points[v]["id"])
    if isinstance(c.get("output"), str):
        out.add(c["output"])
    return out


# words in a bubble that name a constraint, for marks given without --expect
NOTE_WORDS = [
    ("constrained", ("未拘束", "拘束されていない", "拘束されてない", "拘束が残", "自由度")),
    ("perpendicular", ("直交", "垂直に交わ", "直角")),
    ("parallel", ("平行",)),
    ("horizontal", ("水平",)),
    ("vertical", ("垂直",)),
    ("tangent", ("接線", "接する", "接して")),
    ("midpoint", ("中点",)),
    ("equal", ("等しく", "同じ長さ", "等長")),
    ("coincident", ("一致", "重ね", "の上に")),
    ("dimension", ("寸法", "長さ", "距離", "直径", "半径", "角度", "mm")),
]


def guess_expect(note):
    """The constraint a bubble's text asks for, or None. A question is not a
    request, so text with ？ or ? is left alone."""
    if not note or "？" in note or "?" in note:
        return None
    for kind, words in NOTE_WORDS:
        if any(w in note for w in words):
            return kind
    return None


def expectation_met(mark, sk):
    """Whether the sketch now has the constraint the mark asks for: one of the
    expected type that ties every id of the mark."""
    want = mark.get("expect") or guess_expect(mark.get("note"))
    if not want:
        return False
    types = EXPECT_ALIASES.get(want, {want})
    ids = set(mark.get("ids") or [])
    curves, points = sk.get("curves", []), sk.get("points", [])
    if want == "constrained":
        # "未拘束ですよー": done once every id is fully constrained, or the
        # whole sketch is (dof 0)
        if sk.get("dof") == 0:
            return True
        by_id = {e["id"]: e for e in curves + points}
        return bool(ids) and all(i in by_id and by_id[i].get("fully_constrained")
                                 for i in ids)
    # a point given with curves ("l3 と a1 を正接に、つなぎ目は p10") only shows
    # where: a constraint between the curves is enough
    curve_ids = {c["id"] for c in curves}
    wanted = [ids]
    if ids & curve_ids and ids - curve_ids and want not in ("coincident", "midpoint"):
        wanted.append(ids & curve_ids)
    for c in sk.get("constraints", []):
        if want != "any" and c.get("type") not in types:
            continue
        refs = constraint_refs(c, curves, points)
        if any(w <= refs for w in wanted):
            return True
    return False


# ---------------------------------------------------------------- history bar (features)

FEATURE_WORDS = [
    ("unsuppress", ("抑制を外", "抑制解除", "抑制を解除", "解除")),
    ("suppress", ("抑制",)),
    ("delete", ("削除",)),
    ("roll", ("ロールバック", "マーカー", "巻き戻")),
]


def guess_feature_expect(note):
    if not note or "？" in note or "?" in note:
        return None
    for kind, words in FEATURE_WORDS:
        if any(w in note for w in words):
            return kind
    return None


def find_feature(which, timeline):
    """feature:8 (its id) or feature:PinBevel (its name) -> its timeline entry."""
    for f in timeline:
        if (which.isdigit() and f.get("id") == int(which)) or f.get("name") == which:
            return f
    return None


def feature_expect_met(mark, timeline):
    """suppress / unsuppress / delete / roll, for every feature: id of the mark."""
    want = mark.get("expect") or guess_feature_expect(mark.get("note"))
    ids = [i[len("feature:"):] for i in mark.get("ids") or [] if i.startswith("feature:")]
    if want not in ("suppress", "unsuppress", "delete", "roll") or not ids:
        return False
    for which in ids:
        f = find_feature(which, timeline)
        if want == "delete":
            ok = f is None
        elif f is None:
            return False
        elif want == "suppress":
            ok = bool(f.get("suppressed"))
        elif want == "unsuppress":
            ok = not f.get("suppressed")
        else:   # roll: the marker sits right after this feature
            k = timeline.index(f)
            ok = (not f.get("rolled_back")
                  and (k + 1 == len(timeline) or bool(timeline[k + 1].get("rolled_back"))))
        if not ok:
            return False
    return True


class Feat:
    """A history-bar icon: pointed at by a mark, or just suppressed (a badge)."""
    __slots__ = ("text", "pos", "target", "suppressed", "side")

    def __init__(self, text, pos, target, suppressed, side=0):
        self.text, self.pos, self.target, self.suppressed = text, pos, target, suppressed
        self.side = side          # -1 / +1: off the bar to the left / right


def build_feats(fmarks, timeline, handles):
    hpos = {h["name"]: (h["x"], h["y"]) for h in handles or [] if "name" in h}
    left = hpos.get("history:last", (0, 0))[0] + 22
    right = hpos.get("history:timeline-view", (1e9, 0))[0] - 22
    shown = [k for k, f in enumerate(timeline) if f"timeline:{f.get('name')}" in hpos]
    bar_y = next((y for n, (x, y) in hpos.items() if n.startswith("timeline:")), None)

    def place(f):
        p = hpos.get(f"timeline:{f.get('name')}")
        if p and left <= p[0] <= right:
            return p, 0
        k = timeline.index(f)
        if p:
            side = -1 if p[0] < left else 1
        else:
            side = -1 if shown and k < shown[0] else 1
        return (left if side < 0 else right, p[1] if p else bar_y), side

    feats, marked = [], set()
    for fid, mark in fmarks.items():
        f = find_feature(fid[len("feature:"):], timeline)
        if f is None or bar_y is None:
            continue
        pos, side = place(f)
        feats.append(Feat(f.get("name", fid), pos, mark, bool(f.get("suppressed")), side))
        marked.add(f.get("id"))
    for f in timeline:
        if f.get("suppressed") and f.get("id") not in marked and bar_y is not None:
            pos, side = place(f)
            if side == 0:
                feats.append(Feat(f.get("name", ""), pos, None, True))
    return feats


DONE_SECONDS = 4.0     # how long "できた！" stays before the mark goes away


def record_done(key):
    """Mark a mark as done in highlight.json; it disappears DONE_SECONDS later."""
    try:
        with open(HIGHLIGHT_FILE, encoding="utf-8") as f:
            h = json.load(f)
    except (OSError, ValueError):
        return
    now = time.time()
    for m in h.get("marks", []):
        if m.get("key") == key and not m.get("done"):
            m["done"] = True
            m["done_at"] = now
            m["until"] = now + DONE_SECONDS
    tmp = HIGHLIGHT_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(h, f, ensure_ascii=False, indent=1)
    os.replace(tmp, HIGHLIGHT_FILE)


ANSWERS = ("Yes!", "No!", "部分的にそう")
ANSWER_LOG = os.path.join(os.path.dirname(HIGHLIGHT_FILE), "answers.jsonl")


def record_answer(key, answer):
    """Write the person's answer into its mark (sc_point.py --wait reads it)
    and append it to answers.jsonl."""
    try:
        with open(HIGHLIGHT_FILE, encoding="utf-8") as f:
            h = json.load(f)
    except (OSError, ValueError):
        return
    question = ""
    for m in h.get("marks", []):
        if m.get("key") == key:
            m["answer"] = answer
            m["answered_at"] = time.time()
            question = m.get("note", "")
    tmp = HIGHLIGHT_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(h, f, ensure_ascii=False, indent=1)
    os.replace(tmp, HIGHLIGHT_FILE)
    with open(ANSWER_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"key": key, "question": question, "answer": answer,
                            "at": time.time()}, ensure_ascii=False) + "\n")


class AskPanel(QWidget):
    """The clickable answer buttons under a question bubble. The overlay
    itself lets clicks through, so the buttons live in a window of their own."""

    HEIGHT, GAP, PAD = 34, 6, 28
    STYLES = {"Yes!": "#1fa55a", "No!": "#d83a3a", "部分的にそう": "#d98a00"}
    OTHER = ["#2f7de1", "#8a4fe0", "#d93fa0", "#178f8f", "#6b7280"]
    answered = Signal(str, str)

    @classmethod
    def font(cls):
        return QFont("Yu Gothic UI", 11, QFont.Bold)

    @classmethod
    def measure(cls, choices):
        fm = QFontMetrics(cls.font())
        w = sum(fm.horizontalAdvance(c) + cls.PAD for c in choices) + cls.GAP * (len(choices) - 1)
        return w, cls.HEIGHT

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.Tool | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        from PySide6.QtWidgets import QHBoxLayout
        self.lay = QHBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.lay.setSpacing(self.GAP)
        self.key = None
        self.choices = None

    def set_choices(self, choices):
        if choices == self.choices:
            return
        from PySide6.QtWidgets import QPushButton
        while self.lay.count():
            self.lay.takeAt(0).widget().deleteLater()
        self.choices = list(choices)
        fm = QFontMetrics(self.font())
        for i, a in enumerate(self.choices):
            col = self.STYLES.get(a, self.OTHER[i % len(self.OTHER)])
            b = QPushButton(a)
            b.setFixedWidth(fm.horizontalAdvance(a) + self.PAD)
            b.setCursor(Qt.PointingHandCursor)
            b.setStyleSheet(
                f"QPushButton {{ background: {col}; color: white; border: 2px solid white;"
                f" border-radius: 8px; font: bold 11pt 'Yu Gothic UI'; padding: 2px 4px; }}"
                f"QPushButton:hover {{ background: white; color: {col}; }}")
            b.clicked.connect(lambda _=False, a=a: self.answered.emit(self.key or "", a))
            self.lay.addWidget(b)


class Overlay(QWidget):
    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.Tool
                         | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.show_labels = True
        self.show_points = True
        self.data = None
        self.owner = None
        self.client = QRect()
        self.clip = QRegion()
        self.f_curve = QFont("Cascadia Mono", 10, QFont.Bold)
        self.f_cons = QFont("Cascadia Mono", 10, QFont.Bold)
        self.f_cons.setItalic(True)
        self.f_point = QFont("Cascadia Mono", 8)
        self.timer = QTimer(self, interval=100, timeout=self.track)
        self.timer.start()
        self.notices = []            # [(text, since)]
        self.dims = []               # screen points of the sketch's dimension texts
        self.bubble_memory = {}      # mark key -> last chosen bubble place
        self.ask_req = None          # (mark key, global rect for the buttons)
        self.ask_panel = AskPanel()
        self.ask_panel.answered.connect(self.on_answer)
        self.party = None            # (start time, sketch name, confetti)
        self.party_timer = QTimer(self, interval=33, timeout=self.update)

    def on_frame(self, data):
        self.data = data
        self.update()

    def place_ask(self):
        panel = self.ask_panel
        if not self.ask_req or not self.isVisible():
            if panel.isVisible():
                panel.hide()
            return
        key, rect, choices = self.ask_req
        panel.key = key
        panel.set_choices(choices)
        if panel.geometry() != rect:
            panel.setGeometry(rect)
        if not panel.isVisible():
            panel.show()
            # owned by the overlay: always just above it
            user32.SetWindowLongPtrW.argtypes = [W.HWND, ctypes.c_int, ctypes.c_ssize_t]
            user32.SetWindowLongPtrW(int(panel.winId()), -8, int(self.winId()))

    def on_answer(self, key, answer):
        record_answer(key, answer)
        self.ask_req = None
        self.ask_panel.hide()
        # show the answer at once, before the next poll re-reads the marks
        if self.data:
            for lb in self.data[0]:
                if lb.target is not None and lb.target.get("key") == key:
                    lb.target["answer"] = answer
            for g in list(self.data[3]) + list(self.data[4]):
                if g.target is not None and g.target.get("key") == key:
                    g.target["answer"] = answer
        self.update()

    PARTY_SECONDS = 3.5

    def on_celebrate(self, name):
        import random
        cols = [QColor(255, 80, 200), QColor(255, 210, 0), QColor(40, 200, 255),
                QColor(80, 220, 120), QColor(255, 140, 0), QColor(170, 110, 255)]
        bits = [(random.random(), random.uniform(-0.3, 0), random.uniform(0.25, 0.6),
                 random.uniform(-0.08, 0.08), random.uniform(0, 6.28), random.choice(cols))
                for _ in range(140)]
        self.party = (time.time(), name, bits)
        self.party_timer.start()

    def draw_party(self, p, view):
        t0, name, bits = self.party
        t = time.time() - t0
        if t > self.PARTY_SECONDS:
            self.party = None
            self.party_timer.stop()
            return
        fade = min(1.0, (self.PARTY_SECONDS - t) / 0.8)
        p.save()
        for x, y0, vy, vx, spin, col in bits:
            x_px = view.left() + (x + vx * t) * view.width()
            y_px = view.top() + (y0 + vy * t) * view.height()
            c = QColor(col)
            c.setAlphaF(fade)
            p.save()
            p.translate(x_px, y_px)
            p.rotate(math.degrees(spin + t * 8))
            p.setPen(Qt.NoPen)
            p.setBrush(c)
            p.drawRect(QRectF(-4, -2, 8, 4))
            p.restore()
        # the banner pops in, then settles
        scale = 1.0 + 0.25 * max(0.0, 1 - t * 4)
        text = f"🎉 完全拘束！ {name} 🎉"
        f = QFont("Yu Gothic UI", int(26 * scale), QFont.Bold)
        fm = QFontMetrics(f)
        w, h = fm.horizontalAdvance(text) + 48, fm.height() + 24
        box = QRectF(view.center().x() - w / 2, view.top() + view.height() * 0.2, w, h)
        bg = QColor(30, 160, 90)
        bg.setAlphaF(0.92 * fade)
        p.setPen(Qt.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(box, 14, 14)
        fg = QColor(255, 255, 255)
        fg.setAlphaF(fade)
        p.setPen(fg)
        p.setFont(f)
        p.drawText(box, Qt.AlignCenter, text)
        p.restore()

    def track(self):
        main, others = solidcraft_windows()
        # stays while SolidCraft is in the background too: the overlay is owned
        # by SolidCraft's window, so it sits just above it in the z-order and
        # other apps' windows cover it the way they cover SolidCraft
        visible = (self.show_labels and main is not None
                   and (self.data is not None or self.notice_on())
                   and not user32.IsIconic(main) and user32.IsWindowVisible(main))
        if not visible:
            if self.isVisible():
                self.hide()
            if self.ask_panel.isVisible():
                self.ask_panel.hide()
            return
        if main != self.owner:
            self.owner = main
            if self.isVisible():
                self.hide()          # re-shown below with the new owner
        if not self.isVisible():
            self.show()
            hwnd = int(self.winId())
            # GWLP_HWNDPARENT sets the owner: an owned window always stays just
            # above its owner, and goes behind other apps together with it
            user32.SetWindowLongPtrW.argtypes = [W.HWND, ctypes.c_int, ctypes.c_ssize_t]
            user32.SetWindowLongPtrW(hwnd, -8, main)
        client = client_rect_on_screen(main)
        if client != self.client:
            self.client = client
            self.setGeometry(client)
        # leave the app's floating panels (dialogs, browser) uncovered
        region = QRegion(QRect(0, 0, client.width(), client.height()))
        for h in others:
            region = region.subtracted(QRegion(window_rect(h).translated(-client.x(), -client.y())))
        self.clip = region
        self.update()

    @staticmethod
    def edge_arrow(p, view, inner, pos, col, text):
        """An arrow on the view's edge pointing at an id that is off screen."""
        c = view.center()
        dx, dy = pos[0] - c.x(), pos[1] - c.y()
        n = math.hypot(dx, dy) or 1.0
        ux, uy = dx / n, dy / n
        # walk from the centre to the inner rectangle's border
        ts = []
        if ux:
            ts.append(((inner.right() if ux > 0 else inner.left()) - c.x()) / ux)
        if uy:
            ts.append(((inner.bottom() if uy > 0 else inner.top()) - c.y()) / uy)
        t = min(t for t in ts if t > 0)
        tip = (c.x() + ux * t, c.y() + uy * t)
        size = 18
        left = (tip[0] - ux * size - uy * size * 0.6, tip[1] - uy * size + ux * size * 0.6)
        right = (tip[0] - ux * size + uy * size * 0.6, tip[1] - uy * size - ux * size * 0.6)
        from PySide6.QtCore import QPointF
        from PySide6.QtGui import QPolygonF
        p.setPen(Qt.NoPen)
        p.setBrush(col)
        p.drawPolygon(QPolygonF([QPointF(*tip), QPointF(*left), QPointF(*right)]))
        f = QFont("Cascadia Mono", 10, QFont.Bold)
        fm = QFontMetrics(f)
        w, h = fm.horizontalAdvance(text) + 10, fm.height() + 2
        bx = tip[0] - ux * (size + 6) - w / 2 - ux * w / 2
        by = tip[1] - uy * (size + 6) - h / 2 - uy * h / 2
        box = QRectF(bx, by, w, h)
        p.drawRoundedRect(box, 3, 3)
        p.setFont(f)
        p.setPen(Qt.white)
        p.drawText(box, Qt.AlignCenter, text)

    SUPPRESSED = QColor(255, 140, 0)     # orange: never paired with green or red

    def draw_feat(self, p, ft, pulse, note_at):
        """A history-bar icon: a suppressed badge, and for a mark a pulsing frame
        with the feature's name, or an arrow at the bar's end when it's off the bar."""
        from PySide6.QtCore import QPointF
        from PySide6.QtGui import QPolygonF
        x, y = ft.pos
        if ft.suppressed:
            # a small orange badge with a slash above the icon
            p.setPen(Qt.NoPen)
            p.setBrush(self.SUPPRESSED)
            p.drawEllipse(QPointF(x + 10, y - 12), 6, 6)
            p.setPen(QPen(Qt.white, 2))
            p.drawLine(QPointF(x + 7, y - 9), QPointF(x + 13, y - 15))
        if ft.target is None:
            return
        col = mark_color(ft.target)
        f = QFont("Cascadia Mono", 10, QFont.Bold)
        fm = QFontMetrics(f)
        text = ft.text + ("（抑制中）" if ft.suppressed else "")
        if ft.target.get("done"):
            text = ft.text
        w, h = fm.horizontalAdvance(text) + 12, fm.height() + 4
        if ft.side:
            # off the bar: an arrow at its end, pointing the way to scroll
            tip = QPointF(x + 14 * ft.side, y)
            base = x - 2 * ft.side
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            p.drawPolygon(QPolygonF([tip, QPointF(base, y - 10), QPointF(base, y + 10)]))
            box = QRectF(x - (w + 4 if ft.side > 0 else -4), y - 24 - h, w, h)
            p.drawRoundedRect(box, 4, 4)
            p.setFont(f)
            p.setPen(Qt.white)
            p.drawText(box, Qt.AlignCenter, text)
            note_at.setdefault(ft.target["_i"], ((box.center().x(), box.top()), ft.target))
            return
        glow = QColor(col.red(), col.green(), col.blue(), int(120 + 120 * pulse))
        r = 17 + 3 * pulse
        p.setPen(QPen(glow, 3 + 2 * pulse))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(x - r, y - r, 2 * r, 2 * r), 6, 6)
        box = QRectF(x - w / 2, y - r - 8 - h, w, h)
        p.setPen(Qt.NoPen)
        p.setBrush(col)
        p.drawRoundedRect(box, 4, 4)
        p.setFont(f)
        p.setPen(Qt.white)
        p.drawText(box, Qt.AlignCenter, text)
        note_at.setdefault(ft.target["_i"], ((x, box.top()), ft.target))

    NOTICE_SECONDS = 6.0

    def on_notice(self, text):
        self.notices = [(t, s) for t, s in self.notices if time.time() - s < self.NOTICE_SECONDS]
        self.notices.append((text, time.time()))
        self.track()

    def notice_on(self):
        return any(time.time() - s < self.NOTICE_SECONDS for _, s in self.notices)

    def draw_notices(self, p, view):
        """Short messages in the top-left corner of the 3D view, fading out."""
        f = QFont("Yu Gothic UI", 11, QFont.Bold)
        fm = QFontMetrics(f)
        y = view.top() + 160          # below the ribbon, which floats over the view
        for text, since in self.notices:
            age = time.time() - since
            if age >= self.NOTICE_SECONDS:
                continue
            fade = min(1.0, (self.NOTICE_SECONDS - age) / 1.0)
            w, h = fm.horizontalAdvance(text) + 24, fm.height() + 12
            box = QRectF(view.left() + 16, y, w, h)
            bg = QColor(40, 110, 220)
            bg.setAlphaF(0.92 * fade)
            p.setPen(Qt.NoPen)
            p.setBrush(bg)
            p.drawRoundedRect(box, 8, 8)
            fg = QColor(255, 255, 255)
            fg.setAlphaF(fade)
            p.setPen(fg)
            p.setFont(f)
            p.drawText(box, Qt.AlignCenter, text)
            y += h + 6

    def paintEvent(self, _):
        if not self.data:
            if self.notice_on():
                p = QPainter(self)
                p.setClipRegion(self.clip)
                self.draw_notices(p, QRectF(0, 34, self.width(), self.height() - 34))
                p.end()
            return
        labels, scr, vp, geos, feats = self.data
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        region = self.clip
        if vp:
            region = region.intersected(QRegion(QRect(int(vp[0]), int(vp[1]), int(vp[2]), int(vp[3]))))
        p.setClipRegion(region)

        placed = []
        items = []
        i = 0
        for lb in labels:
            pos = scr[i]
            i += 1
            a = b = None
            if lb.kind == "curve":
                a, b = scr[i], scr[i + 1]
                i += 2
            if pos is None:
                continue
            if lb.kind == "point" and not self.show_points and not lb.target:
                continue
            items.append((lb, pos, a, b))
        geo_items = []                   # (geo, label pos, [screen polylines])
        for g in geos:
            pos = scr[i]
            i += 1
            polys = []
            for line in g.lines:
                pl = scr[i:i + len(line)]
                i += len(line)
                if all(q is not None for q in pl):
                    polys.append(pl)
            geo_items.append((g, pos, polys))
        # pointed-at first, then selected, then curves, then points
        items.sort(key=lambda t: (t[0].target is None, not t[0].selected, t[0].kind != "curve"))

        # "ここやで": pulsing marks under everything else
        view = QRectF(*vp) if vp else QRectF(self.rect())
        inner = view.adjusted(24, 24, -24, -24)
        pulse = 0.5 + 0.5 * math.sin(time.time() * 6)
        note_at = {}                     # mark index -> screen point of its first id
        # marks whose id the person has just selected: "それそれ！"
        found = {lb.target["_i"] for lb, *_ in items if lb.target is not None and lb.selected}
        for lb, pos, a, b in items:
            if lb.target is None:
                continue
            col = mark_color(lb.target)
            inside = inner.contains(pos[0], pos[1])
            if not inside:
                self.edge_arrow(p, view, inner, pos, col, lb.text)
                continue
            note_at.setdefault(lb.target["_i"], (pos, lb.target))
            glow = QColor(col.red(), col.green(), col.blue(), int(90 + 120 * pulse))
            if lb.kind == "curve" and lb.text.startswith("l") and a and b:
                p.setPen(QPen(glow, 9 + 4 * pulse, Qt.SolidLine, Qt.RoundCap))
                p.drawLine(int(a[0]), int(a[1]), int(b[0]), int(b[1]))
            else:
                p.setPen(QPen(glow, 4))
                p.setBrush(Qt.NoBrush)
                r = 14 + 8 * pulse
                p.drawEllipse(int(pos[0] - r), int(pos[1] - r), int(2 * r), int(2 * r))
        from PySide6.QtCore import QPointF
        from PySide6.QtGui import QPainterPath
        for g, pos, polys in geo_items:
            col = mark_color(g.target)
            width = {"body": 3, "face": 6, "edge": 7}[g.kind] + 3 * pulse
            glow = QColor(col.red(), col.green(), col.blue(), int(110 + 120 * pulse))
            p.setPen(QPen(glow, width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.setBrush(Qt.NoBrush)
            for pl in polys:
                path = QPainterPath(QPointF(*pl[0]))
                for q in pl[1:]:
                    path.lineTo(QPointF(*q))
                p.drawPath(path)
            if pos is None:
                continue
            if not inner.contains(pos[0], pos[1]):
                self.edge_arrow(p, view, inner, pos, col, g.text)
                continue
            if g.kind == "face":
                r = 10 + 6 * pulse
                p.setPen(QPen(glow, 4))
                p.drawEllipse(QPointF(*pos), r, r)
            note_at.setdefault(g.target["_i"], (pos, g.target))
            f = QFont("Cascadia Mono", 10, QFont.Bold)
            fm = QFontMetrics(f)
            w, h = fm.horizontalAdvance(g.text) + 10, fm.height() + 2
            box = QRectF(pos[0] + 12, pos[1] + 8, w, h)
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            p.drawRoundedRect(box, 3, 3)
            p.setFont(f)
            p.setPen(Qt.white)
            p.drawText(box, Qt.AlignCenter, g.text)

        # the history bar sits below the 3D view: draw it with the panels-only clip
        p.setClipRegion(self.clip)
        for ft in feats:
            self.draw_feat(p, ft, pulse, note_at)
        # bubbles: say what each one says and how big it is, place them all so
        # their leader lines don't cross, then draw red/blue last, on top
        ask = None
        reqs = []
        for pos, mark in note_at.values():
            asking = (bool(mark.get("ask")) and not mark.get("answer")
                      and not any(r["asking"] for r in reqs))
            note = mark.get("note") or ""
            # できた！ and それそれ！ go on a line of their own above the
            # instruction, which always stays readable
            if mark.get("done"):
                note = f"できた！✓\n{note}" if note else "できた！✓"
                asking = False
            elif mark.get("answer"):
                note = f"{note} → {mark['answer']}" if note else mark["answer"]
            elif not asking and mark["_i"] in found:
                note = f"それそれ！\n{note}" if note else "それそれ！"
            if not note:
                continue
            col = mark_color(mark)
            f = QFont("Yu Gothic UI", 12, QFont.Bold)
            fm = QFontMetrics(f)
            lines = note.split("\n")
            w = max(fm.horizontalAdvance(s) for s in lines) + 20
            h = fm.height() * len(lines) + 10
            choices, aw, ah = None, 0, 0
            if asking:                    # room for the answer buttons
                choices = mark.get("choices") or list(ANSWERS)
                aw, ah = AskPanel.measure(choices)
                w = max(w, aw + 16)
                h += ah + 8
            reqs.append({"key": mark.get("key") or str(mark["_i"]), "anchor": (pos[0], pos[1]),
                         "w": w, "h": h, "mark": mark, "note": note, "col": col, "f": f,
                         "fm": fm, "asking": asking, "choices": choices, "aw": aw, "ah": ah,
                         "prio": bubble_priority(mark, asking),
                         "place": mark.get("place") or "auto"})
        obstacles = [QRectF(x - 45, y - 11, 90, 22) for x, y in self.dims]
        obstacles += [QRectF(pos[0] - 22, pos[1] - 12, 44, 24) for _, pos, _, _ in items]
        boxes = layout_bubbles(reqs, obstacles, view, self.bubble_memory)
        for r in sorted(reqs, key=lambda r: r["prio"]):
            box, col, f, fm = boxes[r["key"]], r["col"], r["f"], r["fm"]
            mark, note, asking = r["mark"], r["note"], r["asking"]
            choices, aw, ah = r["choices"], r["aw"], r["ah"]
            pos = r["anchor"]
            end = leader_end(pos, box)
            p.setPen(QPen(col, 2))
            p.drawLine(QPointF(*pos), QPointF(*end))
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            p.drawRoundedRect(box, 6, 6)
            p.setPen(Qt.white)
            p.setFont(f)
            if asking:
                text_box = QRectF(box.left(), box.top(), box.width(), fm.height() + 10)
                p.drawText(text_box, Qt.AlignCenter, note)
                bx = box.center().x() - aw / 2
                by = box.bottom() - ah - 8
                tl = self.mapToGlobal(QRectF(bx, by, 0, 0).topLeft().toPoint())
                ask = (mark.get("key"), QRect(tl.x(), tl.y(), int(aw), int(ah)), choices)
            else:
                p.drawText(box, Qt.AlignCenter, note)
        self.ask_req = ask
        QTimer.singleShot(0, self.place_ask)

        for lb, pos, a, b in items:
            font = self.f_point if lb.kind == "point" else (self.f_cons if lb.construction else self.f_curve)
            fm = QFontMetrics(font)
            tw, th = fm.horizontalAdvance(lb.text) + 8, fm.height() + 2
            x, y = pos
            cands = []
            if lb.kind == "curve" and a and b:
                dx, dy = b[0] - a[0], b[1] - a[1]
                n = math.hypot(dx, dy) or 1.0
                nx, ny = -dy / n, dx / n      # normal in screen space
                tx, ty = dx / n, dy / n
                for off, along in ((12, 0), (-12, 0), (22, 0), (-22, 0), (12, 18), (12, -18),
                                   (-12, 18), (-12, -18), (34, 0), (-34, 0)):
                    cx = x + nx * (off + (tw / 2) * abs(nx) * (1 if off > 0 else -1) * 0.6) + tx * along
                    cy = y + ny * (off + (th / 2) * abs(ny) * (1 if off > 0 else -1) * 0.6) + ty * along
                    cands.append(QRectF(cx - tw / 2, cy - th / 2, tw, th))
            else:
                for ox, oy in ((6, -th - 2), (6, 2), (-tw - 6, -th - 2), (-tw - 6, 2)):
                    cands.append(QRectF(x + ox, y + oy, tw, th))
            rect = None
            for c in cands:
                if not any(c.intersects(o) for o in placed):
                    rect = c
                    break
            if rect is None:
                if lb.kind == "point" and not lb.selected:
                    continue           # crowded: drop point labels
                rect = cands[0]
            placed.append(rect.adjusted(-1, -1, 1, 1))

            if lb.target is not None:
                bg, fg = mark_color(lb.target), QColor(255, 255, 255)
            elif lb.selected:
                bg, fg = COL["sel_bg"], COL["sel_fg"]
            else:
                bg = COL["bg"]
                if lb.kind == "point":
                    fg = COL["point"]
                elif lb.construction:
                    fg = COL["construction"]
                elif lb.fixed:
                    fg = COL["fixed"]
                else:
                    fg = COL["curve"]
            # leader to the anchor when the label moved away
            if lb.kind == "curve":
                p.setPen(QPen(QColor(fg.red(), fg.green(), fg.blue(), 120), 1))
                p.drawLine(int(x), int(y), int(rect.center().x()), int(rect.center().y()))
            p.setPen(Qt.NoPen)
            p.setBrush(bg)
            p.drawRoundedRect(rect, 3, 3)
            if lb.construction and not lb.selected:
                p.setPen(QPen(COL["construction"], 1, Qt.DashLine))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(rect, 3, 3)
            if lb.free and lb.kind == "curve" and not lb.selected:
                # small dot: this curve is not fully constrained yet
                p.setPen(Qt.NoPen)
                p.setBrush(COL["free"])
                p.drawEllipse(rect.topRight() + QRectF(-3, -1, 5, 5).topLeft(), 2.5, 2.5)
            p.setFont(font)
            p.setPen(fg)
            p.drawText(rect, Qt.AlignCenter, lb.text)
            if lb.kind == "point":
                p.setPen(Qt.NoPen)
                p.setBrush(fg)
                p.drawEllipse(int(x) - 2, int(y) - 2, 4, 4)
        if self.party:
            self.draw_party(p, view)
        if self.notice_on():
            self.draw_notices(p, view)
        p.end()


# ---------------------------------------------------------------- hotkeys


class Hotkeys(QObject):
    pressed = Signal(int)

    def run(self):
        MOD = 0x0001 | 0x0002 | 0x4000  # Alt | Ctrl | NoRepeat
        keys = {1: ord("L"), 2: ord("P"), 3: ord("Q")}
        for i, vk in keys.items():
            user32.RegisterHotKey(None, i, MOD, vk)
        msg = W.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == 0x0312:  # WM_HOTKEY
                self.pressed.emit(msg.wParam)


# ---------------------------------------------------------------- main


def tray_icon():
    pm = QPixmap(32, 32)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setBrush(QColor(40, 120, 220))
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(0, 0, 32, 32, 6, 6)
    p.setPen(Qt.white)
    p.setFont(QFont("Cascadia Mono", 14, QFont.Bold))
    p.drawText(pm.rect(), Qt.AlignCenter, "ID")
    p.end()
    return QIcon(pm)


def main():
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    ov = Overlay()

    poller = Poller()
    poller.frame.connect(ov.on_frame)
    poller.celebrate.connect(ov.on_celebrate)
    poller.notice.connect(ov.on_notice)
    poller.dims.connect(lambda d: setattr(ov, "dims", d))
    threading.Thread(target=poller.run, daemon=True).start()

    tray = QSystemTrayIcon(tray_icon())
    tray.setToolTip("SolidCraft ID 表示")
    menu = QMenu()
    a_lab = QAction("ID を表示  (Ctrl+Alt+L)", checkable=True, checked=True)
    a_pts = QAction("点の ID を表示  (Ctrl+Alt+P)", checkable=True, checked=True)
    a_stat = QAction("…", enabled=False)
    a_quit = QAction("終了  (Ctrl+Alt+Q)")
    for a in (a_lab, a_pts):
        menu.addAction(a)
    if os.environ.get("SC_OVERLAY_PARTY_TEST"):
        QTimer.singleShot(2500, lambda: ov.on_celebrate("テスト"))
    a_party = QAction("お祝いを試す")
    a_party.triggered.connect(lambda: ov.on_celebrate("テスト"))
    menu.addAction(a_party)
    menu.addSeparator()
    menu.addAction(a_stat)
    menu.addAction(a_quit)
    tray.setContextMenu(menu)
    tray.show()

    def set_labels(v):
        ov.show_labels = v
        a_lab.setChecked(v)
        ov.track()

    def set_points(v):
        ov.show_points = v
        a_pts.setChecked(v)
        ov.update()

    a_lab.toggled.connect(set_labels)
    a_pts.toggled.connect(set_points)
    a_quit.triggered.connect(app.quit)
    poller.status.connect(a_stat.setText)

    hk = Hotkeys()

    def on_hot(i):
        if i == 1:
            set_labels(not ov.show_labels)
        elif i == 2:
            set_points(not ov.show_points)
        elif i == 3:
            app.quit()

    hk.pressed.connect(on_hot)
    threading.Thread(target=hk.run, daemon=True).start()

    rc = app.exec()
    poller.running = False
    sys.exit(rc)


if __name__ == "__main__":
    main()
