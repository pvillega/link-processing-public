#!/usr/bin/env python3
"""Convert Apple Mail mbox/raw-email exports to Markdown using only Python's stdlib.

Usage: python3 email-to-markdown.py --input-dir ~/Downloads --output /path/to/new-folder
Sources are read-only. Output must not exist. No network requests are made.
"""
import argparse
import hashlib
import json
import os
import re
import sys
import unicodedata
from email import policy
from email.parser import BytesParser
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit


def clean(value):
    # Newsletter preview padding includes invisible and soft-hyphen characters.
    return ''.join(c for c in str(value) if unicodedata.category(c) != 'Cf'
                   and c not in '\u034f\u00ad')


def inline(value):
    value = re.sub(r'\s+', ' ', clean(value)).strip()
    return re.sub(r'([\\`*\[\]<>])', r'\\\1', value)


class MarkdownHTML(HTMLParser):
    """Conservative HTML-to-text renderer which makes link destinations explicit."""
    BLOCKS = {'p', 'div', 'section', 'article', 'table', 'tr', 'blockquote',
              'ul', 'ol', 'header', 'footer'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.output = []
        self.ignored = []
        self.anchors = []
        self.pre = 0
        self.link_count = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if self.ignored:
            if tag in {'head', 'style', 'script'}:
                self.ignored.append(tag)
            return
        if tag in {'head', 'style', 'script'}:
            self.ignored.append(tag)
            return
        if tag in self.BLOCKS:
            self.output.append('\n\n')
        elif tag in {'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}:
            self.output.append('\n\n' + '#' * int(tag[1]) + ' ')
        elif tag == 'br':
            self.output.append('\n')
        elif tag == 'li':
            self.output.append('\n- ')
        elif tag in {'td', 'th'}:
            self.output.append(' | ')
        elif tag == 'pre':
            self.pre += 1
            self.output.append('\n\n~~~~\n')
        elif tag == 'a':
            url = attrs.get('href', '').strip()
            # Retain destinations; never follow them. Drop executable link schemes.
            safe = urlsplit(url).scheme.lower() in {'http', 'https', 'mailto', 'tel'}
            self.anchors.append(url if safe else '')
        elif tag == 'img' and attrs.get('alt'):
            self.output.append(inline(attrs['alt']))

    def handle_endtag(self, tag):
        if self.ignored:
            if tag == self.ignored[-1]:
                self.ignored.pop()
            return
        if tag == 'a' and self.anchors:
            url = self.anchors.pop()
            if url:
                url = url.replace('\r', '').replace('\n', '')
                url = url.replace('<', '%3C').replace('>', '%3E').replace(' ', '%20')
                self.output.append(' <' + url + '> ')
                self.link_count += 1
        elif tag == 'pre':
            self.pre = max(0, self.pre - 1)
            self.output.append('\n~~~~\n\n')
        elif tag in self.BLOCKS or re.fullmatch('h[1-6]', tag):
            self.output.append('\n\n')
        elif tag == 'li':
            self.output.append('\n')

    def handle_data(self, data):
        if not self.ignored:
            self.output.append(clean(data) if self.pre else
                               re.sub(r'\s+', ' ', clean(data)))

    def render(self):
        text = ''.join(self.output)
        text = re.sub(r'[ \t]+\n', '\n', text)
        text = re.sub(r'\n[ \t]+', '\n', text)
        return re.sub(r'\n{3,}', '\n\n', text).strip() + '\n'


def messages(path):
    with path.open('rb') as source:
        first = source.readline()
        if first.startswith(b'From '):
            # Open strictly read-only; retain only the current message in memory.
            current = bytearray()
            for line in source:
                if line.startswith(b'From '):
                    if current:
                        yield BytesParser(policy=policy.default).parsebytes(bytes(current))
                    current.clear()
                else:
                    if line.startswith(b'>From '):
                        line = line[1:]
                    current.extend(line)
            if current:
                yield BytesParser(policy=policy.default).parsebytes(bytes(current))
        else:
            source.seek(0)
            msg = BytesParser(policy=policy.default).parse(source)
            if not msg.get('From') and not msg.get('Subject'):
                raise ValueError('Not a recognised mbox or raw email export')
            yield msg


def convert(msg):
    body = msg.get_body(preferencelist=('html', 'plain'))
    links = 0
    if body is None:
        text = '[No supported text body found.]\n'
    else:
        content = body.get_content(errors='replace')
        if body.get_content_type() == 'text/html':
            renderer = MarkdownHTML()
            renderer.feed(content)
            renderer.close()
            text = renderer.render()
            links = renderer.link_count
        else:
            text = clean(content).strip() + '\n'
    heading = inline(msg.get('Subject') or '(No subject)')
    metadata = '\n'.join(f'**{field}:** {inline(msg.get(field, ""))}'
                         for field in ('Date', 'From', 'To', 'Cc', 'Message-ID')
                         if msg.get(field))
    attachments = [inline(part.get_filename() or '(unnamed attachment)')
                   for part in msg.iter_attachments()]
    if attachments:
        text += '\n## Attachments (contents not converted)\n\n' + '\n'.join(
            '- ' + name for name in attachments) + '\n'
    return f'# {heading}\n\n{metadata}\n\n---\n\n{text}', links, body is None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input-dir', type=Path, default=Path.home() / 'Downloads')
    parser.add_argument('--pattern', default='export-email*')
    parser.add_argument('--output', type=Path, required=True,
                        help='New output directory; existing directories are refused')
    args = parser.parse_args()
    sources = sorted(p for p in args.input_dir.expanduser().glob(args.pattern) if p.is_file())
    if not sources:
        parser.error('No matching input files')
    os.umask(0o077)
    destination = args.output.expanduser()
    destination.mkdir(parents=True, exist_ok=False)
    reports = []
    for source in sources:
        folder = destination / source.name
        folder.mkdir()
        count = links = missing = 0
        errors = []
        with (folder / '_index.md').open('w', encoding='utf-8') as index:
            index.write(f'# {inline(source.name)}\n\n')
            try:
                for number, msg in enumerate(messages(source), 1):
                    try:
                        markdown, found_links, no_body = convert(msg)
                        filename = f'{number:05d}.md'
                        (folder / filename).write_text(markdown, encoding='utf-8')
                        index.write(f'- [{number:05d}: {inline(msg.get("Subject") or "(No subject)")}]({filename})\n')
                        count += 1
                        links += found_links
                        missing += no_body
                    except Exception as exc:
                        errors.append({'message': number, 'error_type': type(exc).__name__})
            except Exception as exc:
                errors.append({'error_type': type(exc).__name__})
        # Hash in chunks: the source is never held in memory as one large blob.
        digest = hashlib.sha256()
        with source.open('rb') as stream:
            for chunk in iter(lambda: stream.read(65536), b''):
                digest.update(chunk)
        report = {'source': source.name, 'source_bytes': source.stat().st_size,
                  'sha256': digest.hexdigest(), 'messages_written': count,
                  'html_links_preserved': links, 'messages_without_text_body': missing,
                  'errors': errors}
        reports.append(report)
        print(f'{source.name}: {count} messages, {links} HTML links, '
              f'{missing} without text body, {len(errors)} errors')
    (destination / '_summary.json').write_text(json.dumps(reports, indent=2) + '\n', encoding='utf-8')
    print(f'Output: {destination}')
    return 1 if any(r['errors'] or r['messages_without_text_body'] for r in reports) else 0


if __name__ == '__main__':
    sys.exit(main())
