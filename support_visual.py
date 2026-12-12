"""原生透明渲染的球、近窗光幕和动作提示。"""

from functools import lru_cache

import numpy as np
from PIL import Image, ImageDraw, ImageFont


TINTS = {
    "check": ("#89ab9c", "#1e2e29", "#546d62"),
    "start": ("#8bdbb8", "#1b352b", "#496f5e"),
    "stop": ("#e2b881", "#382d21", "#856c4c"),
    "timeout": ("#f0b45e", "#3a2a12", "#9b6a25"),
    "scam": ("#ff6b6b", "#3d1717", "#b13a3a"),
    "ad": ("#c79cff", "#281c3c", "#7b58b5"),
    "bug": ("#ff9a62", "#3b2114", "#b45d2e"),
    "version": ("#6fd3ff", "#102c3b", "#2d7f9f"),
}


def ball_image(source, diameter, mode, dot):
    # 取映造玉球的面和会话图案，轮缘重新绘制为一层哑光薄边。
    scale = 4
    frame = Image.new("RGBA", (72 * scale, 72 * scale))
    draw = ImageDraw.Draw(frame)
    center = 36 * scale
    radius = diameter * scale / 2
    bounds = (center - radius, center - radius, center + radius, center + radius)
    rim = {"stop": "#805f3f", "start": "#5a8a72", "check": "#527264"}.get(mode, "#52685e")
    draw.ellipse(bounds, fill=rim)
    edge_width = round(1.1 * scale)
    inside = round(radius * 2) - edge_width * 2
    inset = round(center - inside / 2)
    if source is None:
        draw.ellipse((inset, inset, inset + inside, inset + inside), fill="#24483b")
        try:
            font = ImageFont.truetype("msyh.ttc", 12 * scale)
        except OSError:
            font = ImageFont.load_default()
        draw.text((center, center), "客服", font=font, fill="#f1eee2", anchor="mm")
    else:
        trim = max(1, round(source.width * 0.075))
        face = source.crop((trim, trim, source.width - trim, source.height - trim)).resize((inside, inside), Image.Resampling.LANCZOS)
        mask = Image.new("L", face.size)
        ImageDraw.Draw(mask).ellipse((0, 0, inside - 1, inside - 1), fill=255)
        face.putalpha(mask)
        frame.alpha_composite(face, (inset, inset))
    dot_at = round(center + radius * 0.56)
    if dot:
        r = round(2.5 * scale)
        draw.ellipse((dot_at - r, dot_at - r, dot_at + r, dot_at + r), fill=dot)
    return frame.resize((72, 72), Image.Resampling.LANCZOS)


@lru_cache(maxsize=48)
def window_wash(mode, height, left):
    """弧形贴窗光幕由亮沿和向窗内衰减的光面组成。"""
    tint = tuple(bytes.fromhex(TINTS[mode][0][1:]))
    x = np.arange(58, dtype=np.float32)
    # 光面沿边衰减，在上下端平滑归零，避免大面积覆盖正文。
    y = np.linspace(-1, 1, height, dtype=np.float32)
    cap = np.maximum(0, 1 - y * y) ** 1.65
    light = 100 * np.exp(-((x - 4) / 1.8) ** 2) + 104 * np.exp(-(x / 19) ** 1.32)
    out = np.empty((height, 58, 4), dtype=np.uint8)
    out[:, :, :3] = tint
    out[:, :, 3] = np.rint(cap[:, None] * light[None, :]).astype(np.uint8)
    wash = Image.fromarray(out, "RGBA")
    return wash if left else wash.transpose(Image.Transpose.FLIP_LEFT_RIGHT)


@lru_cache(maxsize=12)
def cue_badge(mode, caption):
    tint, background, stroke = TINTS[mode]
    canvas = Image.new("RGBA", (252, 64))
    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle((1, 3, 250, 60), radius=28, fill=background, outline=stroke, width=2)
    draw.ellipse((22, 27, 33, 38), fill=tint)
    try:
        font = ImageFont.truetype("msyh.ttc", 24)
    except OSError:
        font = ImageFont.load_default()
    draw.text((48, 32), caption, font=font, fill="#f2f0e8", anchor="lm")
    return canvas.resize((126, 32), Image.Resampling.LANCZOS)


def wash_placement(rect, point, span=242):
    x, y, right, bottom = rect
    px, py = point
    left = px - x <= (right - x) / 2
    height = min(span, bottom - y - 72)
    top = max(y + 52, min(bottom - height - 14, py - height // 2))
    bx = px + 47 if right - px >= 181 else px - 173
    bx = max(x + 14, min(right - 140, bx))
    by = max(y + 64, min(bottom - 45, py - 16))
    return left, height, (x + 1 if left else right - 59, top), (bx, by)
