"""从指定的个人微信群窗口读取文字气泡。验收模式只保存三类测试回执。"""

import argparse
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
import time
import unicodedata

from PIL import Image, ImageOps
import cv2
import numpy as np


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def normalized(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


def avatar_id(pixels, left, y, background):
    x = max(6, left - 51)
    top = max(0, y - 28)
    image = pixels[top:y + 38, x:x + 38, :]
    if image.shape[1] < 32:
        return ""
    occupied = np.max(np.abs(image.astype(np.int16) - background), axis=2).sum(axis=1) > 440
    padded = [False, *occupied.tolist(), False]
    edges = [i for i in range(len(padded) - 1) if padded[i] != padded[i + 1]]
    runs = [(a, b) for a, b in zip(edges[::2], edges[1::2]) if 24 <= b - a <= 43]
    if len(runs) != 1:
        return ""
    a, b = runs[0]
    face = cv2.resize(image[a:b], (8, 8), interpolation=cv2.INTER_AREA)
    return sha256((face // 16).tobytes()).hexdigest()[:20]


def incoming_regions(image, details=False):
    pixels = np.asarray(image.convert("RGB"))
    height, width = pixels.shape[:2]
    if width < 390 or height < 240:
        return []
    # 独立聊天没有左侧最近会话列表。按背景色找左侧灰色文字气泡，排除右侧己方气泡。
    background = np.median(pixels[125:height - 105, 6:14, :], axis=(0, 1)).astype(np.int16)
    gray = pixels.astype(np.int16)
    values = gray.mean(axis=2)
    separation = values - background.mean()
    mask = ((separation > 7) & (separation < 43)) if background.mean() < 90 else (
        (separation < -5) & (separation > -44))
    mask &= np.ptp(gray, axis=2) <= 9
    mask[:90, :] = False
    mask[height - 85:, :] = False
    mask[:, :57] = False
    mask[:, width - 14:] = False
    joined = cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    _, _, stats, _ = cv2.connectedComponentsWithStats(joined, connectivity=8)
    regions = []
    for x, y, w, h, area in stats[1:]:
        if not (58 <= x <= 113 and 25 <= w <= width - 64 and 22 <= h <= 200 and area >= 0.52 * w * h):
            continue
        body = image.crop((int(x + 7), int(y + 3), int(x + w - 4), int(y + h - 3)))
        member = avatar_id(pixels, x, y, background)
        fingerprint = sha256(body.convert("L").tobytes() + member.encode()).hexdigest()
        row = (int(y), body, member, fingerprint)
        if details:
            # 局部图只覆盖本气泡和昵称行，头像、相邻玩家、输入框和桌面不会进入归档。
            name_box = (int(x + 5), max(0, int(y - 19)), min(width, int(x + 175)), int(y - 2))
            receipt = (int(x), name_box[1], min(width, max(int(x + w + 4), name_box[2])), int(y + h + 2))
            row += (image.crop(name_box), image.crop(receipt))
        regions.append(row)
    if details:
        # 右侧本人消息只用于核对实际已发草稿，不当作玩家提问。
        red, green, blue = (gray[:, :, i] for i in range(3))
        outgoing = (green - red >= 35) & (green - blue >= 28) & (green >= 110)
        outgoing[:90, :] = False
        outgoing[height - 85:, :] = False
        outgoing[:, :width // 3] = False
        outgoing[:, width - 48:] = False
        marked = cv2.morphologyEx(outgoing.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
        _, _, stats, _ = cv2.connectedComponentsWithStats(marked, connectivity=8)
        for x, y, w, h, area in stats[1:]:
            if not (width - 124 <= x + w <= width - 48 and 26 <= w and 22 <= h <= 200 and area >= .55 * w * h):
                continue
            body = image.crop((int(x + 4), int(y + 3), int(x + w - 5), int(y + h - 3)))
            key = sha256(b"own" + body.tobytes()).hexdigest()
            regions.append((int(y), body, "desktop-account", key, None, body))
    return sorted(regions, key=lambda row: row[0])


def make_transport(peer, title):
    if peer is not None and (Path(peer) / "wx_windows.py").is_file():
        sys.path.insert(0, str(peer))
        from wx_windows import ChatScreen
        from wx_vision import _recognize as recognize_lines
    else:
        # 公开版带自己的截图和离线 OCR，不依赖内部客服项目。
        from portable_capture import ChatScreen, recognize_lines

    def recognize(image):
        gray = image.convert("L")
        # 原工具的 Windows 中文 OCR 可经管道读取裁图。深色气泡转为白底黑字，原截图不落盘。
        if np.asarray(gray).mean() < 138:
            gray = ImageOps.invert(gray)
        gray = ImageOps.autocontrast(gray)
        return "".join(text for text, _ in recognize_lines(ImageOps.expand(gray, border=9, fill=255)))

    def live():
        screen = ChatScreen(title)

        def capture():
            pairs = screen._candidates((title,))
            if len(pairs) != 1:
                raise RuntimeError("等待唯一的目标个人微信群窗口")
            hwnd, pid = pairs[0]
            if screen.u.IsIconic(hwnd) or screen.u.IsHungAppWindow(hwnd):
                raise RuntimeError("等待群聊窗口还原")
            box = wintypes.RECT()
            screen.u.GetClientRect(hwnd, ctypes.byref(box))
            if not (390 <= box.right <= 4000 and 240 <= box.bottom <= 3000):
                raise RuntimeError("群聊窗口太小或尺寸不可识别")
            scale = screen.u.GetDpiForWindow(hwnd) / 96
            if not .95 <= scale <= 3:
                raise RuntimeError("群聊窗口缩放不可识别")
            # 直接复用 PrintWindow 截图函数。绕过会点击、滚动、切窗或发送的观察循环。
            frame = screen._snapshot(hwnd, box.right, box.bottom)
            if screen._identity(hwnd, (title,)) != pid:
                raise RuntimeError("截图期间目标窗口改变")
            if scale != 1:
                frame = frame.resize((round(box.right / scale), round(box.bottom / scale)))
            return frame

        return capture

    return recognize, live


QUESTION = re.compile(r"[?？]|怎么|如何|哪里|哪儿|要不要|有没有|能不能|是不是|为啥|为什么|[吗么]$")
SUPPLEMENT = re.compile(r"补充|再说|还有|刚才|我说的是|具体是|就是指|忘了说|我指的是")
MENTION = re.compile(r"(?<![A-Za-z0-9._%+\-])@[\w\u3400-\u9fff]")


def inspect_history(args, capture, read_text):
    # 历史识别只记类别与计数。只读打开的群窗口，原文和头像留在进程内。
    started = time.monotonic()
    report = {"mode": "history", "status": "正在读取可见群消息", "screens": 0,
              "incoming": 0, "mentions": 0, "questions": 0, "sameSenderAdjacent": 0,
              "sameSenderSupplement": 0, "verified": False}
    screens, rows_seen, pairs_seen = set(), set(), set()
    recognized = {}
    while time.monotonic() - started < args.seconds:
        try:
            rows = incoming_regions(capture())
            keys = tuple(row[3] for row in rows)
            if not keys or keys in screens:
                time.sleep(.9)
                continue
            for _, image, _, key in rows:
                if key not in recognized:
                    recognized[key] = normalized(read_text(image))
            screens.add(keys)
            for position, (_, _, member, key) in enumerate(rows):
                text = recognized[key]
                if not text:
                    continue
                if key not in rows_seen:
                    rows_seen.add(key)
                    report["incoming"] += 1
                    tagged = bool(MENTION.search(text))
                    report["mentions"] += int(tagged)
                    report["questions"] += int(not tagged and QUESTION.search(text) is not None)
                if not position or not member:
                    continue
                prior_member, prior_key = rows[position - 1][2:]
                if prior_key == key or prior_member != member or (prior_key, key) in pairs_seen:
                    continue
                prior_text = recognized[prior_key]
                if not prior_text:
                    continue
                pairs_seen.add((prior_key, key))
                report["sameSenderAdjacent"] += 1
                if SUPPLEMENT.search(text) or QUESTION.search(prior_text) and not QUESTION.search(text):
                    report["sameSenderSupplement"] += 1
            report["screens"] = len(screens)
            report["verified"] = all(report[key] > 0 for key in ("mentions", "questions", "sameSenderSupplement"))
            report["status"] = "三类历史消息均已识别" if report["verified"] else "已读取，等待其他可见历史样本"
            write_json(args.report, report)
            print("HISTORY " + json.dumps(report, ensure_ascii=True), flush=True)
            if report["verified"]:
                return
        except (RuntimeError, OSError) as error:
            report["status"] = str(error)
            write_json(args.report, report)
        time.sleep(.9)
    report["status"] = "已结束本轮历史识别"
    write_json(args.report, report)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--peer", required=True, type=Path)
    parser.add_argument("--title", default="")
    parser.add_argument("--marker", default="")
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--image", type=Path)
    parser.add_argument("--history", action="store_true")
    parser.add_argument("--seconds", default=360, type=int)
    args = parser.parse_args()
    if not args.image and (not args.title or not args.history and not re.fullmatch(r"[\u4e00-\u9fff]{3,10}", args.marker)):
        parser.error("真群测试需要完整窗口标题和至少三个汉字的测试标记。")
    read_text, live = make_transport(args.peer.resolve(), args.title)
    report = {"status": "等待画面", "title": args.title, "verified": False, "matches": {}}
    if args.image:
        rows = incoming_regions(Image.open(args.image))
        report.update(status="仅附件样图", regions=len(rows), text=[read_text(r[1]) for r in rows])
        write_json(args.report, report)
        return
    capture = live()
    if args.history:
        inspect_history(args, capture, read_text)
        return
    start = time.monotonic()
    seen = None
    prior_screen = set()
    while time.monotonic() - start < args.seconds:
        try:
            rows = incoming_regions(capture())
            if seen is None:
                if not rows:
                    raise RuntimeError("等待可识别的左侧文字气泡")
                seen = {row[3] for row in rows}
                prior_screen = set(seen)
                report.update(status="基线已记录，等待三条新消息", baseline=len(rows), armed_at=utc_now())
                write_json(args.report, report)
                print("ARMED", flush=True)
                time.sleep(.8)
                continue
            current = {row[3] for row in rows}
            # 画面完全断开时先等下一帧，避免滚动或切换后把旧消息重新当作新消息。
            if not current or prior_screen and not current.intersection(prior_screen):
                time.sleep(.8)
                continue
            prior_screen = current
            for _, image, member, key in rows:
                if key in seen:
                    continue
                text = normalized(read_text(image))
                seen.add(key)
                for label in "甲乙丙":
                    if args.marker + label not in text:
                        continue
                    if (label == "甲") != ("@" in text):
                        continue
                    report["matches"][label] = {"at": utc_now(), "member": member, "hasMention": "@" in text}
                    write_json(args.report, report)
                    print("MATCH " + label, flush=True)
            matched = report["matches"]
            if len(matched) == 3 and matched["乙"]["member"] and matched["乙"]["member"] == matched["丙"]["member"]:
                report.update(status="三种真实群消息通过", verified=True, completed_at=utc_now())
                write_json(args.report, report)
                return
        except (RuntimeError, OSError) as error:
            report["status"] = str(error)
            write_json(args.report, report)
        time.sleep(.8)
    report["status"] = "等待超时，尚未取得三种消息及同一发言者证据"
    write_json(args.report, report)


if __name__ == "__main__":
    main()
