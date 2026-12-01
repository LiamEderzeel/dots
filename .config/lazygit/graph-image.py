#!/usr/bin/env python3
"""Browse the git graph in kitty: graph as an image on the left, commits as terminal text on the right.

usage: graph-image.py [-n MAX_COMMITS] [-o GRAPH.png] [--no-show] [git log revs...]
keys:  j/k or arrows or wheel scroll, space/b or PgDn/PgUp page, g/G top/bottom, q quit
"""
import argparse
import fcntl
import os
import re
import struct
import subprocess
import sys
import tempfile
import termios
import time
import tty

IMAGE_ID = 4242
ANSI = {"reset": "\x1b[0m", "dim": "\x1b[2m", "hash": "\x1b[1;34m", "age": "\x1b[1;32m",
        "head": "\x1b[1;36m", "tag": "\x1b[1;33m", "remote": "\x1b[1;31m", "local": "\x1b[1;32m"}


def terminal_size():
    try:
        fd = os.open("/dev/tty", os.O_RDONLY)
        rows, cols, xpx, ypx = struct.unpack("HHHH", fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\0" * 8))
        os.close(fd)
    except OSError:
        rows, cols, xpx, ypx = 24, 80, 0, 0
    return rows, cols, (xpx // cols if xpx else 10), (ypx // rows if ypx else 20)


def kitty_colors():
    conf = os.path.join(os.environ.get("KITTY_CONFIG_DIRECTORY", os.path.expanduser("~/.config/kitty")), "kitty.conf")
    result = subprocess.run(["kitten", "@", "get-colors"], capture_output=True, text=True)
    text = result.stdout if result.returncode == 0 else open(conf).read()
    return dict(re.findall(r"^\s*(color\d+)\s+(#[0-9a-fA-F]{6})", text, re.M))


def load_commits(count, revs):
    fmt = "%x1e%H%x1f%P%x1f%at%x1f%an%x1f%D%x1f%s"
    cmd = ["git", "log", "--date-order", f"-n{count}", f"--format={fmt}", *(revs or ["--all"])]
    out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout
    commits = []
    for rec in filter(None, out.split("\x1e")):
        h, parents, ts, author, refs, subject = rec.rstrip("\n").split("\x1f", 5)
        commits.append({"h": h, "parents": parents.split(), "ts": int(ts), "author": author,
                        "refs": [r for r in refs.split(", ") if r], "subject": subject})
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
            segs.append((k, 0, cols[0] if converging else k, 0.5 if converging else 1, lane[1]))
        if cols:
            col, color = cols[0], lanes[cols[0]][1]
        else:
            col, color = free_slot(), colors
            colors += 1
        for k in cols:
            lanes[k] = None
        if c["parents"]:
            lanes[col] = (c["parents"][0], color)
            segs.append((col, 0.5, col, 1, color))
        for p in c["parents"][1:]:
            existing = next((j for j, lane in enumerate(lanes) if lane and lane[0] == p), None)
            if existing is not None:
                segs.append((col, 0.5, existing, 1, lanes[existing][1]))
                continue
            j = free_slot()
            lanes[j] = (p, colors)
            segs.append((col, 0.5, j, 1, colors))
            colors += 1
        while lanes and lanes[-1] is None:
            lanes.pop()
        rows.append({"col": col, "color": color, "segs": segs,
                     "width": max([s[0] for s in segs] + [s[2] for s in segs] + [col]) + 1})
    return rows


def render_graph(rows, palette, cell_w, cell_h, graph_cols):
    lane_w, row_h = 2 * cell_w, cell_h
    gx = lambda k: cell_w + k * lane_w
    color = lambda i: palette[i % len(palette)]
    stroke = max(2, cell_w * 0.22)
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{graph_cols * cell_w}" height="{len(rows) * row_h}">']
    for i, row in enumerate(rows):
        top, mid = i * row_h, i * row_h + row_h / 2
        for xa, ya, xb, yb, c in row["segs"]:
            y1, y2, x1, x2 = top + ya * row_h, top + yb * row_h, gx(xa), gx(xb)
            ym = (y1 + y2) / 2
            d = f"M{x1},{y1} L{x2},{y2}" if x1 == x2 else f"M{x1},{y1} C{x1},{ym} {x2},{ym} {x2},{y2}"
            out.append(f'<path d="{d}" stroke="{color(c)}" stroke-width="{stroke}" fill="none" stroke-linecap="round"/>')
        out.append(f'<circle cx="{gx(row["col"])}" cy="{mid}" r="{cell_w * 0.45}" fill="{color(row["color"])}"/>')
    out.append("</svg>")
    return "\n".join(out)


def short_age(ts):
    delta = int(time.time()) - ts
    for limit, div, unit in ((60, 1, "s"), (3600, 60, "m"), (86400, 3600, "h"), (604800, 86400, "d"),
                             (2592000, 604800, "w"), (31536000, 2592000, "mo")):
        if delta < limit:
            return f"{delta // div}{unit}"
    return f"{delta // 31536000}y"


def ref_text(refs):
    if not refs:
        return "", 0
    parts = []
    for ref in refs:
        style = "head" if ref.startswith("HEAD") else "tag" if ref.startswith("tag: ") else "remote" if "/" in ref else "local"
        parts.append(f"{ANSI[style]}{ref}{ANSI['reset']}")
    dim, reset = ANSI["dim"], ANSI["reset"]
    return f" {dim}({reset}{', '.join(parts)}{dim}){reset}", len(", ".join(refs)) + 3


def text_line(c, width):
    age, initials = short_age(c["ts"]), "".join(w[0].upper() for w in c["author"].split())
    refs, refs_len = ref_text(c["refs"])
    budget = max(10, width - 7 - len(age) - 2 - len(initials) - 3 - refs_len - 2)
    subject = c["subject"] if len(c["subject"]) <= budget else c["subject"][:budget - 1] + "…"
    return (f"{ANSI['hash']}{c['h'][:7]}{ANSI['reset']} {ANSI['age']}{age}{ANSI['reset']} {subject}"
            f" {ANSI['dim']}- {initials}{ANSI['reset']}{refs}")


def draw(commits, rows, offset, page, term_rows, term_cols, palette, cell_w, cell_h, graph_cols, out_path):
    window = rows[offset:offset + page]
    svg = render_graph(window, palette, cell_w, cell_h, graph_cols)
    subprocess.run(["rsvg-convert", "-o", out_path], input=svg.encode(), check=True)
    out = sys.stdout
    out.write("\x1b[?2026h\x1b[H")
    out.flush()
    subprocess.run(["kitten", "icat", "--silent", f"--image-id={IMAGE_ID}", f"--place={graph_cols}x{len(window)}@0x0", out_path], check=True)
    visible = commits[offset:offset + page]
    for i in range(page):
        line = text_line(visible[i], term_cols - graph_cols - 2) if i < len(visible) else ""
        out.write(f"\x1b[{i + 1};{graph_cols + 2}H{line}\x1b[K")
    status = f" {offset + 1}-{offset + len(window)}/{len(commits)}  j/k scroll  space/b page  g/G top/bottom  q quit"
    out.write(f"\x1b[{term_rows};1H{ANSI['dim']}{status}{ANSI['reset']}\x1b[K\x1b[?2026l")
    out.flush()


def next_offset(token, offset, page, last):
    moves = {"j": 1, "\x1b[B": 1, "k": -1, "\x1b[A": -1, " ": page, "f": page, "\x1b[6~": page,
             "b": -page, "\x1b[5~": -page, "\x1b[<64;": -3, "\x1b[<65;": 3}
    if token in ("g", "\x1b[H", "\x1b[1~"):
        return 0
    if token in ("G", "\x1b[F", "\x1b[4~"):
        return last
    key = "\x1b[<64;" if token.startswith("\x1b[<64;") else "\x1b[<65;" if token.startswith("\x1b[<65;") else token
    return min(last, max(0, offset + moves.get(key, 0)))


def browse(commits, rows, palette, term_rows, term_cols, cell_w, cell_h, graph_cols, out_path):
    page = term_rows - 2
    last = max(0, len(commits) - page)
    offset = 0
    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[?1000h\x1b[?1006h")
    try:
        tty.setcbreak(fd)
        while True:
            draw(commits, rows, offset, page, term_rows, term_cols, palette, cell_w, cell_h, graph_cols, out_path)
            data = os.read(fd, 64).decode(errors="ignore")
            if data in ("q", "\x1b", "\x03"):
                return
            for token in re.findall(r"\x1b\[<\d+;\d+;\d+[Mm]|\x1b\[[0-9]*[A-Z~]|.", data):
                offset = next_offset(token, offset, page, last)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)
        sys.stdout.write("\x1b[?1006l\x1b[?1000l\x1b[?25h\x1b[?1049l")
        sys.stdout.flush()
        subprocess.run(["kitten", "icat", "--clear", "--silent"])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("-n", type=int, default=5000)
    parser.add_argument("-o", dest="output")
    parser.add_argument("--no-show", action="store_true")
    args, revs = parser.parse_known_args()

    term_rows, term_cols, cell_w, cell_h = terminal_size()
    commits = load_commits(args.n, revs)
    if not commits:
        sys.exit("no commits")
    rows = layout(commits)

    theme = kitty_colors()
    palette = [theme[f"color{i}"] for i in (4, 2, 1, 3, 5, 6)]
    graph_cols = 2 * max(r["width"] for r in rows) + 1
    out_path = args.output or os.path.join(tempfile.gettempdir(), "git-graph.png")

    if args.no_show:
        svg = render_graph(rows[:term_rows - 2], palette, cell_w, cell_h, graph_cols)
        subprocess.run(["rsvg-convert", "-o", out_path], input=svg.encode(), check=True)
        return
    browse(commits, rows, palette, term_rows, term_cols, cell_w, cell_h, graph_cols, out_path)


main()
