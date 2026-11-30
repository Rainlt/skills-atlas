#!/usr/bin/env python3
"""Make inline WeChat article images offline in an existing local ZIP archive."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from html import unescape
import json
import math
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
from tempfile import NamedTemporaryFile
from threading import Event, Lock
import time
from urllib.parse import urlsplit
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from bs4 import BeautifulSoup
import requests

HOSTS = {'mmbiz.qpic.cn', 'mmecoa.qpic.cn'}
STYLE_URL = re.compile(r'''url\(\s*(?:"([^"\n]+)"|'([^'\n]+)'|([^)'"\s]+))\s*\)''', re.IGNORECASE)
MARKDOWN_IMAGE = re.compile(r'(!\[[^\]\n]*\]\(<?)((?:https?:)?//[^\s<>\)]+)(>?[^\n)]*\))', re.IGNORECASE)
LOCAL_ASSET = re.compile(r'(?:\.\./)*images/[0-9a-f]{64}\.(?:png|jpg|gif|webp|avif)\b')
MAX_BYTES = 32 * 1024 * 1024


def remote_url(value):
    value = unescape(value.strip())
    if value.startswith('//'):
        value = 'https:' + value
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    if parts.scheme not in {'https', 'http'} or not parts.netloc or not parts.path:
        return None
    if parts.scheme == 'https' and parts.netloc in HOSTS:
        return parts._replace(fragment='').geturl()
    return value


def allowed_asset(url):
    parts = urlsplit(url)
    return parts.scheme == 'https' and parts.netloc in HOSTS and not parts.fragment


def raster_extension(data):
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'png'
    if data.startswith(b'\xff\xd8\xff'):
        return 'jpg'
    if data.startswith((b'GIF87a', b'GIF89a')):
        return 'gif'
    if data.startswith(b'RIFF') and data[8:12] == b'WEBP':
        return 'webp'
    if data[4:8] == b'ftyp' and data[8:12] in {b'avif', b'avis'}:
        return 'avif'
    return None


def document_images(filename, content, replace):
    """Discover remote image references and optionally rewrite them in place."""
    if filename.lower().endswith('.md'):
        return MARKDOWN_IMAGE.sub(lambda match: match[1] + replace(match[2]) + match[3], content)
    soup = BeautifulSoup(content, 'html.parser')
    for img in soup.find_all('img'):
        original = img.get('data-src') or img.get('src') or ''
        if remote_url(original):
            img['src'] = replace(original)
            for attribute in ('data-src', 'srcset', 'data-srcset'):
                img.attrs.pop(attribute, None)
    for tag in soup.find_all(style=True):
        def rewrite_style(match):
            original = next(group for group in match.groups() if group is not None)
            updated = replace(original)
            return match[0] if updated == original else f'url("{updated}")'
        tag['style'] = STYLE_URL.sub(rewrite_style, tag['style'])
    return str(soup)


def fetch_images(urls, assets, jobs, interval):
    rate_lock = Lock()
    stopped = Event()
    next_start = 0.0

    def fetch(url):
        nonlocal next_start
        if not allowed_asset(url):
            return {'status': 'unsupported_origin'}
        with rate_lock:
            if stopped.is_set():
                return {'status': 'paused'}
            time.sleep(max(0, next_start - time.monotonic()))
            if stopped.is_set():
                return {'status': 'paused'}
            next_start = time.monotonic() + interval
        try:
            with requests.Session() as session:
                session.trust_env = False
                with session.get(url, timeout=(8, 20), allow_redirects=False, stream=True) as reply:
                    if reply.status_code == 429:
                        stopped.set()
                    if reply.status_code != 200:
                        return {'status': 'http_error', 'http': reply.status_code}
                    if not reply.headers.get('Content-Type', '').lower().startswith('image/'):
                        return {'status': 'not_an_image'}
                    data = bytearray()
                    for chunk in reply.iter_content(65536):
                        data.extend(chunk)
                        if len(data) > MAX_BYTES:
                            return {'status': 'size_limit'}
        except requests.RequestException as exc:
            return {'status': 'network_error', 'error_type': type(exc).__name__}
        extension = raster_extension(data)
        if not extension:
            return {'status': 'unsupported_image'}
        digest = sha256(data).hexdigest()
        asset = f'images/{digest}.{extension}'
        destination = assets / Path(asset).name
        with NamedTemporaryFile(dir=assets, delete=False) as temp:
            temp.write(data)
        os.replace(temp.name, destination)
        return {'status': 'saved', 'asset': asset, 'bytes': len(data)}

    results = {}
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        for index, (url, result) in enumerate(zip(urls, pool.map(fetch, urls)), 1):
            results[url] = result
            if index % 50 == 0 or index == len(urls):
                print(f'Checked {index}/{len(urls)} unique image URLs', flush=True)
    return results


def archive_images(source, destination, asset_store, jobs, interval):
    if source.resolve() == destination.resolve():
        raise ValueError('Use a different output ZIP and replace the original only after validation.')
    if destination.exists():
        raise ValueError('Choose a new output ZIP to preserve existing results.')
    asset_store.mkdir(parents=True, exist_ok=True)
    documents = {}
    usage = {}
    with ZipFile(source) as original:
        if '图片清单.json' in original.namelist():
            raise ValueError('This archive already has an image manifest; use --verify.')
        for name in original.namelist():
            path = PurePosixPath(name)
            if path.is_absolute() or '..' in path.parts or '\\' in name:
                raise ValueError('Unsafe ZIP member')
            if not name.lower().endswith(('.html', '.htm', '.md')):
                continue
            content = original.read(name).decode('utf-8')
            documents[name] = content
            def observe(value):
                url = remote_url(value)
                if url:
                    usage.setdefault(url, {}).setdefault(name, 0)
                    usage[url][name] += 1
                return value
            document_images(name, content, observe)
        data = fetch_images(list(usage), asset_store, jobs, interval)
        lost = sum(sum(usage[url].values()) for url, result in data.items() if result['status'] != 'saved')
        total = sum(sum(references.values()) for references in usage.values())
        files = sorted({r['asset'] for r in data.values() if r['status'] == 'saved'})
        report = {
            'images_referenced': total, 'localized': total - lost, 'missing': lost,
            'unique_urls': len(usage), 'unique_files': len(files),
            'records': [dict(data[url], url=url, articles=references) for url, references in usage.items()],
        }
        with ZipFile(destination, 'w', ZIP_DEFLATED) as archive:
            for name in original.namelist():
                if name not in documents:
                    archive.writestr(name, original.read(name))
                    continue
                parent = str(PurePosixPath(name).parent)
                def rewrite(value):
                    url = remote_url(value)
                    if not url:
                        return value
                    asset = data[url].get('asset')
                    if asset:
                        return posixpath.relpath(asset, parent)
                    return 'data:,'
                archive.writestr(name, document_images(name, documents[name], rewrite))
            for file in files:
                archive.write(asset_store / Path(file).name, file, compress_type=ZIP_STORED)
            archive.writestr('图片清单.json', json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    return verify_archive(destination)


def verify_archive(path):
    """Verify archive contents, hashes, and that all documented local references resolve."""
    with ZipFile(path) as archive:
        if archive.testzip() is not None:
            raise ValueError('Archive CRC check failed.')
        report = json.loads(archive.read('图片清单.json'))
        expected = {}
        checked = set()
        for record in report['records']:
            if record['status'] != 'saved':
                continue
            asset = record['asset']
            if asset not in checked:
                if not LOCAL_ASSET.fullmatch(asset) or not asset.startswith('images/'):
                    raise ValueError('Invalid asset path in manifest.')
                data = archive.read(asset)
                if len(data) != record['bytes'] or sha256(data).hexdigest() != PurePosixPath(asset).stem:
                    raise ValueError('Asset digest or size mismatch.')
                checked.add(asset)
            for doc, count in record['articles'].items():
                expected.setdefault(doc, Counter())[asset] += count
        for doc, counts in expected.items():
            content = archive.read(doc).decode('utf-8')
            folder = str(PurePosixPath(doc).parent)
            actual = Counter(posixpath.normpath(posixpath.join(folder, link)) for link in LOCAL_ASSET.findall(content))
            if counts != actual:
                raise ValueError(f'Image references do not match the manifest: {doc}')
        if len(checked) != report['unique_files'] or sum(sum(v.values()) for v in expected.values()) != report['localized']:
            raise ValueError('Image totals do not match the manifest.')
    return {key: value for key, value in report.items() if key != 'records'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('destination', type=Path, nargs='?')
    parser.add_argument('--asset-store', type=Path)
    parser.add_argument('--verify', action='store_true')
    parser.add_argument('--jobs', type=int, default=3, choices=range(1, 5))
    parser.add_argument('--interval', type=float, default=0.35)
    args = parser.parse_args()
    if args.verify:
        result = verify_archive(args.source)
    else:
        if args.destination is None or args.asset_store is None or not math.isfinite(args.interval) or args.interval < 0.25:
            parser.error('Provide a destination, asset store and an interval of at least 0.25 seconds.')
        result = archive_images(args.source, args.destination, args.asset_store, args.jobs, args.interval)
    print(json.dumps(result, ensure_ascii=False))
    return 2 if result['missing'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
