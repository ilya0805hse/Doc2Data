"""Shared Tesseract command construction for setup and extraction."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys


def windows_installations():
    for variable in ('ProgramW6432', 'ProgramFiles', 'ProgramFiles(x86)'):
        if directory := os.environ.get(variable):
            candidate = Path(directory) / 'Tesseract-OCR' / 'tesseract.exe'
            if candidate.is_file():
                yield str(candidate)


def find_tesseract():
    pinned = os.environ.get('DOCTODATA_TESSERACT')
    if pinned and Path(pinned).is_file():
        return pinned
    executable = shutil.which('tesseract.exe' if sys.platform == 'win32' else 'tesseract')
    if sys.platform == 'win32':
        return next(windows_installations(), executable)
    return executable


def tesseract_command(executable, *args):
    data_dir = os.environ.get('DOCTODATA_TESSDATA')
    if sys.platform == 'win32' and data_dir:
        # Keep Unicode directory names out of the native executable's arguments.
        return [executable, *args, '--tessdata-dir', '.'], {'cwd': data_dir}
    return [executable, *args], {}


def list_languages(executable):
    command, options = tesseract_command(executable, '--list-langs')
    result = subprocess.run(command, capture_output=True, timeout=15, check=True, **options)
    return [line for line in result.stdout.decode('utf-8', errors='replace').splitlines() if re.fullmatch(r'[\w/]+', line)]


def diagnostic(error):
    if isinstance(error, subprocess.CalledProcessError):
        code = f'0x{error.returncode & 0xFFFFFFFF:08X}' if sys.platform == 'win32' else str(error.returncode)
        stderr = (error.stderr or b'').decode('utf-8', errors='replace').strip()
        return f'Exit {code}' + (f' · {stderr[:400]}' if stderr else '')
    if isinstance(error, subprocess.TimeoutExpired):
        return f'Tesseract timed out after {error.timeout} seconds.'
    return str(error)
