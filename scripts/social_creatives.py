"""Render a reviewed editorial pack offline. See docs/social-creatives.md for the schema."""
import argparse
import json
from math import isfinite
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit


CHANNELS = ('instagram', 'linkedin', 'facebook-page', 'threads', 'x', 'pinterest', 'telegram')
DIAGRAMS = {'fork': 5, 'split': 5, 'risk': 5, 'flow': 6, 'check': 6, 'compare': 6, 'race': 7, 'calendar': 7, 'bars': 5}
INK, BLUE, GREEN, RED = '#11264d', '#0955de', '#007965', '#b74116'
VIOLET, LILAC = '#6043a9', '#f1ebfc'
MUTED, GRID, BG, WHITE = '#415d84', '#c2d6f3', '#f2f8ff', '#ffffff'
TINT, MINT, PEACH = '#e3efff', '#dff7ef', '#ffede4'


def text(value, limit):
    if (not isinstance(value, str) or not value.strip() or value.strip() != value
            or not value.isprintable() or len(value.encode('utf-16-le')) > limit * 2
            or re.search(r'[a-z][a-z0-9+.-]*://|www\.|[<>]', value, re.I)):
        raise ValueError(f'Expected short, plain text without links (maximum {limit} units)')
    return value


def validate(item):
    if not isinstance(item, dict) or not isinstance(item.get('url'), str):
        raise ValueError('Expected an article with a URL')
    url = urlsplit(item['url'])
    if (url.scheme != 'https' or not url.hostname or url.netloc != url.hostname
            or not re.fullmatch(r'/@[^/]+/[^/]+', url.path) or url.query or url.fragment
            or not item['url'].isprintable() or re.search(r'[?#\\\s]', item['url'])):
        raise ValueError('Expected a canonical HTTPS article URL')
    text(item['title'], 240)
    text(item['topic'], 28)
    pages = item['slides']
    if (not isinstance(pages, list) or len(pages) != 6
            or not all(isinstance(p, list) and len(p) == 4 for p in pages)
            or len({p[0] for p in pages}) != 6):
        raise ValueError('Provide six distinct slides')
    for first, second, lesson, diagram in pages:
        text(first, 35)
        text(second, 35)
        text(lesson, 150)
        if not isinstance(diagram, list) or not diagram:
            raise ValueError('Provide a diagram for each slide')
        kind, *args = diagram
        if len(args) != DIAGRAMS.get(kind):
            raise ValueError(f'Unexpected diagram type or arguments for {kind}')
        for value in args:
            text(value, 44)
        if kind == 'bars' and not (0 < float(args[3]) <= float(args[4]) and isfinite(float(args[4]))):
            raise ValueError('The first value must be positive and no larger than the second')
    text(item.get('takeaway', pages[3][2]), 150)
    if not isinstance(item['captions'], dict) or set(item['captions']) != set(CHANNELS):
        raise ValueError('Provide one caption per channel')
    for provider in CHANNELS:
        limit = 230 if provider == 'x' else 300
        text(item['captions'][provider], limit)
    if sum(1 if ord(c) <= 0x10ff else 2 for c in item['captions']['x']) > 255:
        raise ValueError('Shorten the X caption to leave room for a link')
    if len((item['captions']['threads'] + item['url']).encode('utf-16-le')) // 2 + 35 > 500:
        raise ValueError('Shorten the Threads caption to leave room for the article and campaign')
    quiz = item['quiz']
    if not isinstance(quiz, dict) or set(quiz) != {'question', 'options', 'correct_index', 'explanation'}:
        raise ValueError('Expected a question, options, correct index and explanation')
    text(quiz['question'], 255)
    answers = quiz['options']
    if (not isinstance(answers, list) or len(answers) != 4
            or len({text(answer, 95).casefold() for answer in answers}) != 4):
        raise ValueError('Provide four distinct answers')
    if type(quiz['correct_index']) is not int or quiz['correct_index'] not in range(4):
        raise ValueError('Expected one correct option index from 0 to 3')
    text(quiz['explanation'], 150)
    selection = item.get('pages', [1, 2, 4, 6])
    if len(selection) != 4 or sorted(set(selection)) != selection or any(
            type(n) is not int or n not in range(1, 7) for n in selection):
        raise ValueError('Choose four ordered PDF pages from the six slides')


