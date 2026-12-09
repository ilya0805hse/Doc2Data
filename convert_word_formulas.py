"""Convert dollar-delimited LaTeX in an existing .docx to Word equations."""
import argparse
from copy import deepcopy
from io import BytesIO
from pathlib import Path
import re

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.text.run import Run

from text_conversion import WORD_FORMULA, word_equation

PLAIN_RUN_CHILDREN = {qn('w:rPr'), qn('w:t')}
DISPLAY_RUN_CHILDREN = PLAIN_RUN_CHILDREN | {qn('w:lastRenderedPageBreak')}
PLAIN_PARAGRAPH_CHILDREN = {qn('w:pPr'), qn('w:r'), qn('w:proofErr')}
MATH_CHILDREN = {qn('m:oMath'), qn('m:oMathPara')}


def plain_paragraph(paragraph, run_children=PLAIN_RUN_CHILDREN):
    return not paragraph.xpath('./w:pPr/w:sectPr') and all(
        child.tag in PLAIN_PARAGRAPH_CHILDREN
        and (child.tag != qn('w:r') or all(item.tag in run_children for item in child))
        for child in paragraph
    )


def display_equation(equation):
    display = OxmlElement('m:oMathPara')
    display.append(equation)
    return display


def convert_display_blocks(parent):
    """Handle display delimiters stored in their own Word paragraphs."""
    block = None
    converted = 0
    for paragraph in list(parent):
        if paragraph.tag != qn('w:p'):
            block = None
            continue
        if paragraph.text.strip() == '$$' and plain_paragraph(paragraph, DISPLAY_RUN_CHILDREN):
            if block is None:
                block = [paragraph]
                continue
            opening, *body = block
            if any(item.xpath('./m:oMath | ./m:oMathPara') for item in body):
                parent.remove(opening)
                parent.remove(paragraph)
                for item in body:
                    tag = re.fullmatch(r'\\tag(\*?)\{([^{}]+)\}', item.text.strip())
                    if tag and plain_paragraph(item, DISPLAY_RUN_CHILDREN):
                        runs = item.xpath('./w:r')
                        Run(runs[0], None).text = tag[2] if tag[1] else f'({tag[2]})'
                        for run in runs[1:]:
                            Run(run, None).text = ''
            elif body and all(plain_paragraph(item, DISPLAY_RUN_CHILDREN) for item in body):
                equation = word_equation('\n'.join(item.text for item in body), display=True)
                if equation is not None:
                    first = body[0]
                    for child in list(first):
                        if child.tag != qn('w:pPr'):
                            first.remove(child)
                    first.append(display_equation(equation))
                    for item in [opening, *body[1:], paragraph]:
                        parent.remove(item)
                    converted += 1
            block = None
        elif block is not None:
            block.append(paragraph)
    return converted


def run_groups(paragraph):
    """Group adjacent plain-text runs without crossing an existing equation or field."""
    runs = []
    for child in paragraph:
        if child.tag == qn('w:r') and all(item.tag in PLAIN_RUN_CHILDREN for item in child):
            runs.append(Run(child, None))
        elif child.tag != qn('w:proofErr') and runs:
            yield runs
            runs = []
    if runs:
        yield runs


def replace_formulas(runs, *, standalone):
    text = ''.join(run.text for run in runs)
    spans = []
    end = 0
    for run in runs:
        spans.append((end, end + len(run.text), run))
        end += len(run.text)

    converted = 0
    for match in reversed(list(WORD_FORMULA.finditer(text))):
        display = match.lastgroup == 'display'
        equation = word_equation(match[match.lastgroup], display=display)
        if equation is None:
            continue
        if display and standalone and text.strip() == match[0]:
            equation = display_equation(equation)
        first = None
        for start, stop, run in spans:
            if stop <= match.start() or start >= match.end():
                continue
            prefix = run.text[:max(0, match.start() - start)]
            suffix = run.text[match.end() - start:] if match.end() < stop else ''
            if first is None:
                first = run
                if suffix:
                    tail = Run(deepcopy(run._r), None)
                    tail.text = suffix
                    run._r.addnext(tail._r)
                run.text = prefix
                run._r.addnext(equation)
            else:
                run.text = suffix
        converted += 1

    # Word's manual conversion can leave a delimiter attached to an existing equation.
    if not converted and text.count('$') == 1:
        previous = runs[0]._r.getprevious()
        following = runs[-1]._r.getnext()
        if text.startswith('$') and previous is not None and previous.tag in MATH_CHILDREN:
            runs[0].text = runs[0].text.removeprefix('$')
        elif text.endswith('$') and following is not None and following.tag in MATH_CHILDREN:
            runs[-1].text = runs[-1].text.removesuffix('$')
    return converted


def convert_document(document):
    total = 0
    for part in document.part.package.parts:
        if part.content_type not in {
            document.part.content_type,
            'application/vnd.openxmlformats-officedocument.wordprocessingml.header+xml',
            'application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml',
        }:
            continue
        root = part.element
        paragraphs = list(root.xpath('.//w:p'))
        for parent in dict.fromkeys(paragraph.getparent() for paragraph in paragraphs):
            total += convert_display_blocks(parent)
        for paragraph in root.xpath('.//w:p'):
            standalone = plain_paragraph(paragraph)
            for runs in list(run_groups(paragraph)):
                total += replace_formulas(runs, standalone=standalone)
    return total


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path, help='Existing Word .docx file')
    parser.add_argument('output', type=Path, nargs='?', help='New .docx file (default: INPUT-equations.docx)')
    args = parser.parse_args()
    output = args.output or args.input.with_name(f'{args.input.stem}-equations.docx')
    if output.exists():
        parser.error(f'Output already exists: {output}')
    document = Document(args.input)
    converted = convert_document(document)
    buffer = BytesIO()
    document.save(buffer)
    with output.open('xb') as stream:
        stream.write(buffer.getbuffer())
    print(f'Converted {converted} formulas. Saved {output}')


if __name__ == '__main__':
    main()
