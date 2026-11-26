"""Point at sketch entities on the SolidCraft ID overlay ("ここやで").

  python sc_point.py l16 l17 --note "この2本を平行に"          # replace all marks
  python sc_point.py p3 p14 --add --key pick --color blue --note "この2点を選んでください"
  python sc_point.py l7 --ask "この線を水平にしますか？" --wait 120  # ask; prints Yes! / No! / 部分的にそう
  python sc_point.py l7 --ask "水平にしますか？" --others "垂直がいい,あとで" --wait 120   # Yes! No! + your own
  python sc_point.py body:Body1 --ask "どの面に穴を開けますか？" --choices "上の面,下の面,側面"  # all your own
  python sc_point.py --answer l7                               # the answer to an earlier question
  python sc_point.py --remove pick                             # remove one mark
  python sc_point.py --clear                                   # remove every mark
  python sc_point.py --list

Display only: it writes %LOCALAPPDATA%\\sc_id_overlay\\highlight.json, which
sc_id_overlay.py reads. Ids are those of sketch.inspect for the sketch being
edited: l12, a1, c1, p8, l5.end, c1.center ...
Colors: pink (default), red, blue, green, orange, purple, or #rrggbb.
"""
import argparse
import json
import os
import sys
import time

HIGHLIGHT_FILE = os.path.join(os.environ["LOCALAPPDATA"], "sc_id_overlay", "highlight.json")


def load(keep_done=False):
    try:
        with open(HIGHLIGHT_FILE, encoding="utf-8") as f:
            h = json.load(f)
    except (OSError, ValueError):
        return []
    marks = h.get("marks")
    if marks is None:
        marks = [h] if h.get("ids") else []
    now = time.time()
    # a done mark that has faded out still answers --wait
    return [m for m in marks
            if not (m.get("until") and now > m["until"]) or (keep_done and m.get("done"))]


def save(marks):
    os.makedirs(os.path.dirname(HIGHLIGHT_FILE), exist_ok=True)
    tmp = HIGHLIGHT_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"marks": marks}, f, ensure_ascii=False, indent=1)
    os.replace(tmp, HIGHLIGHT_FILE)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ids", nargs="*", help="ids to point at")
    ap.add_argument("--note", default="", help="speech bubble next to the first id")
    ap.add_argument("--color", default="pink", help="pink, red, blue, green, orange, purple or #rrggbb")
    ap.add_argument("--key", default=None, help="name of this mark (default: the ids)")
    ap.add_argument("--sketch", default=None, help="only while this sketch is edited")
    ap.add_argument("--sec", type=float, default=0, help="seconds to keep it (0: until removed)")
    ap.add_argument("--add", action="store_true", help="keep the other marks")
    ap.add_argument("--remove", metavar="KEY", help="remove the mark with this key")
    ap.add_argument("--clear", action="store_true", help="remove every mark")
    ap.add_argument("--list", action="store_true", help="print the marks in force")
    ap.add_argument("--ask", metavar="QUESTION",
                    help="a question with Yes! / No! / 部分的にそう buttons on the bubble")
    ap.add_argument("--wait", type=float, default=0, metavar="SEC",
                    help="with --ask: wait this long for the answer and print it "
                         "(exit code 0 answered, 2 no answer)")
    ap.add_argument("--choices", metavar="A,B,C",
                    help="with --ask: the answer buttons, comma separated "
                         "(default: Yes!,No!,部分的にそう)")
    ap.add_argument("--others", metavar="A,B",
                    help="with --ask: keep Yes! and No! and put these after them, "
                         "in place of 部分的にそう (as many as you like)")
    ap.add_argument("--expect", metavar="TYPE",
                    help="the constraint this mark asks for: horizontal, vertical, parallel, "
                         "perpendicular, coincident, tangent, equal, midpoint, dimension, constrained (every id fully constrained) or any; "
                         "for feature: ids suppress, unsuppress, delete or roll. "
                         "Once the sketch has one tying all the ids, the bubble turns into "
                         "できた！✓ and the mark goes away; --wait prints done")
    ap.add_argument("--place", choices=["auto", "top", "bottom", "left", "right"], default="auto",
                    help="where the bubble goes from what it points at (default auto: "
                         "wherever its line crosses no other)")
    ap.add_argument("--answer", metavar="KEY", help="print the answer given to that mark, if any")
    a = ap.parse_args()

    marks = load()
    if a.answer:
        m = next((m for m in marks if m.get("key") == a.answer), None)
        print((m or {}).get("answer") or "(no answer yet)")
        sys.exit(0 if m and m.get("answer") else 2)
    if a.list:
        print(json.dumps(marks, ensure_ascii=False, indent=1))
        return
    if a.clear:
        save([])
        print("cleared")
        return
    if a.remove:
        kept = [m for m in marks if m.get("key") != a.remove]
        save(kept)
        print(f"removed {len(marks) - len(kept)} mark(s)")
        return
    if not a.ids:
        ap.error("give ids, or --remove / --clear / --list")
    key = a.key or " ".join(a.ids)
    m = {"key": key, "ids": a.ids, "note": a.ask or a.note, "color": a.color}
    if a.ask:
        m["ask"] = True
        split = lambda s: [c.strip() for c in s.split(",") if c.strip()]
        if a.choices:
            m["choices"] = split(a.choices)
        elif a.others:
            m["choices"] = ["Yes!", "No!"] + split(a.others)
    if a.expect:
        m["expect"] = a.expect
    if a.place != "auto":
        m["place"] = a.place
    if a.sketch:
        m["sketch"] = a.sketch
    if a.sec > 0:
        m["until"] = time.time() + a.sec
    marks = [x for x in marks if x.get("key") != key] if a.add else []
    marks.append(m)
    save(marks)
    print(f"pointing at {' '.join(a.ids)} (key: {key})")
    if (a.ask or a.expect) and a.wait > 0:
        end = time.time() + a.wait
        while time.time() < end:
            m = next((m for m in load(keep_done=True) if m.get("key") == key), None)
            if m is None:
                print("(the mark was removed)")
                sys.exit(2)
            if m.get("done"):
                print("done")
                return
            if m.get("answer"):
                print(m["answer"])
                return
            time.sleep(0.3)
        print("(no answer yet)")
        sys.exit(2)


if __name__ == "__main__":
    main()
