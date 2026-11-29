# -*- coding: utf-8 -*-
"""口播封面生成：自动选最佳帧 + 3:4/9:16 裁切 + 标题文字排版

流程：
1. 在指定时间窗内均匀抽样帧，按「清晰度(Laplacian方差) + 人脸大小 + 眼睛睁开」打分选帧
   ——封面大忌是闭眼帧/模糊帧，选帧逻辑内置排除
2. 按目标比例居中裁切（默认 3:4 = 1080x1440 抖音封面规格，可选 9:16）
3. PIL 叠加标题：大字标题（白字黑描边）+ 可选副标题 + 可选底部色条强调

用法：
python gen_cover.py --video 素材.mp4 --out cover.png \
    --title "越饿越容易反弹" --subtitle "别再饿肚子减肥了" \
    --window 2 40 --ratio 3:4
"""
import argparse, os, sys, subprocess
import numpy as np
import cv2

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
BUNDLED_FONT = os.path.join(_SCRIPT_DIR, 'NotoSansSC-Regular.ttf')  # 随技能分发，Noto OFL 许可
# 注意：平台限制技能包仅两级目录，字体不能放 scripts/fonts/ 子目录
WIN_FONT = 'C:/Windows/Fonts/msyhbd.ttc'   # 微软雅黑 Bold
WIN_FONT_REG = 'C:/Windows/Fonts/msyh.ttc'

_CMAP_CACHE = {}

def _font_covers(path, text):
    """检查字体 cmap 是否覆盖 text 的所有字符（防生僻字渲染成豆腐块）。

    技能内字体是子集（ASCII+GB2312+常用符号，~2MB，压平台 3MB 限制），
    生僻字/部分繁体不在其中——检测到缺字就整段切系统字体兜底。
    cmap 手动解析 sfnt（format 4/12），不依赖 fontTools。
    """
    if path in _CMAP_CACHE:
        return all(ord(c) in _CMAP_CACHE[path] for c in text)
    import struct
    codes = set()
    with open(path, 'rb') as f:
        data = f.read()
    num_tables = struct.unpack('>H', data[4:6])[0]
    cmap_off = None
    for i in range(num_tables):
        rec = data[12 + 16 * i: 12 + 16 * (i + 1)]
        if rec[:4] == b'cmap':
            cmap_off = struct.unpack('>I', rec[8:12])[0]
            break
    if cmap_off is None:
        _CMAP_CACHE[path] = None  # 解析不了就默认可用，交给渲染层
        return True
    n = struct.unpack('>H', data[cmap_off + 2:cmap_off + 4])[0]
    best = None  # (platformID, encodingID, sub_off)，3/10 > 3/1 > 0/*
    for i in range(n):
        p = cmap_off + 4 + 8 * i
        pid, eid, off = struct.unpack('>HHI', data[p:p + 8])
        if (pid, eid) == (3, 10):
            best = (pid, eid, cmap_off + off)
        elif (pid, eid) == (3, 1) and (best is None or best[1] < 10):
            best = (pid, eid, cmap_off + off)
        elif pid == 0 and best is None:
            best = (pid, eid, cmap_off + off)
    if best is None:
        _CMAP_CACHE[path] = None
        return True
    sub = best[2]
    fmt = struct.unpack('>H', data[sub:sub + 2])[0]
    if fmt == 12:
        n_groups = struct.unpack('>I', data[sub + 12:sub + 16])[0]
        for g in range(n_groups):
            s, e = struct.unpack('>II', data[sub + 16 + 12 * g: sub + 24 + 12 * g])
            codes.update(range(s, e + 1))
    elif fmt == 4:
        seg2 = struct.unpack('>H', data[sub + 6:sub + 8])[0]
        seg = seg2 // 2
        end_base = sub + 14
        start_base = end_base + seg2 + 2
        for i in range(seg):
            s = struct.unpack('>H', data[start_base + 2 * i: start_base + 2 * i + 2])[0]
            e = struct.unpack('>H', data[end_base + 2 * i: end_base + 2 * i + 2])[0]
            if s == 0xFFFF:
                continue
            codes.update(range(s, e + 1))
    _CMAP_CACHE[path] = codes
    return all(ord(c) in codes for c in text) if codes else True


def _system_font():
    for path in (WIN_FONT, WIN_FONT_REG, 'C:/Windows/Fonts/simhei.ttf',
                 '/System/Library/Fonts/PingFang.ttc',
                 '/System/Library/Fonts/STHeiti Medium.ttc',
                 '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc'):
        if os.path.exists(path):
            return path
    return None


