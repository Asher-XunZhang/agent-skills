"""One ZIP per completion; large ZIPs use Drive, never chat-visible volumes."""
import hashlib
import ipaddress
import json
from pathlib import Path, PurePosixPath
import re
import socket
import urllib.parse
import urllib.request
import zipfile

from attachment_transport import file_hash

CHAT_FILE_LIMIT = 29_000_000  # conservative margin below the IM 30 MB limit
MAX_REMOTE_BYTES = 64 * 1024 * 1024
MAX_BUNDLE_BYTES = 1024 * 1024 * 1024


def public_url(url):
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError('Unsupported remote attachment URL')
    if parsed.port not in (None, 80, 443):
        raise ValueError('Unsupported remote attachment port')
    addresses = socket.getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == 'https' else 80), type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
        raise ValueError('Remote attachment must use a public host')
    return url


class PublicRedirect(urllib.request.HTTPRedirectHandler):
    max_redirections = 3

    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return super().redirect_request(request, fp, code, msg, headers, public_url(newurl))


def fetch_remote(url, destination, settings=None):
    """Bounded public-image fetch into private staging; no application tokens."""
    settings = settings or {}
    proxy = settings.get('proxy')
    handlers = [PublicRedirect()]
    if proxy:
        handlers.append(urllib.request.ProxyHandler({'http': proxy, 'https': proxy}))
    opener = urllib.request.build_opener(*handlers)
    destination.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    total = 0
    try:
        request = urllib.request.Request(public_url(url), headers={'User-Agent': 'codex-feishu-notify'})
        with opener.open(request, timeout=30) as response, destination.open('wb') as output:
            destination.chmod(0o600)
            while True:
                data = response.read(min(1024 * 1024, MAX_REMOTE_BYTES + 1 - total))
                if not data:
                    break
                total += len(data)
                if total > MAX_REMOTE_BYTES:
                    raise ValueError('Remote attachment exceeds download limit')
                output.write(data)
        if not total:
            raise ValueError('Empty remote attachment')
    except BaseException:
        destination.unlink(missing_ok=True)
        raise


def original_name(part, staging):
    path = Path(part['source'])
    name = part.get('original_name') or (re.sub(r'^\d+-', '', path.name, count=1) if path.parent == staging else path.name)
    return Path(name.replace('\\', '/')).name or 'attachment'


def reserve(name, used):
    pure = PurePosixPath(name)
    if pure.is_absolute() or '..' in pure.parts or '\\' in name:
        raise ValueError('Unsafe ZIP entry')
    candidate, number = str(pure), 1
    while candidate.casefold() in used:
        number += 1
        candidate = str(pure.with_name(pure.stem + '-' + str(number) + pure.suffix))
    used.add(candidate.casefold())
    return candidate


def make_bundle(parts, destination, staging):
    used, checksums, total = {'CONTENTS.sha256'.casefold()}, [], 0
    written_dirs = set()
    temporary = destination.with_suffix('.zip.tmp')
    try:
        with zipfile.ZipFile(temporary, 'w', zipfile.ZIP_DEFLATED, compresslevel=6, strict_timestamps=False) as archive:
            for part in parts:
                source = Path(part['source'])
                if part.get('directory_archive'):
                    aliases = {}
                    with zipfile.ZipFile(source) as folder_zip:
                        for info in folder_zip.infolist():
                            path = PurePosixPath(info.filename)
                            if path.is_absolute() or '..' in path.parts or not path.parts:
                                raise ValueError('Unsafe ZIP entry')
                            if path.parts[0] not in aliases:
                                aliases[path.parts[0]] = reserve(path.parts[0], used)
                            renamed = str(PurePosixPath(aliases[path.parts[0]], *path.parts[1:]))
                            if info.is_dir():
                                if renamed.casefold() not in written_dirs:
                                    archive.writestr(renamed + '/', b'')
                                    written_dirs.add(renamed.casefold())
                                    used.add(renamed.casefold())
                                continue
                            total += info.file_size
                            if total > MAX_BUNDLE_BYTES:
                                raise ValueError('Bundle exceeds 1 GiB source limit')
                            name = reserve(renamed, used)
                            digest = hashlib.sha256()
                            with folder_zip.open(info) as input_stream, archive.open(name, 'w') as output:
                                for data in iter(lambda: input_stream.read(1024 * 1024), b''):
                                    output.write(data); digest.update(data)
                            checksums.append(digest.hexdigest() + '  ' + name)
                else:
                    total += source.stat().st_size
                    if total > MAX_BUNDLE_BYTES:
                        raise ValueError('Bundle exceeds 1 GiB source limit')
                    name = reserve(original_name(part, staging), used)
                    archive.write(source, name)
                    checksums.append(file_hash(source) + '  ' + name)
            archive.writestr('CONTENTS.sha256', '\n'.join(checksums) + ('\n' if checksums else ''))
        temporary.chmod(0o600)
        temporary.replace(destination)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return len(checksums)


def prepare_bundle(event, root, limit=CHAT_FILE_LIMIT):
    if event.get('transport_version') in (1, 2):
        return
    parts = event['rendered_parts']
    for index, part in enumerate(parts):
        part.setdefault('delivery_key', event['key'] + ':' + str(index))
    if 'part_receipts' not in event:
        event['part_receipts'] = {parts[i]['delivery_key']: event['message_ids'][i]
                                  for i in range(min(event.get('next_part', 0), len(event.get('message_ids', [])), len(parts)))}
    event.setdefault('part_failures', {})
    if 'exit 10' in event.get('last_error', ''):
        event['gate_blocked'] = True
    staging = Path(event.get('media_dir') or (Path(root) / 'media' / hashlib.sha256(event['key'].encode()).hexdigest()[:20]))
    attachments = [part for part in parts if part['kind'] in ('file', 'image') and part['delivery_key'] not in event['part_receipts']]
    if attachments:
        if any(part['source'].startswith(('http://', 'https://')) for part in attachments):
            raise ValueError('Remote attachment was not snapshotted')
        staging.mkdir(parents=True, mode=0o700, exist_ok=True)
        event['media_dir'] = str(staging)
        if len(attachments) == 1 and Path(attachments[0]['source']).suffix.lower() == '.zip' and not attachments[0].get('directory_archive'):
            bundle = Path(attachments[0]['source'])
            if not attachments[0].get('directory_archive') and bundle.stat().st_size > MAX_BUNDLE_BYTES:
                raise ValueError('Bundle exceeds 1 GiB source limit')
            name = original_name(attachments[0], staging)
            normalized = staging / 'bundle' / name
            normalized.parent.mkdir(mode=0o700, exist_ok=True)
            import shutil
            shutil.copyfile(bundle, normalized); normalized.chmod(0o600)
            bundle, count = normalized, 1
        else:
            bundle = staging / ('codex-results-' + hashlib.sha256(event['key'].encode()).hexdigest()[:16] + '.zip')
            count = make_bundle(attachments, bundle, staging)
        event['bundle'] = {'name': bundle.name, 'size': bundle.stat().st_size, 'sha256': file_hash(bundle), 'files': count}
        keys = {part['delivery_key'] for part in attachments}
        parts = [part for part in parts if part['delivery_key'] not in keys]
        parts.append({'kind': 'cloud' if bundle.stat().st_size > limit else 'file', 'source': str(bundle),
                      'delivery_key': event['key'] + ':bundle:1', 'label': '完整结果包'})
    event['rendered_parts'] = parts
    keys = {part['delivery_key'] for part in parts}
    event['part_failures'] = {key:value for key,value in event['part_failures'].items() if key in keys}
    event['transport_version'] = 2
