"""Render a circular agent-network map to standalone HTML + SVG (stdlib only).

    from render import render
    render(groups, links, owner, html_path, svg_path)

groups: [{i, svc, task, role 'D'|'W', n, members, context, roleOnly}]
links:  [{f, t, type 'delegation'|'inferred'|'peer', c}]
Layout runs internally. Inputs are anonymous/synthetic refs only.
"""
import html
import json
import math
import re
from pathlib import Path

from layout import layout

TASKS = ["Review & QA", "Research & analysis", "Unclassified", "Engineering", "Writing & editing",
         "Notes & curation", "Eval design", "Visuals & media", "Personal planning", "Communications",
         "Debugging & setup", "Inbox triage"]
COLORS = ["#3B82F6", "#FF6F61", "#14B8A6", "#A78BFA", "#F5B82E", "#F472B6",
          "#4CAF50", "#FF9F43", "#06B6D4", "#8D6E63", "#6366F1", "#94A3B8"]
ALIASES = ["QA", "Research", "Unclassified", "Build", "Writing", "Notes", "Eval", "Visuals", "Planning",
           "Comms", "Debug", "Inbox"]
# (coordinating function, doing function) per task, same order as TASKS
ROLES = [("Review coordination", "Quality checks"), ("Research coordination", "Research & analysis"),
         ("Unclassified routing", "Unclassified work"), ("Engineering coordination", "Software development"),
         ("Editorial coordination", "Writing & editing"), ("Notes coordination", "Note curation"),
         ("Eval coordination", "Eval design"), ("Media coordination", "Visual production"),
         ("Plan coordination", "Personal logistics"), ("Comms coordination", "Message drafting"),
         ("Debug coordination", "Debug & setup"), ("Triage coordination", "Inbox triage")]
CMAP = dict(zip(TASKS, COLORS))
TASK_CANON = {t.lower(): t for t in TASKS}
TASK_CANON.update({a.lower(): t for a, t in zip(ALIASES, TASKS)})
RN = {t: {"D": d, "W": w} for t, (d, w) in zip(TASKS, ROLES)}
DEFAULT_SV = ["Codex", "Claude Code", "Antigravity"]
MAX_SERVICES = 6
SERIF = "Georgia, 'Times New Roman', serif"
SANS = "'Helvetica Neue', Helvetica, Arial, sans-serif"
CHAR, GOLD, PURPLE, GREEN, DKGREEN = "#2B2F36", "#E0A100", "#8B5CF6", "#2FA866", "#165C37"
W, H = 1600, 1965
CX, CY, CR = 800, 1080, 735
OWNER_Y, OWNER_H, SB_Y, SB_H = 140, 32, 235, 46
BASE_OP = 0.22
NOTE_CTX = "Includes estimates from related sessions."
NOTE_ROLE = "Includes estimates from agent roles."


def canonical_task(task):
    raw = clean(task or "").strip()
    if not raw:
        return "Unclassified"
    return TASK_CANON.get(raw.lower(), raw)


def role_name(task, r):
    t = canonical_task(task)
    return RN.get(t, {}).get(r) or (f"{t} coordination" if r == "D" else f"{t} work")


