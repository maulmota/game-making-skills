"""Write the small synthetic humanoid-head fixture (original, generated geometry).

Decimetres, Y up, facing +Z, character's left at +X, like many humanoid OBJ bases.
A surface of revolution from chest to crown in group `body`, two one-quad eye
joints and one helper triangle. Torso rings come first so the head's source
IDs do not start at zero.

    python make_fixture.py OUT.obj
"""
import math
import sys
from pathlib import Path

SEG = 16
RINGS = [(12.0, 1.6, 1.0), (13.0, 1.4, 0.9), (14.2, .55, .55), (14.8, .55, .55), (15.4, .65, .8),
         (16.2, .75, .9), (16.9, .7, .85), (17.4, .45, .5), (17.6, .15, .15)]


def lines():
    out = ["# head-start synthetic fixture: generated, original, CC0", "s off"]
    for y, rx, rz in RINGS:
        for k in range(SEG):
            t = 2 * math.pi * k / SEG
            out.append(f"v {rx * math.sin(t):.6f} {y:.6f} {rz * math.cos(t):.6f}")
    for r in range(len(RINGS)):
        for k in range(SEG + 1):
            out.append(f"vt {k / SEG:.6f} {r / (len(RINGS) - 1):.6f}")
    eye0 = len(RINGS) * SEG
    for x in (.32, -.32):
        for dx, dy in ((-.03, -.03), (.03, -.03), (.03, .03), (-.03, .03)):
            out.append(f"v {x + dx:.6f} {16.6 + dy:.6f} 0.700000")
    out.append("v 0.000000 18.000000 0.000000")
    out.append("g body")
    for r in range(len(RINGS) - 1):
        for k in range(SEG):
            a, b = r * SEG + k, r * SEG + (k + 1) % SEG
            ta, tb = r * (SEG + 1) + k, r * (SEG + 1) + k + 1
            c, d, tc, td = b + SEG, a + SEG, tb + SEG + 1, ta + SEG + 1
            # counter-clockwise seen from outside
            out.append(f"f {a+1}/{ta+1} {b+1}/{tb+1} {c+1}/{tc+1} {d+1}/{td+1}")
    for name, base in (("joint-l-eye", eye0), ("joint-r-eye", eye0 + 4)):
        out += [f"g {name}", "f " + " ".join(str(base + i + 1) for i in range(4))]
    out += ["g helper-crown", f"f {eye0 + 9} {(len(RINGS) - 1) * SEG + 1} {(len(RINGS) - 1) * SEG + 2}"]
    return out


if __name__ == "__main__":
    target = Path(sys.argv[1])
    if target.exists():
        sys.exit(f"refusing to overwrite {target}")
    target.write_text("\n".join(lines()) + "\n", encoding="utf8")
