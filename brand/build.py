"""Regenerates the logo files in this folder from the geometry below.

uv run --no-project --with fonttools,uharfbuzz,skia-pathops,cairosvg,pillow python build.py <Figtree[wght].ttf>
"""
import io, json, math, pathlib, sys
import cairosvg, uharfbuzz as hb
from PIL import Image
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import OverlapMode, instantiateVariableFont

GREEN, BRASS, BRASS_LIGHT, WHITE, BLACK = "#12463B", "#C08216", "#E5A93C", "#FFFFFF", "#000000"
OUT = pathlib.Path(__file__).parent
n = lambda v: f"{v:.2f}".rstrip("0").rstrip(".")


def rod(x1, x2, y1, y2):
    r = (y2 - y1) / 2
    return f"M{n(x1+r)} {n(y1)}H{n(x2-r)}A{n(r)} {n(r)} 0 0 1 {n(x2-r)} {n(y2)}H{n(x1+r)}A{n(r)} {n(r)} 0 0 1 {n(x1+r)} {n(y1)}Z"


def thread(cx, w, y1, y2):
    r, l, rt = w / 2, cx - w / 2, cx + w / 2
    return f"M{n(l)} {n(y1+r)}A{n(r)} {n(r)} 0 0 1 {n(rt)} {n(y1+r)}V{n(y2-r)}A{n(r)} {n(r)} 0 0 1 {n(l)} {n(y2-r)}Z"


def threads(w, top, ends):
    return "".join(thread(cx, w, top, y) for cx, y in ends)


def block(x1, y1, x2, y2):
    return f"M{n(x1)} {n(y1)}H{n(x2)}V{n(y2)}H{n(x1)}Z"


# The bright thread, then the rod and the other threads. Canvas 256; threads 32, rod 30, gaps 10.
SIDES = ((44, 124), (86, 180), (170, 180), (212, 124))
MARK = (thread(128, 32, 60, 236), rod(16, 240, 20, 50) + threads(32, 60, SIDES))
# White on dark looks heavier, so the reversed drawing is slightly thinner.
MARK_REV = (thread(128, 30.5, 60.5, 235), rod(17, 239, 21, 49.5) + threads(30.5, 60.5, SIDES))
# Three threads with square ends, not five with round ones, and every edge on a whole pixel at 16 px.
SMALL = (block(112, 80, 144, 224), block(32, 32, 224, 64) + block(48, 80, 80, 160) + block(176, 80, 208, 160))


def wordmark(ttf):
    f = instantiateVariableFont(TTFont(ttf), {"wght": 600}, overlap=OverlapMode.REMOVE)
    b = io.BytesIO(); f.save(b)
    buf = hb.Buffer(); buf.add_str("Tapestry"); buf.guess_segment_properties()
    hb.shape(hb.Font(hb.Face(b.getvalue())), buf, {"kern": True})
    gs, order, cap = f.getGlyphSet(), f.getGlyphOrder(), f["OS/2"].sCapHeight

    def at(x0, base, height):
        """Ink starts at x0; returns path and right edge of the ink."""
        s, x = height / cap, 0
        pen, box = SVGPathPen(gs, ntos=n), BoundsPen(gs)
        items = []
        for i, p in zip(buf.glyph_infos, buf.glyph_positions):
            g = order[i.codepoint]; items.append((g, x)); x += p.x_advance - 6
        for g, gx in items: gs[g].draw(TransformPen(box, (1, 0, 0, 1, gx, 0)))
        off = box.bounds[0]
        for g, gx in items: gs[g].draw(TransformPen(pen, (s, 0, 0, -s, x0 + (gx - off) * s, base)))
        return pen.getCommands(), x0 + (box.bounds[2] - off) * s
    return at


def svg(w, h, parts, title="Tapestry", pre=""):
    body = "".join(f'<path fill="{c}" d="{d}"/>' for d, c in parts)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {n(w)} {n(h)}" width="{n(w)}" height="{n(h)}" '
            f'role="img"><title>{title}</title>{pre}{body}</svg>\n')


def placed(mark, s, dx, dy, tile=None, rx=0, size=256, head=GREEN, body=GREEN):
    bg = f'<rect width="{size}" height="{size}" rx="{rx}" fill="{tile}"/>' if tile else ""
    g = f'<g transform="translate({n(dx)} {n(dy)}) scale({s})"><path fill="{head}" d="{mark[0]}"/><path fill="{body}" d="{mark[1]}"/></g>'
    return svg(size, size, [], pre=bg + g)


