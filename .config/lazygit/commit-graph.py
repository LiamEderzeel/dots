#!/usr/bin/env python3
"""lazygit git.log.graphCmd: draws the commits panel graph as a kitty image.

Reads the commits from stdin, one per line: "<hash> <parent hashes...>\t<author>". Prints one line per
commit. The graph images are sent to kitty once via /dev/tty; the lines on stdout are Unicode placeholder
characters that point at the images, so lazygit scrolls and clips them like any other text.
"""
import base64
import fcntl
import hashlib
import json
import math
import os
import pickle
import re
import struct
import sys
import termios
import threading
import time

PLACEHOLDER = "\U0010EEEE"
CHUNK_ROWS = 25  # small, so that highlighting the selected commit only redraws the few images it touches; the placeholder row marks only go up to 297
DIACRITICS = [int(h, 16) for h in """
0305 030D 030E 0310 0312 033D 033E 033F 0346 034A 034B 034C 0350 0351 0352 0357 035B 0363 0364 0365 0366 0367 0368 0369
036A 036B 036C 036D 036E 036F 0483 0484 0485 0486 0487 0592 0593 0594 0595 0597 0598 0599 059C 059D 059E 059F 05A0 05A1
05A8 05A9 05AB 05AC 05AF 05C4 0610 0611 0612 0613 0614 0615 0616 0617 0657 0658 0659 065A 065B 065D 065E 06D6 06D7 06D8
06D9 06DA 06DB 06DC 06DF 06E0 06E1 06E2 06E4 06E7 06E8 06EB 06EC 0730 0732 0733 0735 0736 073A 073D 073F 0740 0741 0743
0745 0747 0749 074A 07EB 07EC 07ED 07EE 07EF 07F0 07F1 07F3 0816 0817 0818 0819 081B 081C 081D 081E 081F 0820 0821 0822
0823 0825 0826 0827 0829 082A 082B 082C 082D 0951 0953 0954 0F82 0F83 0F86 0F87 135D 135E 135F 17DD 193A 1A17 1A75 1A76
1A77 1A78 1A79 1A7A 1A7B 1A7C 1B6B 1B6D 1B6E 1B6F 1B70 1B71 1B72 1B73 1CD0 1CD1 1CD2 1CDA 1CDB 1CE0 1DC0 1DC1 1DC3 1DC4
1DC5 1DC6 1DC7 1DC8 1DC9 1DCB 1DCC 1DD1 1DD2 1DD3 1DD4 1DD5 1DD6 1DD7 1DD8 1DD9 1DDA 1DDB 1DDC 1DDD 1DDE 1DDF 1DE0 1DE1
1DE2 1DE3 1DE4 1DE5 1DE6 1DFE 20D0 20D1 20D4 20D5 20D6 20D7 20DB 20DC 20E1 20E7 20E9 20F0 2CEF 2CF0 2CF1 2DE0 2DE1 2DE2
2DE3 2DE4 2DE5 2DE6 2DE7 2DE8 2DE9 2DEA 2DEB 2DEC 2DED 2DEE 2DEF 2DF0 2DF1 2DF2 2DF3 2DF4 2DF5 2DF6 2DF7 2DF8 2DF9 2DFA
2DFB 2DFC 2DFD 2DFE 2DFF A66F A67C A67D A6F0 A6F1 A8E0 A8E1 A8E2 A8E3 A8E4 A8E5 A8E6 A8E7 A8E8 A8E9 A8EA A8EB A8EC A8ED
A8EE A8EF A8F0 A8F1 AAB0 AAB2 AAB3 AAB7 AAB8 AABE AABF AAC1 FE20 FE21 FE22 FE23 FE24 FE25 FE26 10A0F 10A38 1D185 1D186
1D187 1D188 1D189 1D1AA 1D1AB 1D1AC 1D1AD 1D242 1D243 1D244
""".split()]
assert len(DIACRITICS) == 297, len(DIACRITICS)