def alt(slide):
    first, second, lesson, (kind, *args) = slide
    if kind in ('fork', 'split', 'risk'):
        labels = f'{args[0]}: {args[1]} to {args[2]}, {args[3]} to {args[4]}'
    elif kind == 'calendar':
        labels = f'{args[0]}. {args[5]}: {args[1]} to {args[3]}. {args[6]}: {args[2]} to {args[4]}'
    elif kind == 'race':
        a, b, c, q, r, s, t = args
        labels = f'{a} and {c} ask {b} before either writes. Replies: {s}, {t}'
    elif kind == 'bars':
        labels = f'{args[0]}. {args[1]}: {args[3]}, {args[2]}: {args[4]}'
    elif kind == 'compare':
        labels = f'{args[0]}: {args[1]}, {args[2]}. {args[3]}: {args[4]}, {args[5]}'
    else:
        labels = ' '.join(f'{a}: {b}' + ('' if b.endswith(('.', '?', '!')) else '.')
                          for a, b in zip(args[::2], args[1::2]))
    stop = '' if labels.endswith(('.', '?', '!')) else '.'
    return text(f'{first} {second} {labels}{stop} {lesson}', 500)


def label(c, x, y, value, max_width, size=20, color=INK, align='left', bold=True, minimum=15):
    from reportlab.pdfbase import pdfmetrics

    font = 'Diagram-Bold' if bold else 'Diagram'
    widths = pdfmetrics.getFont(font).face.charWidths
    if any(ord(char) not in widths for char in value):
        raise ValueError(f'Unsupported character in label: {value}')
    size = min(size, max_width / c.stringWidth(value, font, 1))
    if size < minimum:
        raise ValueError(f'Label needs shortening ({size:.1f} pt): {value}')
    c.setFont(font, size)
    c.setFillColor(color)
    {'left': c.drawString, 'center': c.drawCentredString, 'right': c.drawRightString}[align](x, y, value)


def box(c, x, y, w, h, fill, radius=10, edge=None):
    c.setFillColor(fill)
    if edge:
        c.setStrokeColor(edge)
    c.roundRect(x, y, w, h, radius, stroke=int(bool(edge)), fill=1)


def arrow(c, x, y, end, color):
    direction = 1 if end > x else -1
    c.setLineWidth(2.5)
    c.setStrokeColor(color)
    c.line(x, y, end, y)
    for offset in (-5, 5):
        c.line(end, y, end - direction * 7, y + offset)