def load_font(size, bold=True, text=None):
    """字体四级兜底：技能内打包字体（覆盖足且无缺字）→ Windows/Mac/Linux 系统字体 → 明确报错。

    2026-11-29：旧版写死 C:/Windows/Fonts，Mac 用户封面直接崩；Noto 子集打包后解决。
    平台限制技能包 ≤3MB，字体子集化到常用字——标题含子集外字符时整段切系统字体，
    避免生僻字渲染成豆腐块。
    """
    from PIL import ImageFont
    if os.path.exists(BUNDLED_FONT) and (text is None or _font_covers(BUNDLED_FONT, text)):
        return ImageFont.truetype(BUNDLED_FONT, size)
    sys_path = _system_font()
    if sys_path:
        return ImageFont.truetype(sys_path, size)
    if os.path.exists(BUNDLED_FONT):  # 系统全没有，宁可子集渲染（可能个别缺字）也不直接死
        return ImageFont.truetype(BUNDLED_FONT, size)
    raise RuntimeError(
        '找不到任何可用中文字体（技能内 scripts/NotoSansSC-Regular.ttf 丢失且系统无中文字体）。'
        '请从 https://fonts.google.com/noto 下载 Noto Sans SC 放到 scripts/ 目录')


def pick_best_frame(video, t0, t1, n=14):
    """抽样帧 → 清晰度+人脸大小打分，返回 (时间, 帧)"""
    cap = cv2.VideoCapture(video)
    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    dur = cap.get(cv2.CAP_PROP_FRAME_COUNT) / fps
    t0 = max(0, t0); t1 = min(dur - 0.1, t1)
    ts = list(np.linspace(t0, t1, n))
    face_cascade = cv2.CascadeClassifier(
        os.path.join(cv2.data.haarcascades, 'haarcascade_frontalface_default.xml'))
    eye_cascade = cv2.CascadeClassifier(
        os.path.join(cv2.data.haarcascades, 'haarcascade_eye.xml'))
    best = None  # (score, t, frame)
    for t in ts:
        cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
        ok, frame = cap.read()
        if not ok:
            continue
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        sharp = cv2.Laplacian(gray, cv2.CV_64F).var()
        h, w = frame.shape[:2]
        faces = face_cascade.detectMultiScale(gray, 1.1, 4, minSize=(w//8, w//8))
        face_area = 0.0
        eyes_open = True
        if len(faces):
            fx, fy, fw, fh = max(faces, key=lambda f: f[2] * f[3])
            face_area = (fw * fh) / (w * h)
            roi = gray[fy:fy + fh, fx:fx + fw]
            eyes = eye_cascade.detectMultiScale(roi, 1.1, 4)
            eyes_open = len(eyes) >= 1  # 检到眼=睁眼；闭眼帧检出眼数少
        # 清晰度为主，人脸占比加分，闭眼/无人脸扣分
        score = sharp / 50.0 + face_area * 20 + (3 if (eyes_open and face_area > 0.02) else -4)
        if best is None or score > best[0]:
            best = (score, t, frame)
    cap.release()
    if best is None:
        raise RuntimeError('时间窗内抽帧失败')
    return best[1], best[2]


def crop_ratio(frame, ratio):
    """按目标比例居中裁切并放大到标准宽度"""
    h, w = frame.shape[:2]
    if ratio == '9:16':
        tw, th = 1080, 1920
    else:  # 3:4
        tw, th = 1080, 1440
    target = tw / th
    cur = w / h
    if cur > target:   # 太宽 → 裁左右
        nw = int(h * target)
        x0 = (w - nw) // 2
        frame = frame[:, x0:x0 + nw]
    else:              # 太高 → 裁下（顶部锚定：人脸在上方，且胸口位的成片字幕被裁出画外）
        nh = int(w / target)
        frame = frame[0:nh]
    return cv2.resize(frame, (tw, th), interpolation=cv2.INTER_LANCZOS4)


def split_balanced(title, max_per_line=7):
    """均衡断行：尽量把字符均分到各行，避免孤字行"""
    if len(title) <= max_per_line:
        return [title]
    n_lines = -(-len(title) // max_per_line)
    base = len(title) // n_lines
    extra = len(title) % n_lines
    lines, i = [], 0
    for k in range(n_lines):
        take = base + (1 if k < extra else 0)
        lines.append(title[i:i + take])
        i += take
    return lines


def bottom_mask(img, frac=0.34):
    """底部处理三连：局部模糊（杀掉源视频自带字幕，文字读不出）→ 渐变压暗 → 羽化过渡。

    实测教训（11月29日封面）：旧版只做轻微压暗（底部16%、alpha 73%*t^2.5），
    对「字幕位置偏高」的片（烧录字幕出现在封面 80% 高度处）完全无效，
    原字幕与封面标题打架。blur+压暗+羽化三连无痕解决。
    """
    h = img.shape[0]
    # 1) 局部模糊：70% 以下区域高斯模糊，文字笔画消失；顶部 80px 羽化防硬边
    y0b = int(h * 0.70)
    band = img[y0b:h]
    blurred = cv2.GaussianBlur(img, (31, 31), 18)[y0b:h]
    fh = min(80, h - y0b)
    ramp = np.linspace(0, 1, fh, dtype=np.float32)[:, None, None]
    ones = np.ones((h - y0b - fh, 1, 1), dtype=np.float32)
    am = np.concatenate([ramp, ones], axis=0)
    img[y0b:h] = (blurred * am + band.astype(np.float32) * (1 - am)).astype(np.uint8)
    # 2) 渐变压暗：底缘最深 ~88%，向上快速变透明
    y0 = int(h * (1 - frac))
    t = (np.arange(y0, h, dtype=np.float32) - y0) / (h - y0)
    alpha = (225 * t ** 1.4 / 255.0)[:, None, None]
    band = img[y0:h].astype(np.float32)
    dark = np.array([8, 6, 4], dtype=np.float32)
    img[y0:h] = (band * (1 - alpha) + dark * alpha).astype(np.uint8)
    return img


def draw_text(img_bgr, title, subtitle):
    """标题白字黑描边大字，副标题小一号；超宽自动缩字号防裁切；返回 PIL 图"""
    from PIL import Image, ImageDraw
    img = Image.fromarray(cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB))
    d = ImageDraw.Draw(img)
    W, H = img.size
    lines = split_balanced(title)
    # 字号自适应：任一行超过画布 92% 宽就缩小字号，直到全部放下（最低 40）
    size = 96
    all_text = ''.join(lines) + (subtitle or '')
    while size > 40:
        stroke = max(3, size // 14)
        font = load_font(size, text=all_text)
        if all((d.textbbox((0, 0), ln, font=font, stroke_width=stroke)[2]
                - d.textbbox((0, 0), ln, font=font, stroke_width=stroke)[0])
               <= W * 0.92 for ln in lines):
            break
        size -= 4
    font = load_font(size, text=all_text)
    y = int(H * 0.60)
    stroke = max(3, size // 14)
    for ln in lines:
        bbox = d.textbbox((0, 0), ln, font=font, stroke_width=stroke)
        tw = bbox[2] - bbox[0]
        d.text(((W - tw) // 2 - bbox[0], y), ln, font=font, fill=(255, 255, 255, 255),
               stroke_width=stroke, stroke_fill=(20, 12, 8, 255))
        y += int(size * 1.22)
    if subtitle:
        f2 = load_font(int(size * 0.42), bold=False, text=subtitle)
        bbox = d.textbbox((0, 0), subtitle, font=f2, stroke_width=2)
        tw = bbox[2] - bbox[0]
        d.text(((W - tw) // 2 - bbox[0], y + 18), subtitle, font=f2,
               fill=(255, 240, 200, 255), stroke_width=2, stroke_fill=(20, 12, 8, 255))
    return cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--video', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--title', required=True)
    ap.add_argument('--subtitle', default='')
    ap.add_argument('--window', nargs=2, type=float, default=[1.0, 40.0],
                    help='选帧时间窗（秒），默认 1-40s')
    ap.add_argument('--ratio', default='3:4', choices=['3:4', '9:16'])
    ap.add_argument('--at', type=float, default=None, help='手动指定帧时间，跳过自动选帧')
    args = ap.parse_args()

    if args.at is not None:
        cap = cv2.VideoCapture(args.video)
        cap.set(cv2.CAP_PROP_POS_MSEC, args.at * 1000)
        ok, frame = cap.read()
        cap.release()
        if not ok:
            sys.exit('指定时间抽帧失败')
        t = args.at
    else:
        t, frame = pick_best_frame(args.video, args.window[0], args.window[1])
        print(f'自动选帧 t={t:.2f}s')

    frame = crop_ratio(frame, args.ratio)
    frame = bottom_mask(frame)
    frame = draw_text(frame, args.title, args.subtitle)
    os.makedirs(os.path.dirname(args.out) or '.', exist_ok=True)
    ok, buf = cv2.imencode('.png', frame, [cv2.IMWRITE_PNG_COMPRESSION, 6])
    if not ok:
        sys.exit('PNG 编码失败（中文路径请用 imencode，本脚本已内置）')
    buf.tofile(args.out)
    print(f'COVER_OK: {args.out}  {frame.shape[1]}x{frame.shape[0]}')


if __name__ == '__main__':
    main()
