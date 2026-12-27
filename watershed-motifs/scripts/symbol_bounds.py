"""Local SVG path bounds for placing an icon in the exact placeholder viewport."""
import sys; sys.dont_write_bytecode = True

import math
import re


def _bezier(values):
    """Include the interior extrema of a quadratic or cubic Bézier coordinate."""
    yield values[0]
    yield values[-1]
    if len(values) == 3:
        p, q, r = values
        a, b, c = 0, p - 2*q + r, q - p
    else:
        p, q, r, s = values
        a, b, c = -p + 3*q - 3*r + s, 2*(p - 2*q + r), q - p
    disc = b*b - 4*a*c
    if disc < 0:
        return
    roots = [(-b + sign*math.sqrt(disc))/(2*a) for sign in (1, -1)] if a else ([-c/b] if b else [])
    for t in roots:
        if 0 < t < 1:
            row = values
            while len(row) > 1:
                row = [(1 - t)*x + t*y for x, y in zip(row, row[1:])]
            yield row[0]


def _arc(start, end, params):
    """Use the SVG endpoint-to-center conversion and test all four axis extrema."""
    rx, ry, rotation, large, sweep = params
    rx, ry = abs(rx), abs(ry)
    if not rx or not ry or start == end:
        return
    phi = math.radians(rotation)
    c, s = math.cos(phi), math.sin(phi)
    half = (start - end)/2
    x, y = c*half.real + s*half.imag, -s*half.real + c*half.imag
    scale = max(1, math.hypot(x/rx, y/ry))
    rx, ry = rx*scale, ry*scale
    length = (x/rx)**2 + (y/ry)**2
    k = (-1 if large == sweep else 1)*math.sqrt(max(0, (1 - length)/length))
    u, v = k*rx*y/ry, -k*ry*x/rx
    center = (start + end)/2 + complex(c*u - s*v, s*u + c*v)
    a = math.atan2((y - v)/ry, (x - u)/rx)
    b = math.atan2((-y - v)/ry, (-x - u)/rx)
    sign = 1 if sweep else -1
    span = (sign*(b - a)) % math.tau
    for angle in (math.atan2(-s*ry, c*rx), math.atan2(c*ry, s*rx)):
        for t in (angle, angle + math.pi):
            if (sign*(t - a)) % math.tau <= span:
                yield center + complex(c, s)*complex(rx*math.cos(t), ry*math.sin(t))


_NUMBER = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
_ARITY = {"M": 2, "L": 2, "H": 1, "V": 1, "C": 6, "S": 4, "Q": 4, "T": 2, "A": 7}


def path_box(data):
    """Return (x, y, width, height) in path coordinates, before its transform."""
    i = 0
    point = start = control = 0j
    command = previous = ""
    x_range, y_range = [], []
    while i < len(data):
        if data[i] in " \t\r\n,":
            i += 1
            continue
        if data[i].isalpha():
            command = data[i]
            i += 1
        op = command.upper()
        if not previous and op != "M":
            raise ValueError("An SVG path must begin with moveto")
        if op == "Z":
            point, previous, command = start, op, ""
            continue
        if op not in _ARITY:
            raise ValueError("Unknown SVG path command " + command)
        args = []
        for j in range(_ARITY[op]):
            while i < len(data) and data[i] in " \t\r\n,":
                i += 1
            if op == "A" and j in (3, 4):
                if i == len(data) or data[i] not in "01":
                    raise ValueError("Invalid SVG arc flags")
                args.append(int(data[i]))
                i += 1
            else:
                token = _NUMBER.match(data, i)
                if not token or not math.isfinite(float(token[0])):
                    raise ValueError("Invalid SVG path coordinates")
                args.append(float(token[0]))
                i = token.end()
        origin = point if command.islower() else 0j
        if op == "H":
            end = complex(args[0] + origin.real, point.imag)
        elif op == "V":
            end = complex(point.real, args[0] + origin.imag)
        else:
            end = origin + complex(*args[-2:])
        if op == "M":
            start = end
            command = "l" if command.islower() else "L"
        else:
            points = [point, end]
            if op in ("Q", "C", "T", "S"):
                controls = [origin + complex(*args[k:k+2]) for k in range(0, len(args)-2, 2)]
                if op in ("T", "S"):
                    reflect = previous in (("Q", "T") if op == "T" else ("C", "S"))
                    controls.insert(0, 2*point - control if reflect else point)
                control = controls[-1]
                points[1:1] = controls
                x_range.extend(_bezier([p.real for p in points]))
                y_range.extend(_bezier([p.imag for p in points]))
            else:
                if op == "A":
                    points.extend(_arc(point, end, args[:5]))
                x_range.extend(p.real for p in points)
                y_range.extend(p.imag for p in points)
        point, previous = end, op
    if not x_range or not all(math.isfinite(v) for axis in (x_range, y_range) for v in axis):
        raise ValueError("Empty or non-finite SVG path")
    left, top = min(x_range), min(y_range)
    return left, top, max(x_range) - left, max(y_range) - top