def two_lines(name):
    """Split into two lines, keeping '&' with the word that follows it."""
    ws = name.split()
    if "&" in ws:
        k = ws.index("&")
        a, b = ws[:k], ws[k:]
        if a and b:
            return [" ".join(a), " ".join(b)]
    if len(ws) >= 2:
        k = max(1, len(ws) // 2)
        return [" ".join(ws[:k]), " ".join(ws[k:])]
    return [name]


def bez(p0, p1, p2, p3, t):
    u = 1 - t
    x = u**3 * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t**3 * p3[0]
    y = u**3 * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t**3 * p3[1]
    dx = 3 * u * u * (p1[0] - p0[0]) + 6 * u * t * (p2[0] - p1[0]) + 3 * t * t * (p3[0] - p2[0])
    dy = 3 * u * u * (p1[1] - p0[1]) + 6 * u * t * (p2[1] - p1[1]) + 3 * t * t * (p3[1] - p2[1])
    return x, y, dx, dy


def ribbon(p0, p1, p2, p3, w0, w1, n=28):
    L, R = [], []
    for k in range(n + 1):
        t = k / n
        x, y, dx, dy = bez(p0, p1, p2, p3, t)
        m = math.hypot(dx, dy) or 1
        nx, ny = -dy / m, dx / m
        h = (w0 + (w1 - w0) * t) / 2
        L.append((x + nx * h, y + ny * h)); R.append((x - nx * h, y - ny * h))
    return "M" + " L".join(f"{x:.1f} {y:.1f}" for x, y in L + R[::-1]) + "Z"


def vflow(xa, wa, ya, xb, wb, yb):
    ym = (ya + yb) / 2
    a0, a1, b0, b1 = xa - wa / 2, xa + wa / 2, xb - wb / 2, xb + wb / 2
    return (f"M{a0:.1f} {ya:.1f} C{a0:.1f} {ym:.1f} {b0:.1f} {ym:.1f} {b0:.1f} {yb:.1f} "
            f"L{b1:.1f} {yb:.1f} C{b1:.1f} {ym:.1f} {a1:.1f} {ym:.1f} {a1:.1f} {ya:.1f}Z")



_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def clean(s):
    return _CTRL.sub("", str(s))


def fit(s, maxc):
    maxc = max(1, int(maxc))
    return s if len(s) <= maxc else s[: max(1, maxc - 1)] + "…"


def js_json(o):
    """JSON safe inside an inline <script> (no </script>, <!--, U+2028)."""
    return (json.dumps(o).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


def _int(v, d=0):
    if isinstance(v, bool):
        return d
    try:
        return int(v)
    except (TypeError, ValueError):
        return d


def _normalize(groups, links):
    gs = []
    for k, g in enumerate(groups or []):
        role = "D" if g.get("role") == "D" else "W"
        svc = clean(g.get("svc") or "").strip() or "Unknown"
        gs.append({"i": _int(g.get("i"), k), "svc": svc,
                   "task": canonical_task(g.get("task")), "role": role,
                   "n": max(0, _int(g.get("n"), 1)),
                   "members": [clean(m) for m in (g.get("members") or [])],
                   "context": bool(g.get("context")), "roleOnly": bool(g.get("roleOnly"))})
    ids = {g["i"] for g in gs}
    ls = []
    for l in links or []:
        t = l.get("type")
        if t not in ("delegation", "inferred", "peer"):
            continue
        f, to = _int(l.get("f"), -1), _int(l.get("t"), -1)
        if f == to or f not in ids or to not in ids:
            continue
        ls.append({"f": f, "t": to, "type": t, "c": max(1, _int(l.get("c"), 1))})
    return gs, ls


def _services(gs):
    seen = []
    for g in gs:
        if g["svc"] not in seen:
            seen.append(g["svc"])
    svs = [s for s in DEFAULT_SV if s in seen] + sorted(s for s in seen if s not in DEFAULT_SV)
    if len(svs) > MAX_SERVICES:
        keep = [s for s in svs if s != "Other"][: MAX_SERVICES - 1]
        for g in gs:
            if g["svc"] not in keep:
                g["svc"] = "Other"
        svs = keep + ["Other"]
    return svs


def render(groups, links, owner, html_path, svg_path):
    groups, links = _normalize(groups, links)
    SV = _services(groups)
    owner = clean(owner or "").strip()
    title = f"How {owner}’s agents work together" if owner else "How agents work together"
    layout(groups, links)
    svg, js_data = _build_svg(groups, links, SV, owner, title)
    page = _build_page(svg, js_data, title)
    for p, text in ((html_path, page), (svg_path, '<?xml version="1.0" encoding="UTF-8"?>\n' + svg)):
        p = Path(p)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")


def _build_svg(groups, links, SV, owner, title):
    G = {g["i"]: g for g in groups}
    dmax = max([l["c"] for l in links if l["type"] != "peer"] or [1])
    pmax = max([l["c"] for l in links if l["type"] == "peer"] or [1])

    k_sv = max(1, len(SV))
    tot = {s: sum(g["n"] for g in groups if g["svc"] == s) for s in SV}
    mt = max(list(tot.values()) or [1]) or 1
    maxw = min(440.0, 1380.0 / k_sv - 24)
    minw = min(200.0, maxw * 0.5)
    bw = {s: max(minw, maxw * tot[s] / mt) for s in SV}
    spacing = min(470.0, 1460.0 / k_sv)
    bcx = {s: 800 + (i - (k_sv - 1) / 2) * spacing for i, s in enumerate(SV)}
    owner_x, OWNER_K = 800, 0.5
    owner_w = max(sum(bw.values()) * OWNER_K, 60.0)

    o = []
    A = o.append
    tfs = min(60.0, 1460 / (0.5 * max(1, len(title))))
    A(f'<svg id="svg" xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" '
      f'font-family="{SANS}"><rect width="{W}" height="{H}" fill="#FFFFFF"/>')
    A(f'<text x="70" y="104" font-family="{SERIF}" font-size="{tfs:.1f}" fill="#14171C" letter-spacing="-1">{html.escape(title)}</text>')
    A(f'<circle cx="{CX}" cy="{CY}" r="{CR}" fill="#FAFBFC" stroke="#E6E9ED" stroke-width="1.5"/>')

    # owner -> service
    x = owner_x - owner_w / 2
    tb = sum(bw.values()) or 1
    for s in SV:
        sw = owner_w * bw[s] / tb
        A(f'<path d="{vflow(x + sw / 2, sw, OWNER_Y + OWNER_H, bcx[s], bw[s], SB_Y)}" fill="{GREEN}" fill-opacity="0.30"/>')
        x += sw
    # service -> its delegating groups
    for s in SV:
        ds = sorted([g for g in groups if g["svc"] == s and g["role"] == "D"], key=lambda g: g["x"])
        sd = sum(g["n"] for g in ds) or 1
        x = bcx[s] - bw[s] / 2
        for g in ds:
            slot = bw[s] * g["n"] / sd
            fw = max(1.6, slot * 0.5)
            A(f'<path d="{vflow(x + slot / 2, fw, SB_Y + SB_H, g["x"], max(1.6, fw * 0.45), g["y"] - g["r"] * 0.5)}" '
              f'fill="{GREEN}" fill-opacity="0.15"/>')
            x += slot

    # links
    drawn = []
    for j, l in enumerate(links):
        a, b = G[l["f"]], G[l["t"]]
        peer = l["type"] == "peer"
        w = (1.5 + 8 * (l["c"] / pmax) ** 0.65) if peer else (2.0 + 22 * (l["c"] / dmax) ** 0.65)
        dist = math.hypot(b["x"] - a["x"], b["y"] - a["y"])
        k = 0.12 + 0.5 * min(1.0, dist / (2 * CR))
        p1 = (a["x"] + (CX - a["x"]) * k, a["y"] + (CY - a["y"]) * k)
        p2 = (b["x"] + (CX - b["x"]) * k, b["y"] + (CY - b["y"]) * k)
        col = {"delegation": CHAR, "inferred": GOLD, "peer": PURPLE}[l["type"]]
        drawn.append((w, j, col, ribbon((a["x"], a["y"]), p1, p2, (b["x"], b["y"]), w, w * 0.45)))
    for w, j, col, p in sorted(drawn, key=lambda t: -t[0]):
        A(f'<path id="l{j}" d="{p}" fill="{col}" fill-opacity="{BASE_OP}"/>')

    # nodes: satellites first, hubs on top
    for g in sorted(groups, key=lambda g: g["n"] >= 2):
        col = CMAP.get(g["task"], "#CBD5E1")
        gx, gy, r = g["x"], g["y"], g["r"]
        nm = role_name(g["task"], g["role"])
        status = "sessions that delegated" if g["role"] == "D" else "no outgoing delegation observed"
        tip = f'{nm} · {g["task"]} · {g["svc"]} · {status}' + (" · single session" if g["n"] < 2 else "")
        if g.get("context"):
            tip += " · " + NOTE_CTX
        if g.get("roleOnly"):
            tip += " · " + NOTE_ROLE
        title_el = f'<title>{html.escape(tip)}</title>'
        if g["n"] < 2:
            A(f'<g id="c{g["i"]}" style="cursor:pointer">{title_el}<circle cx="{gx:.1f}" cy="{gy:.1f}" r="{max(r, 7):.1f}" fill="#fff" fill-opacity="0.01"/>'
              f'<circle cx="{gx:.1f}" cy="{gy:.1f}" r="{r:.1f}" fill="{col}" stroke="#FFFFFF" stroke-width="1.2"/></g>')
            continue
        lines = two_lines(nm)
        fs = min(26.0, 0.46 * r, 1.55 * r / (0.61 * max(len(w) for w in lines)))
        if fs < 7:
            fs = 7.0
            lines = [fit(w, 1.55 * r / (0.61 * fs)) for w in lines]
        sv = g["svc"]
        fs2 = min(17.0, 0.3 * r, 1.5 * r / (0.56 * len(sv)))
        if fs2 < 6:
            fs2 = 6.0
            sv = fit(sv, 1.5 * r / (0.56 * fs2))
        lh, sh, gap = fs * 1.08, fs2 * 1.15, fs2 * 0.25
        y0 = gy - (len(lines) * lh + gap + sh) / 2
        t = "".join(f'<text x="{gx:.1f}" y="{y0 + (k + 0.5) * lh + fs * 0.35:.1f}" text-anchor="middle" font-size="{fs:.1f}" '
                    f'font-weight="700" fill="#101318">{html.escape(w)}</text>' for k, w in enumerate(lines))
        t += (f'<text x="{gx:.1f}" y="{y0 + len(lines) * lh + gap + sh / 2 + fs2 * 0.35:.1f}" text-anchor="middle" font-size="{fs2:.1f}" '
              f'fill="#101318" fill-opacity="0.75">{html.escape(sv)}</text>')
        ring = (f'<circle cx="{gx:.1f}" cy="{gy:.1f}" r="{r + 1.5:.1f}" fill="none" stroke="{DKGREEN}" stroke-width="2"/>'
                if g["role"] == "D" else "")
        A(f'<g id="c{g["i"]}" style="cursor:pointer">{title_el}<circle cx="{gx:.1f}" cy="{gy:.1f}" r="{r:.1f}" fill="{col}" stroke="#FFFFFF" stroke-width="2.5"/>{ring}{t}</g>')

    # owner + platform bars
    A(f'<rect x="{owner_x - owner_w / 2:.1f}" y="{OWNER_Y}" width="{owner_w:.1f}" height="{OWNER_H}" rx="6" fill="{DKGREEN}"/>')
    oname = owner.upper() if owner else "YOU"
    ofs = 19.0
    ocap = (owner_w - 16) / (0.62 * ofs + 2)
    if len(oname) > ocap:
        ofs = max(10.0, min(19.0, (owner_w - 16) / (0.62 * len(oname) + 2)))
        oname = fit(oname, (owner_w - 16) / (0.62 * ofs + 2))
    A(f'<text x="{owner_x}" y="{OWNER_Y + 22}" text-anchor="middle" font-size="{ofs:.1f}" font-weight="700" fill="#FFFFFF" letter-spacing="2">{html.escape(oname)}</text>')
    for s in SV:
        lab = s
        fs = min(24.0, (bw[s] - 16) / (0.6 * len(lab)))
        if fs < 10:
            fs = 10.0
            lab = fit(lab, (bw[s] - 16) / (0.6 * fs))
        A(f'<rect x="{bcx[s] - bw[s] / 2:.1f}" y="{SB_Y}" width="{bw[s]:.1f}" height="{SB_H}" rx="6" fill="{GREEN}"/>'
          f'<text x="{bcx[s]:.1f}" y="{SB_Y + SB_H / 2 + fs * 0.35:.1f}" text-anchor="middle" font-size="{fs:.1f}" font-weight="700" fill="#FFFFFF">{html.escape(lab)}</text>')

    # legend: four ribbon keys only, centered and evenly spaced in one row
    y2 = CY + CR + 50
    FS, GAP = 19, 60
    keys = ((GREEN, "service ownership"), (CHAR, "delegation"), (GOLD, "inferred delegation"), (PURPLE, "peer call"))
    widths = [56 + len(lab) * FS * 0.52 for _, lab in keys]
    x = (W - (sum(widths) + GAP * (len(keys) - 1))) / 2
    for (col, lab), wd in zip(keys, widths):
        A(f'<path d="{ribbon((x, y2), (x + 16, y2 - 7), (x + 30, y2 + 7), (x + 46, y2), 11, 5)}" fill="{col}" fill-opacity="0.5"/>'
          f'<text x="{x + 56:.1f}" y="{y2 + 7}" font-size="{FS}" fill="#3A3F47">{html.escape(lab)}</text>')
        x += wd + GAP
    notes = ("Ribbon width shows how much work flows along a link, tapering toward the receiver.",
             "Tasks are estimated from prompts, role labels or related sessions, and some links are inferred.")
    for k, t in enumerate(notes):
        A(f'<text x="{W / 2:.0f}" y="{y2 + 44 + k * 28}" text-anchor="middle" font-size="16" fill="#3A3F47">{html.escape(t)}</text>')
    A('</svg>')

    data = {"C": [{"i": g["i"], "s": g["svc"], "t": g["task"], "r": g["role"], "single": g["n"] < 2,
                   "context": g["context"], "roleOnly": g["roleOnly"], "m": g["members"]} for g in groups],
            "L": links, "OP": BASE_OP, "RN": RN, "NC": NOTE_CTX, "NR": NOTE_ROLE}
    return "".join(o), js_json(data)


def _build_page(svg, js, title):
    return f'''<!DOCTYPE html><html><head><meta charset="utf-8"><title>{html.escape(title)}</title>
<style>body{{margin:0;background:#fff;font-family:{SANS};color:#14171C}}
#body{{display:flex;align-items:flex-start;gap:16px}}
#wrap{{position:relative;flex:1 1 auto;min-width:0}}
#svg{{width:100%;height:auto;display:block}}
@media(max-width:900px){{#body{{flex-direction:column}}#panel{{position:static!important;width:auto!important;flex:none!important;align-self:stretch;box-sizing:border-box}}}}
#panel{{position:sticky;top:16px;flex:0 0 245px;width:245px;box-sizing:border-box;margin:16px 16px 0 0;background:#fff;border:1px solid #E3E6EA;border-radius:10px;
box-shadow:0 8px 28px rgba(20,23,28,.12);padding:14px 16px;font-size:13px;line-height:1.5;z-index:9}}
#panel h4{{margin:0 0 4px;font-size:15px}}#panel h5{{margin:10px 0 2px;font-size:11px;letter-spacing:1px;color:#8A9099;text-transform:uppercase}}
#panel ul{{margin:0;padding-left:16px}}#panel .s{{color:#8A9099;font-size:12px}}#panel .none{{color:#A0A6AE}}
#panel button{{font:inherit;color:#2FA866;font-weight:600;background:none;border:0;padding:0;cursor:pointer}}</style></head>
<body><div id="body"><div id="wrap">{svg}</div><div id="panel"></div></div>
<script>
var D={js},C=D.C,L=D.L,OP=D.OP,RN=D.RN,sel=-1,detail=false;
function $(i){{return document.getElementById(i)}}
function esc(s){{return String(s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;")}}
function nm(c){{return (RN[c.t]&&RN[c.t][c.r])||(c.r=="D"?c.t+" coordination":c.t+" work")}}
function sub(c){{return c.t+" · "+c.s+" · "+(c.single?"single session":"group")}}
function list(title,m,s){{
  var k=Object.keys(m),h="<h5>"+title+"</h5>";
  if(!k.length)return h+"<div class=none>none</div>";
  h+="<ul>";
  k.forEach(function(i){{var c=CI[i];h+="<li>"+esc(nm(c))+" <span class=s>"+esc(sub(c))+(i==s?" · within this group":"")+(m[i]==2?" · inferred":"")+"</span></li>"}});
  return h+"</ul>";
}}
function top3(s,out){{
  var m={{}};
  L.forEach(function(l){{
    if(l.type=="peer")return;
    if(out?l.f!=s:l.t!=s)return;
    var o=CI[out?l.t:l.f];if(!o)return;
    m[o.t]=(m[o.t]||0)+l.c;
  }});
  var k=Object.keys(m).sort(function(a,b){{return m[b]-m[a]}}).slice(0,3);
  var h="<h5>"+(out?"Most frequent handoffs to":"Most frequent requests from")+"</h5>";
  if(!k.length)return h+"<div class=none>none observed</div>";
  return h+"<ul>"+k.map(function(t){{return "<li>"+esc(t)+"</li>"}}).join("")+"</ul>";
}}
function toggleDetail(){{detail=!detail;show(sel,true)}}
function show(s,keep){{
  if(!keep)detail=false;
  sel=s;
  for(var j=0;j<L.length;j++){{var e=$("l"+j);if(!e)continue;var on=s<0||L[j].f==s||L[j].t==s;e.setAttribute("fill-opacity",s<0?OP:(on?0.7:0.03));}}
  var near={{}};
  for(var j=0;j<L.length;j++){{if(L[j].f==s)near[L[j].t]=1;if(L[j].t==s)near[L[j].f]=1;}}
  for(var i=0;i<C.length;i++){{var e=$("c"+C[i].i);if(e)e.setAttribute("opacity",s<0||C[i].i==s||near[C[i].i]?1:0.2);}}
  var p=$("panel"),h="";
  if(s<0){{p.innerHTML="<h4>Click a circle</h4>to trace its handoffs and peer calls.";return;}}
  var c=CI[s];
  var dOut={{}},dIn={{}},pOut={{}},pIn={{}};
  L.forEach(function(l){{
    var f=l.type=="inferred"?2:1;
    if(l.type=="peer"){{if(l.f==s)pOut[l.t]=1;if(l.t==s)pIn[l.f]=1;return;}}
    if(l.f==s)dOut[l.t]=(dOut[l.t]||f)==f?f:1;
    if(l.t==s)dIn[l.f]=(dIn[l.f]||f)==f?f:1;
  }});
  h="<h4>"+esc(nm(c))+"</h4>"+esc(sub(c))+" · "+(c.r=="D"?"sessions that delegated":"no outgoing delegation observed");
  h+=top3(s,c.r=="D");
  h+="<div class=s style='margin-top:8px'>Tasks are estimated from prompts, role labels or related sessions, and some links are inferred.</div>";
  if(c.context)h+="<div class=s style='margin-top:4px'>"+esc(D.NC)+"</div>";
  if(c.roleOnly)h+="<div class=s style='margin-top:4px'>"+esc(D.NR)+"</div>";
  h+=list("Hands off to",dOut,s)+list("Receives work from",dIn,s)+list("Calls (peer)",pOut,s)+list("Called by (peer)",pIn,s);
  h+="<div style='margin-top:10px'><button type='button' id='sd' onclick='toggleDetail()'>Session detail "+(detail?"▾":"→")+"</button></div>";
  if(detail){{
    h+="<h5>Local sessions</h5>";
    h+=c.m.length?"<ul>"+c.m.map(function(m){{return "<li>"+esc(m)+"</li>"}}).join("")+"</ul>":"<div class=none>none listed</div>";
  }}
  p.innerHTML=h;
}}
var CI={{}};C.forEach(function(c){{CI[c.i]=c}});
C.forEach(function(c){{var e=$("c"+c.i);if(e)e.addEventListener("click",function(ev){{ev.stopPropagation();show(sel==c.i?-1:c.i)}})}});
$("svg").addEventListener("click",function(){{show(-1)}});
show(-1);
</script></body></html>'''