def diagram(c, values):
    kind, *a = values
    c.setLineWidth(1.3)
    box(c, 0, 0, 470, 230, WHITE, 18, GRID)
    c.setLineCap(1)
    if kind in ('fork', 'split', 'risk'):
        box(c, 14, 84, 123, 63, TINT)
        label(c, 75, 109, a[0], 110, 20, BLUE, 'center')
        branches = {'fork': ((RED, PEACH), (GREEN, MINT)), 'split': ((BLUE, TINT), (VIOLET, LILAC)),
                    'risk': ((RED, PEACH), (RED, PEACH))}
        for i, (color, fill) in enumerate(branches[kind]):
            y = 162 - 112 * i
            c.setLineWidth(2.5)
            c.setStrokeColor(color)
            c.line(137, 115, 160, 115)
            c.line(160, 115, 160, y)
            arrow(c, 160, y, 301, color)
            label(c, 230, y + 14, a[1 + 2 * i], 160, 18, MUTED, 'center')
            box(c, 315, y - 31, 141, 62, fill)
            label(c, 385, y - 7, a[2 + 2 * i], 127, 20, color, 'center')
    elif kind == 'compare':
        for index, (color, fill) in enumerate(((BLUE, TINT), (VIOLET, LILAC))):
            x = 14 + 225 * index
            box(c, x, 14, 217, 202, fill, radius=13)
            label(c, x + 108, 169, a[index * 3], 197, 23, color, 'center')
            c.setStrokeColor(color)
            c.line(x + 18, 145, x + 199, 145)
            label(c, x + 108, 103, a[index * 3 + 1], 197, 20, INK, 'center')
            label(c, x + 108, 56, a[index * 3 + 2], 197, 19, color, 'center')
    elif kind in ('flow', 'check'):
        c.setStrokeColor(GRID)
        if kind == 'flow':
            c.setLineWidth(3)
            c.line(35, 43, 35, 186)
        for i in range(3):
            y = 184 - 69 * i
            color = BLUE if kind == 'flow' else GREEN
            c.setFillColor(color)
            c.circle(35, y, 14, stroke=0, fill=1)
            if kind == 'flow':
                label(c, 35, y - 6, str(i + 1), 26, 17, WHITE, 'center')
            else:
                c.setStrokeColor(WHITE)
                c.setLineWidth(2.6)
                c.line(28, y, 33, y - 5)
                c.line(33, y - 5, 42, y + 5)
            label(c, 65, y + 4, a[i * 2], 384, 21, color)
            label(c, 65, y - 19, a[i * 2 + 1], 384, 19, INK, bold=False)
    elif kind == 'race':
        xs = (73, 235, 397)
        for i, x in enumerate(xs):
            label(c, x, 196, a[i], 136, 19, INK, 'center')
            c.setStrokeColor(GRID)
            c.setDash(4, 3)
            c.line(x, 184, x, 13)
            c.setDash()
        for i, (start, end) in enumerate(((0, 1), (2, 1), (1, 0), (1, 2))):
            y = 146 - 42 * i
            color = BLUE if i % 2 == 0 else GREEN
            arrow(c, xs[start], y, xs[end], color)
            label(c, (xs[start] + xs[end]) / 2, y + 10, a[3 + i], 148, 18, color, 'center')
    elif kind == 'calendar':
        box(c, 1, 185, 468, 44, TINT, 14)
        label(c, 235, 199, a[0], 380, 20, MUTED, 'center')
        c.setStrokeColor(MUTED)
        c.setLineWidth(6)
        for x in (39, 431):
            c.line(x, 220, x, 236)
        for i in range(4):
            x = 45 + 126 * i
            label(c, x, 154, a[i + 1], 83, 18, MUTED, 'center')
            c.setLineWidth(1)
            c.setStrokeColor(GRID)
            c.line(x, 49, x, 144)
        for i, color in enumerate((BLUE, GREEN)):
            y = 103 - 48 * i
            box(c, 45 + 126 * i, y, 252, 39, color, 7)
            label(c, 108 + 252 * i, y + 13, a[i + 5], 114, 19, WHITE, 'center')
            box(c, 171, y, 126, 39, PEACH, 0)
            c.setStrokeColor(RED)
            c.setLineWidth(3)
            for x in range(174, 297, 10):
                c.line(x, y + 2, min(x + 18, 297), y + min(37, 2 * (297 - x)))
        label(c, 235, 18, 'Shared time', 400, 20, RED, 'center')
    elif kind == 'bars':
        label(c, 235, 194, a[0], 426, 20, MUTED, 'center')
        for i, color in enumerate((BLUE, RED)):
            y = 116 - 78 * i
            label(c, 25, y + 27, a[i + 1], 290, 20, INK)
            label(c, 445, y + 27, a[i + 3], 120, 22, color, 'right')
            box(c, 25, y, 420, 16, TINT, 5)
            box(c, 25, y, 420 * float(a[i + 3]) / float(a[4]), 16, color, 5)


def body_lines(c, paragraph, width=464):
    for size in (24, 23, 22, 21, 20, 19):
        lines = []
        for word in paragraph.split():
            if not lines or c.stringWidth(lines[-1] + ' ' + word, 'Diagram', size) > width:
                lines.append(word)
            else:
                lines[-1] += ' ' + word
        if len(lines) <= 3 and all(c.stringWidth(line, 'Diagram', size) <= width for line in lines):
            return size, lines
    raise ValueError(f'Lesson needs shortening: {paragraph}')


