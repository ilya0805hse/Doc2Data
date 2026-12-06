"""Dependency checks and browser startup for the double-click launchers."""
import hashlib
import importlib
import importlib.metadata
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tarfile
import tempfile
import sys
import time
import urllib.request

from local_ocr import diagnostic, find_tesseract, list_languages

ROOT = Path(__file__).resolve().parent.parent
TESSDATA_SHA256 = "d0e3bb6f3b4e75748680524a1d116f2bfb145618f8ceed55b279d15098a530f9"


def say(message):
    print(message, flush=True)


def check_dependencies():
    say('Checking Python libraries…')
    try:
        from pip._vendor.packaging.requirements import Requirement
    except ImportError:
        subprocess.run([sys.executable, '-m', 'ensurepip', '--upgrade'], check=True)
        from pip._vendor.packaging.requirements import Requirement
    missing = []
    for line in (ROOT / 'requirements.txt').read_text().splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        requirement = Requirement(line)
        if requirement.marker and not requirement.marker.evaluate():
            continue
        try:
            version = importlib.metadata.version(requirement.name)
            if version not in requirement.specifier:
                missing.append(line)
        except importlib.metadata.PackageNotFoundError:
            missing.append(line)
    if missing:
        say('Installing missing or incompatible libraries: ' + ', '.join(missing))
        subprocess.run([sys.executable, '-m', 'pip', 'install', '-r', str(ROOT / 'requirements.txt')], check=True)
    subprocess.run([sys.executable, '-m', 'pip', 'check'], check=True)
    for module in ('pypdf', 'docx', 'openpyxl', 'xlrd', 'pymupdf'):
        importlib.import_module(module)
    say('Python libraries are ready.')


def install_language_data(executable):
    data_home = Path(os.environ.get('DOCTODATA_HOME', ROOT / '.data')).expanduser().resolve()
    destination = data_home / 'tessdata-fast-4.1.0'
    if destination.is_dir():
        return destination
    say('Downloading the full Tesseract language and script collection…')
    data_home.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=data_home) as temporary:
        staging = Path(temporary) / 'tessdata'
        staging.mkdir()
        original = Path(os.environ.get('TESSDATA_PREFIX', Path(executable).parent / 'tessdata'))
        if original.is_dir():
            shutil.copytree(original, staging, dirs_exist_ok=True)

        url = 'https://github.com/tesseract-ocr/tessdata_fast/archive/refs/tags/4.1.0.tar.gz'
        with tempfile.TemporaryFile() as archive, urllib.request.urlopen(url, timeout=60) as response:
            digest = hashlib.sha256()
            while chunk := response.read(1024 * 1024):
                digest.update(chunk)
                archive.write(chunk)
            if digest.hexdigest() != TESSDATA_SHA256:
                raise ValueError('The Tesseract language archive failed its checksum verification.')
            archive.seek(0)
            with tarfile.open(fileobj=archive, mode='r:gz') as package:
                for member in package:
                    relative = Path(member.name).parts[1:]
                    if not member.isfile() or not relative or not relative[-1].endswith('.traineddata'):
                        continue
                    if not (len(relative) == 1 or len(relative) == 2 and relative[0] == 'script'):
                        continue
                    target = staging.joinpath(*relative)
                    target.parent.mkdir(exist_ok=True)
                    with package.extractfile(member) as source, target.open('wb') as output:
                        shutil.copyfileobj(source, output)
        try:
            staging.rename(destination)
        except OSError:
            if not destination.is_dir():
                raise
    return destination


def check_ocr():
    try:
        executable = find_tesseract()
        brew = shutil.which('brew') if sys.platform == 'darwin' else None
        if brew:
            packages = ['tesseract-lang'] if executable else ['tesseract', 'tesseract-lang']
            for package in packages:
                installed = subprocess.run([brew, 'list', '--versions', package], capture_output=True)
                if installed.returncode != 0 or not installed.stdout.strip():
                    say(f'Installing {package} for local OCR…')
                    subprocess.run([brew, 'install', package], check=True)
            executable = shutil.which('tesseract', path=str(Path(brew).parent)) or find_tesseract()
        elif not executable and sys.platform == 'win32':
            winget = shutil.which('winget')
            if winget:
                say('Installing Tesseract for local OCR…')
                subprocess.run([
                    winget, 'install', '--id', 'tesseract-ocr.tesseract', '--exact',
                    '--source', 'winget', '--silent', '--accept-package-agreements',
                    '--accept-source-agreements',
                ], check=True)
                executable = find_tesseract()

        if not executable:
            prerequisite = {
                'darwin': 'Install Homebrew and reopen the launcher.',
                'win32': 'Enable Windows Package Manager (WinGet) and reopen the launcher.',
            }.get(sys.platform, 'Install Tesseract with your system package manager.')
            raise RuntimeError(f'Tesseract could not be found. {prerequisite}')

        os.environ['DOCTODATA_TESSERACT'] = str(Path(executable).absolute())
        executable = os.environ['DOCTODATA_TESSERACT']
        if sys.platform == 'win32':
            os.environ['DOCTODATA_TESSDATA'] = str(install_language_data(executable))
        elif sys.platform == 'darwin' and (not brew or os.environ.get('TESSDATA_PREFIX')):
            os.environ['TESSDATA_PREFIX'] = str(install_language_data(executable))
        languages = set(list_languages(executable))
        if not {'eng', 'rus'} <= languages and sys.platform in ('win32', 'darwin'):
            raise RuntimeError('Tesseract cannot see the English and Russian OCR language packs.')
        say(f'Local OCR is ready with {len(languages)} language and script models.')
    except (OSError, RuntimeError, ValueError, tarfile.TarError, subprocess.SubprocessError) as error:
        say(f'Local OCR setup could not finish: {diagnostic(error)}')
        return False
    return True


def is_doctodata(url):
    # Ignore system proxies for the local readiness check.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=1) as response:
            return b'<title>DocToData' in response.read(4096)
    except (OSError, ValueError):
        return False


def open_browser(url):
    if sys.platform == 'win32':
        os.startfile(url)
    else:
        subprocess.run(['/usr/bin/open', url], check=True)


def main():
    os.chdir(ROOT)
    check_dependencies()
    ocr_ready = check_ocr()
    if '--check-only' in sys.argv:
        return 0 if ocr_ready else 1
    port = int(os.environ.get('PORT', '8000'))
    if not 1 <= port <= 65535:
        raise ValueError('PORT must be between 1 and 65535.')
    url = f'http://127.0.0.1:{port}'
    if is_doctodata(url):
        say('DocToData is already running. If OCR is unavailable in that session, stop the old server and reopen this launcher.')
        open_browser(url)
        return
    with socket.socket() as probe:
        if probe.connect_ex(('127.0.0.1', port)) == 0:
            raise RuntimeError(f'Port {port} is used by another application. Set PORT to a free port and try again.')
    say('Starting DocToData. Keep this window open; press Ctrl+C to stop.')
    process = subprocess.Popen([sys.executable, '-u', str(ROOT / 'server.py')], cwd=ROOT)
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError(f'Server exited with code {process.returncode}. See its message above.')
            if is_doctodata(url):
                say('Ready: ' + url)
                open_browser(url)
                process.wait()
                return
            time.sleep(.25)
        raise RuntimeError('Server did not become ready within 30 seconds.')
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        say('\nDocToData stopped.')
    except Exception as error:
        say('\nCould not start DocToData: ' + str(error))
        sys.exit(1)
