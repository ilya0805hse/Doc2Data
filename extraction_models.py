"""Model-specific OCR profiles and the Ollama catalog used in Text Extraction."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import http.client
import json
import os
from pathlib import Path
import re
import socket
import sys
import threading
import urllib.error
import urllib.request
from urllib.parse import urlsplit

import lightonocr
import providers

CATALOG = (
    ('lightonocr', 'LightOnOCR-3', 'richardyoung/lightonocr-3-4b:latest'),
    ('glm-ocr', 'GLM-OCR', 'glm-ocr:latest'),
    ('paddleocr', 'PaddleOCR-VL', 'seriouswebby/paddleocr-vl-1.6:latest'),
)
PROMPTS = {'glm-ocr': 'Text Recognition:', 'paddleocr': 'OCR:'}
ACTIVE_DOWNLOADS = {}
ACTIVE_REMOVALS = set()
DOWNLOAD_LOCK = threading.Lock()


@dataclass
class Download:
    completed: int = 0
    total: int = 0
    cancelled: bool = False
    finished: bool = False
    transport: socket.socket | None = None


def family(model):
    if lightonocr.version(model):
        return 'lightonocr'
    match = re.search(r'(?:^|/)(glm-ocr|paddleocr)(?=$|[-:])', model, re.I)
    return match[1].lower() if match else None


def ollama_profile(config, provider_id):
    profile = next((p for p in config['providers'] if p['id'] == provider_id), None)
    if not profile or profile['protocol'] != 'ollama':
        raise ValueError('Choose a saved Ollama provider to manage models.')
    return profile


def ollama_headers(profile):
    headers = {'Content-Type': 'application/json'}
    if key := providers.api_key(profile):
        headers['Authorization'] = 'Bearer ' + key
    return headers


def ollama_request(profile, path, body=None, timeout=10, *, method=None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(profile['base_url'].rstrip('/') + '/api/' + path,
                                     data=data, headers=ollama_headers(profile), method=method)
    return urllib.request.urlopen(request, timeout=timeout)


def installed_models(profile, *, timeout=10):
    try:
        with ollama_request(profile, 'tags', timeout=timeout) as response:
            entries = json.load(response)['models']
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ValueError('Could not list installed models. Check that Ollama is running and reachable.') from error
    if not isinstance(entries, list):
        raise ValueError('Ollama returned an invalid installed model list.')
    return sorted({item['name'] for item in entries
                   if isinstance(item, dict) and isinstance(item.get('name'), str) and item['name']}, key=str.casefold)


def model_storage(profile):
    if not providers.is_loopback(urlsplit(profile['base_url']).hostname):
        return {'location': 'remote', 'paths': []}
    if directory := os.environ.get('OLLAMA_MODELS'):
        return {'location': 'environment', 'paths': [str(Path(directory).expanduser())]}
    paths = [str(Path.home() / '.ollama' / 'models')]
    if sys.platform.startswith('linux'):
        paths.append('/usr/share/ollama/.ollama/models')
    return {'location': 'default', 'paths': paths}


def inventory(profile):
    names = installed_models(profile)

    def is_vision(name):
        try:
            with ollama_request(profile, 'show', {'model': name}, timeout=5) as response:
                return 'vision' in json.load(response).get('capabilities', [])
        except (OSError, ValueError, TypeError):
            return False

    with ThreadPoolExecutor(max_workers=5) as pool:
        vision_models = [name for name, supports_vision in zip(names, pool.map(is_vision, names)) if supports_vision]
    installed_ocr = [name for name in vision_models if family(name)]
    installed_families = {family(name) for name in installed_ocr}
    return dict(ocr=installed_ocr, vision=[name for name in vision_models if not family(name)],
                downloadable=[dict(label=label, name=name) for kind, label, name in CATALOG
                              if kind not in installed_families])


def model_key(profile, model):
    if not isinstance(model, str) or not model or model != model.strip() or len(model) > 512:
        raise ValueError('Choose an Ollama model.')
    tag = model if ':' in model.rsplit('/', 1)[-1] else model + ':latest'
    return profile['base_url'].rstrip('/'), tag.casefold()


def require_installed_model(profile):
    key = model_key(profile, profile['model'])
    if not any(model_key(profile, name) == key for name in installed_models(profile, timeout=2)):
        raise ValueError('The selected Ollama model is not installed. Choose or download a model in Model providers.')


def pull_status(profile, model):
    key = model_key(profile, model)
    with DOWNLOAD_LOCK:
        download = ACTIVE_DOWNLOADS.get(key)
        if not download or download.finished:
            return {}
        return dict(completed=download.completed, total=download.total, cancelling=download.cancelled)


def cancel_pull(profile, model):
    key = model_key(profile, model)
    with DOWNLOAD_LOCK:
        download = ACTIVE_DOWNLOADS.get(key)
        if not download or download.finished:
            return False
        download.cancelled = True
        if download.transport is not None:
            try:
                # Interrupt the read and disconnect Ollama's streaming request.
                download.transport.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        return True


def remove_model(profile, model):
    key = model_key(profile, model)
    with DOWNLOAD_LOCK:
        if key in ACTIVE_DOWNLOADS or key in ACTIVE_REMOVALS:
            raise ValueError('Wait for the current model operation to finish.')
        ACTIVE_REMOVALS.add(key)
    try:
        with ollama_request(profile, 'delete', {'model': model}, method='DELETE'):
            pass
    except urllib.error.HTTPError as error:
        error.close()
        if error.code == 404:
            raise ValueError('This model is no longer installed.') from error
        raise ValueError(f'Ollama could not remove this model (HTTP {error.code}).') from error
    except OSError as error:
        raise ValueError('Could not reach Ollama to remove this model.') from error
    finally:
        with DOWNLOAD_LOCK:
            ACTIVE_REMOVALS.remove(key)


def pull(profile, model, *, catalog_only=True):
    if catalog_only and (not isinstance(model, str) or model not in {item[2] for item in CATALOG}):
        raise ValueError('Choose a model from the OCR download list.')
    key = model_key(profile, model)
    download = Download()
    endpoint = urlsplit(profile['base_url'])
    connection_type = http.client.HTTPSConnection if endpoint.scheme == 'https' else http.client.HTTPConnection
    connection = connection_type(endpoint.hostname, endpoint.port, timeout=10)
    with DOWNLOAD_LOCK:
        if key in ACTIVE_DOWNLOADS or key in ACTIVE_REMOVALS:
            raise ValueError('Wait for the current model operation to finish.')
        ACTIVE_DOWNLOADS[key] = download
    try:
        connection.connect()
        with DOWNLOAD_LOCK:
            if download.cancelled:
                return False
            download.transport = connection.sock
            download.transport.settimeout(120)
        connection.request('POST', endpoint.path.rstrip('/') + '/api/pull',
                           json.dumps({'model': model, 'stream': True}), ollama_headers(profile))
        layers = {}
        with connection.getresponse() as response:
            if response.status != 200:
                raise ValueError(f'Ollama could not download this model (HTTP {response.status}).')
            for line in response:
                event = json.loads(line)
                digest, total, completed = (event.get(field) for field in ('digest', 'total', 'completed'))
                with DOWNLOAD_LOCK:
                    if download.cancelled:
                        return False
                    if digest and isinstance(total, int) and total > 0 and isinstance(completed, int):
                        layers[digest] = max(0, min(total, completed)), total
                        download.completed = sum(layer[0] for layer in layers.values())
                        download.total = sum(layer[1] for layer in layers.values())
                    if event.get('error'):
                        raise ValueError('Ollama could not download this model: ' + str(event['error']))
                    if event.get('status') == 'success':
                        download.finished = True
                        return True
        raise ValueError('Ollama ended the download before reporting success.')
    except (OSError, http.client.HTTPException, ValueError) as error:
        with DOWNLOAD_LOCK:
            if download.cancelled:
                return False
            download.finished = True
        if isinstance(error, ValueError) and not isinstance(error, (json.JSONDecodeError, UnicodeError)):
            raise
        message = ('Could not download the OCR model. Check the Ollama connection and try again.'
                   if catalog_only else 'Could not download the model. Check the Ollama connection and try again.')
        raise ValueError(message) from error
    finally:
        connection.close()
        with DOWNLOAD_LOCK:
            ACTIVE_DOWNLOADS.pop(key, None)
