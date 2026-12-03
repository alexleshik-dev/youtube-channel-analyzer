"""Графики в SVG без внешних библиотек: одна зависимость меньше.
Все функции возвращают строку, шаблон вставляет её как есть.
"""
from html import escape


def _fmt(v):
    if v is None:
        return "—"
    v = float(v)
    if v >= 10**6:
        return f"{v / 10**6:.1f} млн".replace(".", ",")
    if v >= 10**3:
        return f"{v / 10**3:.1f} тыс".replace(".", ",")
    return f"{v:.0f}"


def bars(labels, values, height=170, color="#ff4d4d", every=1, unit=""):
    """Столбики. labels: подписи, values: числа (None = пропуск)."""
    w = 640
    pad_l, pad_r, pad_t, pad_b = 6, 6, 18, 26
    inner_w, inner_h = w - pad_l - pad_r, height - pad_t - pad_b
    n = max(1, len(values))
    maxv = max([v for v in values if v] or [1])
    slot = inner_w / n
    bw = max(3.0, slot - 4)
    out = [f'<svg viewBox="0 0 {w} {height}" class="chart" role="img">']
    for i, v in enumerate(values):
        if not v:
            continue
        bh = inner_h * (v / maxv)
        x = pad_l + i * slot + (slot - bw) / 2
        y = pad_t + inner_h - bh
        out.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bw:.1f}" height="{bh:.1f}" '
                   f'rx="2" fill="{color}" opacity="0.85"><title>{escape(str(labels[i]))}: '
                   f'{_fmt(v)}{unit}</title></rect>')
        if bh > 22 and n <= 14:
            out.append(f'<text x="{x + bw / 2:.1f}" y="{y - 5:.1f}" class="cv" '
                       f'text-anchor="middle">{_fmt(v)}</text>')
    for i, lab in enumerate(labels):
        if i % every:
            continue
        x = pad_l + i * slot + slot / 2
        out.append(f'<text x="{x:.1f}" y="{height - 8}" class="cl" '
                   f'text-anchor="middle">{escape(str(lab))}</text>')
    out.append("</svg>")
    return "".join(out)


def line(labels, values, height=170, color="#35c07a"):
    """Ломаная по точкам: рост канала во времени."""
    w = 640
    pad_l, pad_r, pad_t, pad_b = 10, 10, 18, 26
    inner_w, inner_h = w - pad_l - pad_r, height - pad_t - pad_b
    vals = [v for v in values if v is not None]
    if len(vals) < 2:
        return ""
    lo, hi = min(vals), max(vals)
    span = (hi - lo) or 1
    step = inner_w / (len(values) - 1)
    pts = []
    for i, v in enumerate(values):
        if v is None:
            continue
        x = pad_l + i * step
        y = pad_t + inner_h - inner_h * ((v - lo) / span)
        pts.append((x, y, v, labels[i]))
    poly = " ".join(f"{x:.1f},{y:.1f}" for x, y, _, _ in pts)
    out = [f'<svg viewBox="0 0 {w} {height}" class="chart" role="img">',
           f'<polyline points="{poly}" fill="none" stroke="{color}" stroke-width="2"/>']
    for x, y, v, lab in pts:
        out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" fill="{color}">'
                   f'<title>{escape(str(lab))}: {_fmt(v)}</title></circle>')
    out.append(f'<text x="{pad_l}" y="{height - 8}" class="cl">{escape(str(labels[0]))}</text>')
    out.append(f'<text x="{w - pad_r}" y="{height - 8}" class="cl" '
               f'text-anchor="end">{escape(str(labels[-1]))}</text>')
    out.append("</svg>")
    return "".join(out)


if __name__ == "__main__":
    s = bars(["пн", "вт", "ср"], [10, 20000, 500], every=1, unit=" просм.")
    assert s.startswith("<svg") and "20000" not in s and "20,0 тыс" in s
    assert bars(["a"], [None]).count("<rect") == 0
    assert line(["1", "2"], [1, 2]).count("<circle") == 2
    assert line(["1"], [1]) == ""
    print("ok: графики собираются, пустые значения не ломают")
