#!/usr/bin/env python3
"""Experimental lazygit branchLogCmd: the graph is a kitty image shown through Unicode placeholders.

The image is sent to kitty once via /dev/tty; the output on stdout is plain text where every graph
cell is a placeholder character, so lazygit scrolls and clips it like any other text.

env: BRANCH_LOG_WIDTH  total line width used to truncate subjects (default: detected from the terminal size
                       and gui.sidePanelWidth in config.yml)
     BRANCH_LOG_MAX    maximum commits (default: whole history, at most MAX_COMMITS)

The output is written chunk by chunk. Lazygit only reads as many lines as it needs, so the script blocks
on a full pipe and only does the work for the part of the history you scroll to.
"""
import base64
import fcntl
import hashlib
import os
import re
import struct
import subprocess
import sys
import termios
import time
import unicodedata
import zlib

PLACEHOLDER = "\U0010EEEE"
FIRST_CHUNK_ROWS = 40  # small, so the first screen appears quickly
CHUNK_ROWS = 200
MAX_COMMITS = FIRST_CHUNK_ROWS + 254 * CHUNK_ROWS  # chunk index must fit the low byte of the image id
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

ANSI = {"reset": "\x1b[0m", "dim": "\x1b[2m", "initials": "\x1b[36m", "merged": "\x1b[32m", "pushed": "\x1b[33m", "unpushed": "\x1b[31m",
        "head": "\x1b[1;36m", "tag": "\x1b[1;33m", "remote": "\x1b[1;31m", "local": "\x1b[1;32m"}