def terminal_size():
    try:
        fd = os.open("/dev/tty", os.O_RDONLY)
        rows, cols, xpx, ypx = struct.unpack("HHHH", fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\0" * 8))
        os.close(fd)
    except OSError:
        return 10, 20
    return (xpx // cols if xpx else 10), (ypx // rows if ypx else 20)




def kitty_colors():
    conf = os.path.join(os.environ.get("KITTY_CONFIG_DIRECTORY", os.path.expanduser("~/.config/kitty")), "kitty.conf")
    with open(conf) as f:
        return dict(re.findall(r"^\s*(color\d+)\s+(#[0-9a-fA-F]{6})", f.read(), re.M))


def read_commits(text):
    commits = []
    for line in text.splitlines():
        hashes, _, author = line.partition("\t")
        h, *parents = hashes.split()
        commits.append({"h": h, "parents": parents, "author": author})
    return commits


def layout(commits):
    lanes, rows, colors = [], [], 0

    def free_slot():
        if None in lanes:
            return lanes.index(None)
        lanes.append(None)
        return len(lanes) - 1

    for c in commits:
        segs = []
        cols = [k for k, lane in enumerate(lanes) if lane and lane[0] == c["h"]]
        for k, lane in enumerate(lanes):
            if not lane:
                continue
            converging = lane[0] == c["h"]
            segs.append((k, 0, cols[0] if converging else k, 0.5 if converging else 1, lane[1], lane[2]))
        if cols:
            col, color = cols[0], lanes[cols[0]][1]
        else:
            col, color = free_slot(), colors
            colors += 1
        for k in cols:
            lanes[k] = None
        if c["parents"]:
            lanes[col] = (c["parents"][0], color, c["h"])
            segs.append((col, 0.5, col, 1, color, c["h"]))
        for p in c["parents"][1:]:
            existing = next((j for j, lane in enumerate(lanes) if lane and lane[0] == p), None)
            if existing is not None:
                segs.append((col, 0.5, existing, 1, lanes[existing][1], c["h"]))
                continue
            j = free_slot()
            lanes[j] = (p, colors, c["h"])
            segs.append((col, 0.5, j, 1, colors, c["h"]))
            colors += 1
        while lanes and lanes[-1] is None:
            lanes.pop()
        rows.append({"h": c["h"], "col": col, "color": color, "segs": segs, "merge": len(c["parents"]) > 1,
                     "width": max([s[0] for s in segs] + [s[2] for s in segs] + [col]) + 1})
    return rows


def render_graph(rows, palette, cell_w, cell_h, graph_cols, selected=""):
    lane_w, row_h = 2 * cell_w, cell_h
    gx = lambda k: cell_w + k * lane_w
    color = lambda i: palette[i % len(palette)]
    stroke = max(2, cell_w * 0.22)
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{graph_cols * cell_w}" height="{len(rows) * row_h}">']
    for i, row in enumerate(rows):
        top, mid = i * row_h, i * row_h + row_h / 2
        # like the built-in graph, draw the selected commit and its lines down to its parents in white
        paint = (lambda _: "#ffffff") if row["h"] == selected else color
        cx, radius = gx(row["col"]), cell_w * 0.45
        if row["merge"]:
            # cut a hole so the lines don't show through the ring
            out.append(f'<mask id="m{i}"><rect width="100%" height="100%" fill="white"/>'
                       f'<circle cx="{cx}" cy="{mid}" r="{radius + 1.5}" fill="black"/></mask><g mask="url(#m{i})">')
        # longer lines go underneath the shorter ones they cross, and the selected commit's lines on top of all
        drawn_length = lambda seg: math.hypot((seg[2] - seg[0]) * lane_w, (seg[3] - seg[1]) * row_h)
        for xa, ya, xb, yb, c, origin in sorted(row["segs"], key=lambda seg: (seg[5] == selected, -drawn_length(seg))):
            y1, y2, x1, x2 = top + ya * row_h, top + yb * row_h, gx(xa), gx(xb)
            ym = (y1 + y2) / 2
            d = f"M{x1},{y1} L{x2},{y2}" if x1 == x2 else f"M{x1},{y1} C{x1},{ym} {x2},{ym} {x2},{y2}"
            out.append(f'<path d="{d}" stroke="{"#ffffff" if origin == selected else color(c)}" stroke-width="{stroke}" fill="none" stroke-linecap="round"/>')
        if row["merge"]:
            out.append("</g>")
            out.append(f'<circle cx="{cx}" cy="{mid}" r="{radius + 0.5}" fill="none" stroke="{paint(row["color"])}" stroke-width="{stroke * 0.8}"/>')
            out.append(f'<circle cx="{cx}" cy="{mid}" r="{radius * 0.4}" fill="{paint(row["color"])}"/>')
        else:
            out.append(f'<circle cx="{cx}" cy="{mid}" r="{radius}" fill="{paint(row["color"])}"/>')
    out.append("</svg>")
    return "\n".join(out)


def kitty_apc(control, payload=""):
    seq = f"\x1b_G{control};{payload}\x1b\\" if payload else f"\x1b_G{control}\x1b\\"
    return f"\x1bPtmux;{seq.replace(chr(27), chr(27) * 2)}\x1b\\" if os.environ.get("TMUX") else seq


def send_image(tty, image_id, png_path, cols, rows):
    tty.write(kitty_apc(f"a=t,f=100,t=f,i={image_id},q=2", base64.b64encode(png_path.encode()).decode()))
    tty.write(kitty_apc(f"a=p,U=1,i={image_id},c={cols},r={rows},q=2"))
    tty.flush()


PREFETCH_DISTANCE = 3  # commits on each side of the selected one
SENT_TTL = 600  # seconds; kitty may drop old images, so don't trust what we sent for too long


def lazygit_session():
    """Identifies the running lazygit. Kitty throws away the images of the alternate screen when lazygit
    quits, so what was sent to it only counts for as long as that lazygit runs."""
    pid = os.getppid()
    while pid > 1:
        try:
            with open(f"/proc/{pid}/stat") as f:
                stat = f.read()
        except OSError:
            break
        name, rest = stat[stat.index("(") + 1:stat.rindex(")")], stat[stat.rindex(")") + 2:].split()
        if name.startswith("lazygit"):
            return f"{pid}-{rest[19]}"  # the start time tells pids apart that are used again
        pid = int(rest[1])
    return str(os.getppid())


def sent_state_path(cache):
    """Which images the running lazygit has had sent to the terminal; sending one again makes kitty decode it again."""
    return os.path.join(cache, f"sent-{hashlib.sha1(lazygit_session().encode()).hexdigest()[:8]}.json")


def load_sent(path):
    try:
        with open(path) as f:
            sent = json.load(f)
    except (OSError, ValueError):
        return {}
    now = time.time()
    return {k: t for k, t in sent.items() if now - t < SENT_TTL}


def image_id(svg):
    """Derived from the picture, so the same picture always has the same id and a changed one gets a new id."""
    return int.from_bytes(hashlib.sha1(svg.encode()).digest()[:4], "big") or 1


def ensure_png(svg, cache):
    """Renders the picture unless it's cached. Written to a temporary file first, because a prefetching
    process may be rendering the same picture, and kitty must never be pointed at half a file."""
    image = image_id(svg)
    png = os.path.join(cache, f"{image:08x}.png")
    if not os.path.exists(png):
        import subprocess  # only needed when there is something to render, and importing it is slow
        tmp = f"{png}.{os.getpid()}.{threading.get_ident()}.tmp"
        subprocess.run(["rsvg-convert", "-o", tmp], input=svg.encode(), check=True)
        os.replace(tmp, png)
    return image, png


def chunk(base, what, c):
    """What the base has for chunk c: "rows" (the layout) or "lines" (the unhighlighted placeholder rows).
    Kept as one blob per chunk, so that a selection only has to unpack the few chunks it touches."""
    return pickle.loads(base[what][c])


def prefetch(base, selected, palette, cell_w, cell_h, cache):
    """Renders the pictures for the commits next to the selected one, so that moving the selection finds
    them cached. Runs in the background after the output is printed; one at a time."""
    lock = os.path.join(cache, "prefetch.lock")
    try:
        if time.time() - os.path.getmtime(lock) > 10:
            os.remove(lock)  # left behind by a process that was killed
    except OSError:
        pass
    try:
        os.close(os.open(lock, os.O_CREAT | os.O_EXCL))
    except OSError:
        return
    try:
        hashes = pickle.loads(base["hashes"])
        if selected not in hashes:
            return
        idx = hashes.index(selected)
        for distance in range(1, PREFETCH_DISTANCE + 1):
            for j in (idx + distance, idx - distance):
                if not 0 <= j < len(hashes):
                    continue
                for c in base["touch"].get(hashes[j], []):
                    ensure_png(render_graph(chunk(base, "rows", c), palette, cell_w, cell_h, base["cols"], hashes[j]), cache)
    finally:
        try:
            os.remove(lock)
        except OSError:
            pass


def placeholder_row(image_id, row, cols):
    """Colour holds the lower 24 bits of the image id; a third mark holds the top 8 bits."""
    r, g, b = (image_id >> 16) & 255, (image_id >> 8) & 255, image_id & 255
    top = chr(DIACRITICS[image_id >> 24]) if image_id >> 24 else ""
    cells = "".join(f"{PLACEHOLDER}{chr(DIACRITICS[row])}{chr(DIACRITICS[col])}{top}" for col in range(cols))
    return f"\x1b[38;2;{r};{g};{b}m{cells}\x1b[39m"


def load_base(path):
    try:
        with open(path, "rb") as f:
            return pickle.load(f)
    except (OSError, pickle.UnpicklingError, EOFError):
        return None


def build_base(text, palette, cell_w, cell_h, cache):
    """The layout and the unhighlighted pictures of these commits. Those only depend on the input, so
    they are kept for as long as the input stays the same, and a selection only redraws a few chunks."""
    rows = layout(read_commits(text))
    graph_cols = 2 * max(r["width"] for r in rows) + 1
    windows = [rows[start:start + CHUNK_ROWS] for start in range(0, len(rows), CHUNK_ROWS)]
    svgs = [render_graph(window, palette, cell_w, cell_h, graph_cols) for window in windows]
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(os.cpu_count() or 4) as pool:  # a long history has hundreds of pictures
        ids = [image for image, _ in pool.map(lambda svg: ensure_png(svg, cache), svgs)]

    # The chunks that look different when a commit is highlighted: those with its node or its lines to its parents
    touch = {}
    for i, row in enumerate(rows):
        for h in {row["h"]} | {seg[5] for seg in row["segs"]}:
            touch.setdefault(h, set()).add(i // CHUNK_ROWS)

    dump = lambda value: pickle.dumps(value, pickle.HIGHEST_PROTOCOL)
    return {"n": len(rows), "cols": graph_cols, "ids": ids,
            "touch": {h: sorted(chunks) for h, chunks in touch.items()},
            "hashes": dump([row["h"] for row in rows]),
            "rows": [dump(window) for window in windows],
            "lines": [dump([placeholder_row(image, i, 2 * row["width"]) for i, row in enumerate(window)])
                      for image, window in zip(ids, windows)]}


def main():
    # TEMP: artificial failure for testing, remove again
    # print("test error: first line goes in the toast", file=sys.stderr)
    # print("second line only goes to the logs", file=sys.stderr)
    # sys.exit(1)
    text = sys.stdin.read()
    if not text.strip():
        return
    cell_w, cell_h = terminal_size()
    palette = [kitty_colors()[f"color{i}"] for i in (4, 2, 1, 3, 5, 6)]
    selected = os.environ.get("LAZYGIT_SELECTED_COMMIT", "")
    # When lazygit has the lines already, it only wants the rows that differ from what it has
    update = os.environ.get("LAZYGIT_GRAPH_UPDATE") == "1"
    previous = os.environ.get("LAZYGIT_PREVIOUS_SELECTED_COMMIT", "")

    cache = os.path.join(os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache")), "lazygit-graph")
    os.makedirs(cache, exist_ok=True)
    try:
        tty = open("/dev/tty", "w")
    except OSError:
        sys.exit(1)

    script = hashlib.sha1(open(__file__, "rb").read()).hexdigest()
    key = hashlib.sha1(f"{script}{cell_w}x{cell_h}{palette}\n{text}".encode()).hexdigest()[:16]
    base_path = os.path.join(cache, f"base-{key}.pickle")
    base = load_base(base_path)
    if base is None:
        base = build_base(text, palette, cell_w, cell_h, cache)
        tmp = f"{base_path}.{os.getpid()}.tmp"
        with open(tmp, "wb") as f:
            pickle.dump(base, f, pickle.HIGHEST_PROTOCOL)
        os.replace(tmp, base_path)
    graph_cols, ids = base["cols"], list(base["ids"])

    # What differs from the unhighlighted picture: the chunks of the selected commit, redrawn highlighted
    lines, highlighted = {}, set(base["touch"].get(selected, []) if selected else [])
    for c in highlighted:
        window = chunk(base, "rows", c)
        image, _ = ensure_png(render_graph(window, palette, cell_w, cell_h, graph_cols, selected), cache)
        ids[c] = image
        lines[c] = [placeholder_row(image, i, 2 * row["width"]) for i, row in enumerate(window)]
    # and the chunks of the commit that was selected, which are not highlighted anymore
    changed = highlighted | set(base["touch"].get(previous, []) if previous else [])
    for c in changed - highlighted:
        lines[c] = chunk(base, "lines", c)

    sent_path = sent_state_path(cache)
    sent = load_sent(sent_path)
    sent_changed = False
    for c in sorted(changed) if update else range(len(ids)):
        image = ids[c]
        if str(image) in sent:
            continue
        png = os.path.join(cache, f"{image:08x}.png")
        if not os.path.exists(png):  # cleaned up since the base was made
            ensure_png(render_graph(chunk(base, "rows", c), palette, cell_w, cell_h, graph_cols, selected if c in highlighted else ""), cache)
        send_image(tty, image, png, graph_cols, min(CHUNK_ROWS, base["n"] - c * CHUNK_ROWS))
        sent[str(image)] = time.time()
        sent_changed = True
    if sent_changed:
        try:
            with open(sent_path, "w") as f:
                json.dump(sent, f)
        except OSError:
            pass

    # Keep the pictures of other selections for a while, so that coming back to one is instant
    now = time.time()
    used = {f"{ids[c]:08x}.png" for c in (changed if update else range(len(ids)))} | {os.path.basename(base_path)}
    for name in used & set(os.listdir(cache)) if update else os.listdir(cache):
        path = os.path.join(cache, name)
        if name in used:
            os.utime(path)
        elif name.endswith(".png") and now - os.path.getmtime(path) > 600:
            os.remove(path)
        elif name.startswith(("sent-", "base-")) and now - os.path.getmtime(path) > 3600:
            os.remove(path)

    if update:
        print("#update")
        rows_changed = [f"{c * CHUNK_ROWS + i}\t{line}" for c in sorted(changed) for i, line in enumerate(lines[c])]
        if rows_changed:
            print("\n".join(rows_changed))
    else:
        print("\n".join(line for c in range(len(ids)) for line in (lines[c] if c in lines else chunk(base, "lines", c))))
    sys.stdout.flush()

    if selected and os.fork() == 0:
        # lazygit waits until the output pipes are closed, so let go of them first
        devnull = os.open(os.devnull, os.O_RDWR)
        for fd in (0, 1, 2):
            os.dup2(devnull, fd)
        tty.close()
        os.setsid()
        try:
            prefetch(base, selected, palette, cell_w, cell_h, cache)
        finally:
            os._exit(0)


main()