def write(path, text):
    p = OUT / path; p.parent.mkdir(parents=True, exist_ok=True); p.write_text(text); return text


def png(text, path, w, h=None):
    p = OUT / path; p.parent.mkdir(parents=True, exist_ok=True)
    cairosvg.svg2png(bytestring=text.encode(), write_to=str(p), output_width=w, output_height=h)


def main():
    word = wordmark(sys.argv[1])
    # horizontal: the top of the capital is level with the top of the rod, so the name hangs from it too
    hd, hr = word(284, 152, 132)
    sd, sr = word(16, 372, 96)
    wd, wr = word(16, 148, 132)
    layouts = {
        "symbol": lambda m: (256, 256, m, None, 0),
        "horizontal": lambda m: (math.ceil(hr + 16), 256, m, hd, 0),
        "stacked": lambda m: (math.ceil(sr + 16), 416, m, sd, math.ceil(sr + 16) / 2 - 128),
        "wordmark": lambda m: (math.ceil(wr + 16), 204, None, wd, 0),
    }
    schemes = {  # bright thread, rod and other threads, words, drawing
        "color": (BRASS, GREEN, GREEN, MARK), "color-on-dark": (BRASS_LIGHT, WHITE, WHITE, MARK_REV),
        "green": (GREEN, GREEN, GREEN, MARK), "black": (BLACK, BLACK, BLACK, MARK), "white": (WHITE, WHITE, WHITE, MARK_REV),
    }
    for lay, fn in layouts.items():
        for sch, (head, body, words, m) in schemes.items():
            if lay == "wordmark" and sch.startswith("color"): continue
            w, h, mark, text, dx = fn(m)
            pre = ""
            if mark:
                t = f' transform="translate({n(dx)} 0)"' if dx else ""
                pre = f'<g{t}><path fill="{head}" d="{mark[0]}"/><path fill="{body}" d="{mark[1]}"/></g>'
            name = f"tapestry-{lay}-{sch}"
            s = write(f"svg/{name}.svg", svg(w, h, [(text, words)] if text else [], pre=pre))
            png(s, f"png/{name}.png", 1024 if lay in ("symbol", "stacked") else 1600)
            if sch in ("color", "black"):
                (OUT / "pdf").mkdir(exist_ok=True)
                cairosvg.svg2pdf(bytestring=s.encode(), write_to=str(OUT / f"pdf/{name}.pdf"))

    # icons
    fav = write("web/favicon.svg", placed(SMALL, 1, 0, 0, BRASS_LIGHT, 48))
    app = write("svg/tapestry-app-icon.svg", placed(MARK, .68, 41, 41, BRASS_LIGHT, 56))
    full = placed(MARK, .68, 41, 41, BRASS_LIGHT)
    mask = placed(MARK, .6, 51.2, 51.2, BRASS_LIGHT)
    write("svg/tapestry-avatar.svg", mask); png(mask, "png/tapestry-avatar.png", 1024)
    png(app, "png/tapestry-app-icon.png", 1024)
    ims = []
    for z in (16, 32, 48):
        png(fav, f"web/favicon-{z}.png", z, z); ims.append(Image.open(OUT / f"web/favicon-{z}.png").convert("RGBA"))
    ims[-1].save(OUT / "web/favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)], append_images=ims[:-1])
    png(full, "web/apple-touch-icon.png", 180); png(app, "web/icon-192.png", 192); png(app, "web/icon-512.png", 512)
    png(mask, "web/maskable-512.png", 512)
    write("web/site.webmanifest", json.dumps({
        "name": "Tapestry", "short_name": "Tapestry", "theme_color": BRASS_LIGHT, "background_color": WHITE, "display": "browser",
        "icons": [{"src": "/icon-192.png", "sizes": "192x192", "type": "image/png"}, {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png"},
                  {"src": "/maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"}]}, indent=2) + "\n")
    write("web/head.html", '<link rel="icon" href="/favicon.ico" sizes="48x48">\n<link rel="icon" href="/favicon.svg" type="image/svg+xml">\n'
          '<link rel="apple-touch-icon" href="/apple-touch-icon.png">\n<link rel="manifest" href="/site.webmanifest">\n'
          f'<meta name="theme-color" content="{BRASS_LIGHT}">\n')



main()