def terminal_size():
    try:
        fd = os.open("/dev/tty", os.O_RDONLY)
        rows, cols, xpx, ypx = struct.unpack("HHHH", fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\0" * 8))
        os.close(fd)
    except OSError:
        return 160, 10, 20
    return cols, (xpx // cols if xpx else 10), (ypx // rows if ypx else 20)


def main_pane_width(term_cols):
    """Lazygit puts the side panels in the first `sidePanelWidth` of the screen; the log gets the rest."""
    config = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.yml")
    try:
        with open(config) as f:
            side = float(re.search(r"^\s*sidePanelWidth:\s*([0-9.]+)", f.read(), re.M).group(1))
    except (OSError, AttributeError):
        side = 0.3333
    return int(term_cols * (1 - side)) - 2


def kitty_colors():
    conf = os.path.join(os.environ.get("KITTY_CONFIG_DIRECTORY", os.path.expanduser("~/.config/kitty")), "kitty.conf")
    with open(conf) as f:
        return dict(re.findall(r"^\s*(color\d+)\s+(#[0-9a-fA-F]{6})", f.read(), re.M))


def stream_commits(count):
    fmt = "%x1e%H%x1f%P%x1f%at%x1f%an%x1f%D%x1f%s"
    cmd = ["git", "log", "--date-order", f"-n{min(count, MAX_COMMITS)}", f"--format={fmt}", "--all", *sys.argv[1:]]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    pending = ""
    try:
        while block := proc.stdout.read1(65536):
            *records, pending = (pending + block.decode(errors="replace")).split("\x1e")
            for rec in filter(None, records):
                yield parse_commit(rec)
        if pending:
            yield parse_commit(pending)
    finally:
        proc.kill()
        proc.wait()


def parse_commit(rec):
    h, parents, ts, author, refs, subject = rec.rstrip("\n").split("\x1f", 5)
    return {"h": h, "parents": parents.split(), "ts": int(ts), "author": author,
            "refs": [r for r in refs.split(", ") if r], "subject": subject}


def layout(commits):
    lanes, colors = [], 0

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
        yield c, {"col": col, "color": color, "segs": segs, "merge": len(c["parents"]) > 1,
                  "width": max([s[0] for s in segs] + [s[2] for s in segs] + [col]) + 1}


def render_graph(rows, palette, cell_w, cell_h, graph_cols):
    lane_w, row_h = 2 * cell_w, cell_h
    gx = lambda k: cell_w + k * lane_w
    color = lambda i: palette[i % len(palette)]
    stroke = max(2, cell_w * 0.22)
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{graph_cols * cell_w}" height="{len(rows) * row_h}">']
    for i, row in enumerate(rows):
        top, mid = i * row_h, i * row_h + row_h / 2
        cx, radius = gx(row["col"]), cell_w * 0.45
        if row["merge"]:
            # cut a hole so the lines don't show through the ring
            out.append(f'<mask id="m{i}"><rect width="100%" height="100%" fill="white"/>'
                       f'<circle cx="{cx}" cy="{mid}" r="{radius + 1.5}" fill="black"/></mask><g mask="url(#m{i})">')
        for xa, ya, xb, yb, c in row["segs"]:
            y1, y2, x1, x2 = top + ya * row_h, top + yb * row_h, gx(xa), gx(xb)
            ym = (y1 + y2) / 2
            d = f"M{x1},{y1} L{x2},{y2}" if x1 == x2 else f"M{x1},{y1} C{x1},{ym} {x2},{ym} {x2},{y2}"
            out.append(f'<path d="{d}" stroke="{color(c)}" stroke-width="{stroke}" fill="none" stroke-linecap="round"/>')
        if row["merge"]:
            out.append("</g>")
            out.append(f'<circle cx="{cx}" cy="{mid}" r="{radius + 0.5}" fill="none" stroke="{color(row["color"])}" stroke-width="{stroke * 0.8}"/>')
            out.append(f'<circle cx="{cx}" cy="{mid}" r="{radius * 0.4}" fill="{color(row["color"])}"/>')
        else:
            out.append(f'<circle cx="{cx}" cy="{mid}" r="{radius}" fill="{color(row["color"])}"/>')
    out.append("</svg>")
    return "\n".join(out)


def kitty_apc(control, payload=""):
    seq = f"\x1b_G{control};{payload}\x1b\\" if payload else f"\x1b_G{control}\x1b\\"
    return f"\x1bPtmux;{seq.replace(chr(27), chr(27) * 2)}\x1b\\" if os.environ.get("TMUX") else seq


def send_image(tty, image_id, png_path, cols, rows):
    tty.write(kitty_apc(f"a=t,f=100,t=f,i={image_id},q=2", base64.b64encode(png_path.encode()).decode()))
    tty.write(kitty_apc(f"a=p,U=1,i={image_id},c={cols},r={rows},q=2"))
    tty.flush()


def placeholder_row(image_id, row, graph_cols):
    r, g, b = (image_id >> 16) & 255, (image_id >> 8) & 255, image_id & 255
    cells = "".join(f"{PLACEHOLDER}{chr(DIACRITICS[row])}{chr(DIACRITICS[col])}" for col in range(graph_cols))
    return f"\x1b[38;2;{r};{g};{b}m{cells}\x1b[39m"


def ref_text(refs, max_len):
    shown, used = [], 3
    for ref in refs:
        if used + len(ref) + (2 if shown else 0) > max_len:
            break
        shown.append(ref)
        used += len(ref) + (2 if len(shown) > 1 else 0)
    if not shown:
        return "", 0
    parts = []
    for ref in shown:
        style = "head" if ref.startswith("HEAD") else "tag" if ref.startswith("tag: ") else "remote" if "/" in ref else "local"
        parts.append(f"{ANSI[style]}{ref}{ANSI['reset']}")
    more = "…" if len(shown) < len(refs) else ""
    dim, reset = ANSI["dim"], ANSI["reset"]
    return f" {dim}({reset}{', '.join(parts)}{dim}{more}){reset}", used + len(more)


def initials_of(c):
    return "".join(w[0].upper() for w in c["author"].split())


def start_rev_list(*args):
    return subprocess.Popen(["git", "rev-list", *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)


def start_status_lists():
    """The commits reachable from the local main branch (merged) and from any remote branch (pushed), like
    lazygit's hash colours. Started early so git works on them while the first chunk is drawn."""
    main_refs = [ref for ref in ("refs/heads/main", "refs/heads/master")
                 if subprocess.run(["git", "rev-parse", "--verify", "-q", ref], capture_output=True).returncode == 0]
    return (start_rev_list(*main_refs) if main_refs else None), start_rev_list("--remotes")


def read_set(proc):
    return set(proc.stdout.read().split()) if proc else set()


def hash_status(c, merged, pushed):
    return "merged" if c["h"] in merged else "pushed" if c["h"] in pushed else "unpushed"


def front_columns(c, initials_width, status):
    return f"{ANSI[status]}{c['h'][:8]}{ANSI['reset']} {ANSI['initials']}{initials_of(c)[:initials_width].ljust(initials_width)}{ANSI['reset']}"


def message(c, width):
    refs, refs_len = ref_text(c["refs"], width // 2)
    budget = max(5, width - refs_len - 1)
    subject = c["subject"] if len(c["subject"]) <= budget else c["subject"][:budget - 1] + "…"
    return f"{subject}{refs}"


def prune_cache(cache, max_age=7 * 86400):
    for name in os.listdir(cache):
        path = os.path.join(cache, name)
        if time.time() - os.path.getmtime(path) > max_age:
            os.remove(path)


def main():
    term_cols, cell_w, cell_h = terminal_size()
    palette = [kitty_colors()[f"color{i}"] for i in (4, 2, 1, 3, 5, 6)]
    pane_width = int(os.environ.get("BRANCH_LOG_WIDTH") or main_pane_width(term_cols))

    assert all(unicodedata.combining(chr(cp)) for cp in DIACRITICS[:10])
    base_id = (zlib.crc32(os.getcwd().encode()) & 0xFFFF or 1) << 8
    cache = os.path.join(os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache")), "lazygit-branch-log")
    os.makedirs(cache, exist_ok=True)
    prune_cache(cache)
    try:
        tty = open("/dev/tty", "w")
    except OSError:
        tty = None

    merged_proc, pushed_proc = start_status_lists()
    shared = {}

    def emit(pending, chunk):
        if not shared:
            # these only depend on the first chunk; later commits are fitted to them
            shared["merged"], shared["pushed"] = read_set(merged_proc), read_set(pushed_proc)
            shared["initials_width"] = max(len(initials_of(c)) for c, _ in pending)
        initials_width = shared["initials_width"]
        front_width = 8 + 1 + initials_width + 1

        window = [row for _, row in pending]
        graph_cols = 2 * max(row["width"] for row in window) + 1
        image_id = base_id + chunk
        svg = render_graph(window, palette, cell_w, cell_h, graph_cols)
        png = os.path.join(cache, hashlib.sha1(svg.encode()).hexdigest()[:16] + ".png")
        if os.path.exists(png):
            os.utime(png)
        else:
            subprocess.run(["rsvg-convert", "-o", png], input=svg.encode(), check=True)
        if tty:
            send_image(tty, image_id, png, graph_cols, len(window))

        lines = []
        for i, (c, row) in enumerate(pending):
            graph_width = 2 * row["width"]
            status = hash_status(c, shared["merged"], shared["pushed"])
            lines.append(f"{front_columns(c, initials_width, status)} {placeholder_row(image_id, i, graph_width)} "
                         f"{message(c, pane_width - front_width - graph_width - 1)}")
        sys.stdout.write("\n".join(lines) + "\n")
        sys.stdout.flush()

    commits = stream_commits(int(os.environ.get("BRANCH_LOG_MAX") or MAX_COMMITS))
    pending, chunk, size = [], 0, FIRST_CHUNK_ROWS
    try:
        for item in layout(commits):
            pending.append(item)
            if len(pending) == size:
                emit(pending, chunk)
                pending, chunk, size = [], chunk + 1, CHUNK_ROWS
        if pending:
            emit(pending, chunk)
    except BrokenPipeError:
        pass  # lazygit stopped reading, e.g. because another branch was selected
    finally:
        commits.close()


main()
