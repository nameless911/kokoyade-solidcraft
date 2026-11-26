"""Point at sketch entities on the SolidCraft ID overlay ("ここやで").

  python sc_point.py l16 l17 --note "この2本を平行に"          # replace all marks
  python sc_point.py p3 p14 --add --key pick --color blue --note "この2点を選んでください"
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


def load():
    try:
        with open(HIGHLIGHT_FILE, encoding="utf-8") as f:
            h = json.load(f)
    except (OSError, ValueError):
        return []
    marks = h.get("marks")
    if marks is None:
        marks = [h] if h.get("ids") else []
    now = time.time()
    return [m for m in marks if not (m.get("until") and now > m["until"])]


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
    a = ap.parse_args()

    marks = load()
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
    m = {"key": key, "ids": a.ids, "note": a.note, "color": a.color}
    if a.sketch:
        m["sketch"] = a.sketch
    if a.sec > 0:
        m["until"] = time.time() + a.sec
    marks = [x for x in marks if x.get("key") != key] if a.add else []
    marks.append(m)
    save(marks)
    print(f"pointing at {' '.join(a.ids)} (key: {key})")


if __name__ == "__main__":
    main()
