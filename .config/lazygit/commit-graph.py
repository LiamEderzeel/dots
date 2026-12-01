#!/usr/bin/env python3
"""lazygit git.log.graphCmd: draws the commits panel graph as a kitty image.

Reads the commits from stdin, one per line: "<hash> <parent hashes...>\t<author>". Prints one line per
commit. The graph images are sent to kitty once via /dev/tty; the lines on stdout are Unicode placeholder
characters that point at the images, so lazygit scrolls and clips them like any other text.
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

PLACEHOLDER = "\U0010EEEE"
CHUNK_ROWS = 200  # the placeholder row marks only go up to 297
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


def read_commits():
    commits = []
    for line in sys.stdin.read().splitlines():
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
        rows.append({"col": col, "color": color, "segs": segs, "merge": len(c["parents"]) > 1,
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


def image_id(svg):
    """Derived from the picture, so the same picture always has the same id and a changed one gets a new id."""
    return int.from_bytes(hashlib.sha1(svg.encode()).digest()[:4], "big") or 1


def placeholder_row(image_id, row, cols):
    """Colour holds the lower 24 bits of the image id; a third mark holds the top 8 bits."""
    r, g, b = (image_id >> 16) & 255, (image_id >> 8) & 255, image_id & 255
    top = chr(DIACRITICS[image_id >> 24]) if image_id >> 24 else ""
    cells = "".join(f"{PLACEHOLDER}{chr(DIACRITICS[row])}{chr(DIACRITICS[col])}{top}" for col in range(cols))
    return f"\x1b[38;2;{r};{g};{b}m{cells}\x1b[39m"


def main():
    commits = read_commits()
    if not commits:
        return
    rows = layout(commits)
    cell_w, cell_h = terminal_size()
    palette = [kitty_colors()[f"color{i}"] for i in (4, 2, 1, 3, 5, 6)]
    graph_cols = 2 * max(r["width"] for r in rows) + 1

    cache = os.path.join(os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache")), "lazygit-graph")
    os.makedirs(cache, exist_ok=True)
    try:
        tty = open("/dev/tty", "w")
    except OSError:
        sys.exit(1)

    lines, used = [], set()
    for start in range(0, len(rows), CHUNK_ROWS):
        window = rows[start:start + CHUNK_ROWS]
        svg = render_graph(window, palette, cell_w, cell_h, graph_cols)
        image = image_id(svg)
        png = os.path.join(cache, f"{image:08x}.png")
        used.add(png)
        if not os.path.exists(png):
            subprocess.run(["rsvg-convert", "-o", png], input=svg.encode(), check=True)
        send_image(tty, image, png, graph_cols, len(window))
        for i, row in enumerate(window):
            lines.append(placeholder_row(image, i, 2 * row["width"]))

    for name in os.listdir(cache):
        if os.path.join(cache, name) not in used:
            os.remove(os.path.join(cache, name))
    print("\n".join(lines))


main()
