"""LightOnOCR prompt selection and interpretation of its page output."""
from dataclasses import dataclass
from html.parser import HTMLParser
import re

BLOCK_MARKER = re.compile(
    r'(?m)^\s*!\[([a-zA-Z_]+\+?)\]\(\s*-?\d{1,4}\s*,\s*-?\d{1,4}\s*,\s*-?\d{1,4}\s*,\s*-?\d{1,4}\s*\)'
)
HTML_TABLE = re.compile(r'<table\b[^>]*>.*?</table\s*>', re.IGNORECASE | re.DOTALL)
HEADING = re.compile(r'^\s{0,3}#{1,6}\s+')


@dataclass
class Block:
    label: str
    text: str


def version(model):
    match = re.search(r'(?:^|/)lightonocr(?:-(2|3))?(?=$|[-:])', model, re.IGNORECASE)
    return int(match[1] or 1) if match else None


def blocks(transcript):
    markers = list(BLOCK_MARKER.finditer(transcript))
    result = []
    first = markers[0].start() if markers else len(transcript)
    if prefix := transcript[:first].strip():
        result.append(Block('text', prefix))
    for index, marker in enumerate(markers):
        end = markers[index + 1].start() if index + 1 < len(markers) else len(transcript)
        text = transcript[marker.end():end].strip()
        if text:
            result.append(Block(marker[1].lower().rstrip('+'), text))
    return result


class TableParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.row = None
        self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == 'tr':
            self.row = []
        elif tag in ('td', 'th') and self.row is not None:
            self.cell = []
        elif tag == 'br' and self.cell is not None:
            self.cell.append(' ')

    def handle_endtag(self, tag):
        if tag in ('td', 'th') and self.cell is not None:
            self.row.append(' '.join(''.join(self.cell).split()))
            self.cell = None
        elif tag == 'tr' and self.row:
            self.rows.append(self.row)
            self.row = None

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)


def table_rows(html):
    parser = TableParser()
    parser.feed(html)
    parser.close()
    return parser.rows


def plain_text(markdown):
    def table(match):
        rows = table_rows(match[0])
        return '\n' + '\n'.join('\t'.join(row) for row in rows) + '\n' if rows else match[0]

    markdown = HTML_TABLE.sub(table, markdown)
    lines = []
    for line in markdown.splitlines():
        stripped = line.strip()
        if re.fullmatch(r'[-*_]{3,}', stripped) or re.fullmatch(r'!\[[^\]]*\]\([^)]*\)', stripped):
            continue
        line = re.sub(r'(\*\*|__)(.+?)\1', r'\2', HEADING.sub('', line))
        lines.append(line)
    return '\n'.join(lines).strip()


def word_text(transcript_blocks):
    def table(match):
        rows = table_rows(match[0])
        if not rows:
            return match[0]
        columns = max(len(row) for row in rows)
        lines = []
        for index, row in enumerate(rows):
            cells = [cell.replace('|', r'\|') for cell in row] + [''] * (columns - len(row))
            lines.append('| ' + ' | '.join(cells) + ' |')
            if index == 0:
                lines.append('| ' + ' | '.join(['---'] * columns) + ' |')
        return '\n\n' + '\n'.join(lines) + '\n\n'

    parts = []
    for block in transcript_blocks:
        text = HTML_TABLE.sub(table, block.text).strip()
        if block.label == 'title' and not HEADING.match(text):
            title, _, rest = text.partition('\n')
            text = '# ' + title + ('\n' + rest if rest else '')
        parts.append(text)
    return '\n\n'.join(parts)