def render_card(c, brand, avatar, item, slide, page, total):
    first, second, lesson, values = slide
    c.setPageSize((540, 675))
    box(c, 0, 0, 540, 675, BG, 0)
    c.setFillColor('#d2e1fa')
    for x in range(10, 540, 22):
        for y in range(8, 675, 22):
            c.rect(x, y, 1.4, 1.4, fill=1, stroke=0)
    c.drawImage(str(avatar), 26, 603, 56, 56)
    label(c, 85, 625, brand, 170, 20)
    label(c, 504, 626, item['topic'].upper(), 238, 15, MUTED, 'right', minimum=13)
    size = min(52, 466 / max(c.stringWidth(s, 'Diagram-Bold', 1) for s in (first, second)))
    for y, phrase, color in ((554, first, INK), (501, second, BLUE)):
        label(c, 35, y, phrase, 468, size, color, minimum=31)
    c.saveState()
    c.translate(35, 234)
    diagram(c, values)
    c.restoreState()
    size, lines = body_lines(c, lesson)
    for i, line in enumerate(lines):
        y = 148 + (len(lines) - 1 - 2 * i) * size * 0.63
        label(c, 36, y, line, 468, size, INK, bold=False)
    c.setStrokeColor(GRID)
    c.line(36, 81, 504, 81)
    label(c, 36, 40, urlsplit(item['url']).hostname, 282, 17, BLUE)
    label(c, 504, 40, f'{page:02} / {total:02}' if total else 'SYSTEM DESIGN', 182, 16, MUTED, 'right')
    c.showPage()


def render(item, directory, brand, avatar):
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen.canvas import Canvas

    if 'Diagram' not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont('Diagram', 'Vera.ttf'))
        pdfmetrics.registerFont(TTFont('Diagram-Bold', 'VeraBd.ttf'))

    def document(path, slides, number=True):
        canvas = Canvas(str(path), pageCompression=1, invariant=True)
        canvas.setAuthor(brand)
        canvas.setTitle(item['title'])
        for page, slide in enumerate(slides, 1):
            render_card(canvas, brand, avatar, item, slide, page, len(slides) if number else 0)
        canvas.save()

    with TemporaryDirectory(dir=directory) as tmp:
        work = Path(tmp)
        slides = item['slides']
        document(work / 'linkedin.pdf', [slides[n - 1] for n in item.get('pages', [1, 2, 4, 6])])
        document(work / 'slides.pdf', slides)
        single = list(slides[0])
        single[2] = item.get('takeaway', slides[3][2])
        document(work / 'diagram.pdf', [single], number=False)
        for source, target in (('slides', 'slide'), ('diagram', 'diagram')):
            subprocess.run(['pdftoppm', '-r', '144', '-jpeg', '-jpegopt', 'quality=95',
                            *(['-singlefile'] if source == 'diagram' else []),
                            str(work / f'{source}.pdf'), str(work / target)], check=True)
        files = [f'slide-{i}.jpg' for i in range(1, 7)]
        for name in [*files, 'diagram.jpg', 'linkedin.pdf']:
            (work / name).replace(directory / name)
    return {
        'url': item['url'], 'title': item['title'], 'quiz': item['quiz'], 'captions': item['captions'],
        'image': {'file': f'{directory.name}/diagram.jpg', 'alt': alt(single)},
        'slides': [{'file': f'{directory.name}/{name}', 'alt': alt(slide)} for name, slide in zip(files, slides)],
        'document': {'file': f'{directory.name}/linkedin.pdf', 'title': ' '.join(slides[0][:2])},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pack', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--avatar', type=Path, required=True)
    parser.add_argument('--brand', required=True)
    args = parser.parse_args()
    if args.output.exists() or args.output.is_symlink():
        parser.error('Choose a new output directory to preserve the previous build')
    if not args.avatar.is_file():
        parser.error('Choose a local avatar file')
    items = json.loads(args.pack.read_text(encoding='utf-8'))
    if not isinstance(items, list) or not items:
        parser.error('Expected a nonempty array of articles')
    text(args.brand, 40)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=args.output.parent) as tmp:
        failures, manifest, urls = 0, [], set()
        for index, item in enumerate(items):
            try:
                validate(item)
                if item['url'] in urls:
                    raise ValueError('Duplicate article URL')
                urls.add(item['url'])
                directory = Path(tmp) / f'{index:02}'
                directory.mkdir()
                manifest.append(render(item, directory, args.brand, args.avatar))
            except (KeyError, ValueError, TypeError, OSError, subprocess.CalledProcessError) as exc:
                print(f'Item {index}: {type(exc).__name__}: {exc}')
                failures += 1
        print(f'Rendered {len(manifest)} articles, {failures} failed')
        if failures:
            raise SystemExit(1)
        path = Path(tmp) / 'manifest.json'
        path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        Path(tmp).rename(args.output)


if __name__ == '__main__':
    main()
