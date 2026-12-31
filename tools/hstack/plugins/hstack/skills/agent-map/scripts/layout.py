"""Organic circular network layout (stdlib only).

layout(groups, links) sets x, y, r on each group dict (METR-style hubs plus
satellites inside one circle) and returns the list."""
import math
import random

CX, CY, R = 800.0, 1080.0, 735.0
GAP = 5.0
TARGET_FILL = 0.37
GOLDEN = math.pi * (3 - math.sqrt(5))


class _Hash:
    def __init__(self, cell=60.0):
        self.cell = cell
        self.d = {}

    def add(self, x, y, r):
        k = (int(x // self.cell), int(y // self.cell))
        self.d.setdefault(k, []).append((x, y, r))

    def free(self, x, y, r, maxr):
        c = self.cell
        span = int((r + maxr + GAP) // c) + 1
        kx, ky = int(x // c), int(y // c)
        for i in range(kx - span, kx + span + 1):
            for j in range(ky - span, ky + span + 1):
                for ox, oy, orr in self.d.get((i, j), ()):
                    m = r + orr + GAP
                    dx, dy = x - ox, y - oy
                    if dx * dx + dy * dy < m * m:
                        return False
        return True


def _place(order, base_r, targets, scale):
    """Place nodes greedily; return {idx: (x, y, r)} or None on failure."""
    radii = {i: base_r[i] * scale for i in order}
    maxr = max(radii.values())
    sh = _Hash()
    out = {}
    for i in order:
        r = radii[i]
        tx, ty = targets[i]
        lim = R - r
        placed = False
        step = max(2.0, r * 0.35)
        for k in range(0, 60000):
            if k == 0:
                x, y = tx, ty
            else:
                d = step * math.sqrt(k) * 0.6
                a = k * GOLDEN
                x, y = tx + d * math.cos(a), ty + d * math.sin(a)
            dx, dy = x - CX, y - CY
            if dx * dx + dy * dy > lim * lim:
                if k > 3000 and d > 2 * R:
                    break
                continue
            if sh.free(x, y, r, maxr):
                sh.add(x, y, r)
                out[i] = (x, y, r)
                placed = True
                break
        if not placed:
            return None
    return out


def layout(groups, links):
    n_g = len(groups)
    if n_g == 0:
        return groups
    rng = random.Random(12345)
    idx = {g['i']: k for k, g in enumerate(groups)}

    # connectivity
    deg = [0.0] * n_g
    nbrs = [[] for _ in range(n_g)]
    for l in links:
        a, b = idx.get(l['f']), idx.get(l['t'])
        if a is None or b is None or a == b:
            continue
        c = max(1, l.get('c', 1))
        deg[a] += c
        deg[b] += c
        nbrs[a].append(b)
        nbrs[b].append(a)
    maxdeg = max(deg) or 1.0
    maxn = max(g['n'] for g in groups) or 1
    maxn = max(maxn, 1)

    # base radii
    base_r = {}
    for k, g in enumerate(groups):
        if g['n'] >= 2:
            base_r[k] = 29 + 89 * math.expm1(1.5 * math.sqrt(g['n'] / maxn)) / math.expm1(1.5)
        else:
            base_r[k] = 6 + 12 * math.log1p(deg[k]) / math.log1p(maxdeg)

    # task angles, ordered by total sessions so related tasks sit loosely together
    tot = {}
    for g in groups:
        tot[g['task']] = tot.get(g['task'], 0) + g['n']
    tasks = sorted(tot, key=lambda t: (-tot[t], str(t)))
    # interleave order so adjacent angles are not all the largest tasks
    arranged = tasks[0::2] + tasks[1::2][::-1]
    tang = {t: j * GOLDEN + 0.3 for j, t in enumerate(arranged)}

    hubs = sorted([k for k in range(n_g) if groups[k]['n'] >= 2],
                  key=lambda k: (-groups[k]['n'], k))
    sats = sorted([k for k in range(n_g) if groups[k]['n'] < 2],
                  key=lambda k: (-deg[k], k))
    order = hubs + sats

    # scale radii to target disk fill
    s2 = sum(base_r[k] ** 2 for k in range(n_g))
    scale = math.sqrt(TARGET_FILL * R * R / s2)

    for _ in range(40):
        targets = {}
        pos = {}
        # hub targets: big hubs inner, angle by task
        for k in hubs:
            g = groups[k]
            f = math.sqrt(g['n'] / maxn)
            rho = (0.06 + 0.78 * (1 - f) ** 1.3) * R
            a = tang[g['task']] + rng.uniform(-0.6, 0.6)
            targets[k] = (CX + rho * math.cos(a), CY + rho * math.sin(a))
        # satellite targets filled lazily below via two-pass placement
        rng_state = rng.getstate()
        for k in sats:
            a = tang[groups[k]['task']] + rng.uniform(-0.8, 0.8)
            rho = rng.uniform(0.35, 0.97) * R
            targets[k] = (CX + rho * math.cos(a), CY + rho * math.sin(a))
        # place hubs first
        res = _place(hubs, base_r, targets, scale) if hubs else {}
        if res is not None:
            pos.update(res)
            # satellites: aim near linked hubs, pushed outward / into gaps
            for k in sats:
                hs = [j for j in nbrs[k] if j in pos]
                if hs:
                    j = hs[rng.randrange(len(hs))]
                    hx, hy, hr = pos[j]
                    ang = math.atan2(hy - CY, hx - CX) + rng.uniform(-1.2, 1.2)
                    dist = hr + base_r[k] * scale + rng.uniform(10, 115)
                    targets[k] = (hx + dist * math.cos(ang), hy + dist * math.sin(ang))
            # satellites placed sequentially against already placed hubs
            sh_nodes = _place_with(pos, sats, base_r, targets, scale)
            if sh_nodes is not None:
                pos = sh_nodes
                for k, (x, y, r) in pos.items():
                    groups[k]['x'] = float(x)
                    groups[k]['y'] = float(y)
                    groups[k]['r'] = float(r)
                return groups
        scale *= 0.96
        rng = random.Random(12345 + _ + 1)
    # last resort (should not happen): tiny circles on a spiral
    for k, g in enumerate(groups):
        a = k * GOLDEN
        d = R * 0.9 * math.sqrt((k + 1) / n_g)
        g['x'] = CX + d * math.cos(a)
        g['y'] = CY + d * math.sin(a)
        g['r'] = 1.0
    return groups


def _place_with(pos, order, base_r, targets, scale):
    """Continue placement given already-placed circles in pos."""
    sh = _Hash()
    maxr = 0.0
    for x, y, r in pos.values():
        sh.add(x, y, r)
        maxr = max(maxr, r)
    for i in order:
        maxr = max(maxr, base_r[i] * scale)
    out = dict(pos)
    for i in order:
        r = base_r[i] * scale
        tx, ty = targets[i]
        lim = R - r
        placed = False
        step = max(2.0, r * 0.5)
        for k in range(0, 60000):
            if k == 0:
                x, y = tx, ty
            else:
                d = step * math.sqrt(k) * 0.6
                a = k * GOLDEN
                x, y = tx + d * math.cos(a), ty + d * math.sin(a)
            dx, dy = x - CX, y - CY
            if dx * dx + dy * dy > lim * lim:
                if k > 3000 and d > 2 * R:
                    break
                continue
            if sh.free(x, y, r, maxr):
                sh.add(x, y, r)
                out[i] = (x, y, r)
                placed = True
                break
        if not placed:
            return None
    return out
