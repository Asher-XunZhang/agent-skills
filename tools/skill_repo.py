#!/usr/bin/env python3
"""Offline catalog, privacy, platform, manifest and release checks (Python 3.9+)."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import zipfile

import yaml

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {'.git', '.venv', 'venv', '__pycache__', 'node_modules', 'dist', 'coverage'}
FORBIDDEN_FILES = {'settings.json', 'state.json', 'credentials.json', 'seed.json', 'auth.json'}
PLATFORMS = {'windows', 'macos', 'linux'}
VERIFICATION = {'live-tested', 'offline-only', 'historical-only', 'not-tested', 'unsupported'}
NAME = re.compile(r'^[a-z0-9]+(?:-[a-z0-9]+)*$')
VERSION = re.compile(r'^\d+\.\d+\.\d+(?:-[a-z0-9.-]+)?$')
PATTERNS = {
    'personal-home-path': re.compile(r'/(?:Users|home)/[A-Za-z0-9._-]+(?:/|\b)'),
    'windows-home-path': re.compile(r'\b[A-Za-z]:[\\/]+Users[\\/]+[A-Za-z0-9._-]+'),
    'macos-private-temp-path': re.compile(r'/(?:private/)?var/folders/[A-Za-z0-9_-]+/'),
    'private-network-address': re.compile(r'(?<![\d.])(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})(?![\d.])'),
    'private-service-url': re.compile(r'https?://[A-Za-z0-9.-]+\.(?:internal|intranet|corp)(?=[:/\s]|$)'),
    'real-feishu-id': re.compile(r'\b(?:ou|oc|cli)_[0-9a-fA-F]{12,}\b'),
    'credential-token': re.compile(r'\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}|AKIA[A-Z0-9]{16})\b'),
    'private-key': re.compile(r'-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----'),
    'secret-value': re.compile(r'''(?i)\b(?:app_secret|appSecret|client_secret|access_token|refresh_token|tenant_access_token)\b["']?\s*[:=]\s*["'][A-Za-z0-9_-]{24,}["']'''),
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def safe_relative(value):
    path = PurePosixPath(value)
    if not value or path.is_absolute() or '..' in path.parts or '\\' in value or ':' in value:
        raise ValueError('Unsafe relative path')
    return path


def private_findings(data):
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError:
        return []  # Binary assets still require human review.
    return [(name, text.count('\n', 0, match.start()) + 1)
            for name, pattern in PATTERNS.items() for match in pattern.finditer(text)]


def source_files(folder):
    for path in sorted(folder.rglob('*')):
        if any(part in SKIP_DIRS for part in path.relative_to(folder).parts):
            continue
        if path.is_symlink():
            raise ValueError('Symlinks cannot be published: ' + path.relative_to(folder).as_posix())
        if path.is_file():
            yield path


def platform_errors(platforms):
    errors, found = [], set()
    if not isinstance(platforms, list):
        return ['platforms must be a list']
    for platform in platforms:
        if not isinstance(platform, dict):
            errors.append('platform must be an object')
            continue
        name = platform.get('id')
        if name not in PLATFORMS or name in found:
            errors.append('unknown or duplicate platform')
        found.add(name)
        if not isinstance(platform.get('compatible'), bool):
            errors.append('compatible must be boolean')
        if platform.get('verification') not in VERIFICATION or not str(platform.get('notes', '')).strip():
            errors.append('verification status and notes are required')
        if (platform.get('verification') == 'unsupported') != (platform.get('compatible') is False):
            errors.append('unsupported and compatible=false must agree')
    if found != PLATFORMS:
        errors.append('Windows, macOS and Linux must all be declared')
    return errors


def catalog():
    document = json.loads((ROOT / 'catalog.json').read_text(encoding='utf-8'))
    if document.get('schema_version') != 1 or not isinstance(document.get('skills'), list):
        raise ValueError('Invalid catalog schema')
    entries = document['skills']
    if len({e['name'] for e in entries}) != len(entries):
        raise ValueError('Duplicate skill name')
    return document, entries


def manifest(folder):
    rows = {}
    for line in (folder / 'MANIFEST.sha256').read_text(encoding='utf-8').splitlines():
        checksum, name = line.split('  ', 1)
        safe_relative(name)
        if not re.fullmatch('[a-f0-9]{64}', checksum) or name in rows or name == 'MANIFEST.sha256':
            raise ValueError('Invalid or duplicate manifest entry')
        rows[name] = checksum
    expected = {p.relative_to(folder).as_posix() for p in source_files(folder)} - {'MANIFEST.sha256'}
    if set(rows) != expected:
        raise ValueError('Manifest file set differs; inspect files before refreshing manifest')
    for name, checksum in rows.items():
        if digest((folder / name).read_bytes()) != checksum:
            raise ValueError('Manifest hash differs: ' + name)
    return rows


def validate(entries):
    errors = []
    # Ignored local build/dependency directories are not scanned. Reject them
    # if force-added to Git so they cannot bypass the publication gate in CI.
    if (ROOT / '.git').exists():
        tracked = subprocess.check_output(['git', 'ls-files', '-z'], cwd=ROOT).decode('utf-8').split('\0')
        errors.extend(name + ': generated/private directory cannot be published' for name in tracked
                      if name and any(part in SKIP_DIRS for part in PurePosixPath(name).parts))
    declared = {entry['name'] for entry in entries}
    actual = {p.name for p in (ROOT / 'skills').iterdir() if p.is_dir()}
    if declared != actual:
        errors.append('catalog and skills directory differ')
    for path in source_files(ROOT):
        relative = path.relative_to(ROOT).as_posix()
        if path.name in FORBIDDEN_FILES or (path.name.startswith('.env') and path.name != '.env.example') or path.suffix in {'.log', '.db', '.sqlite', '.pem', '.key'}:
            errors.append(relative + ': runtime/private file cannot be published')
        for reason, line in private_findings(path.read_bytes()):
            # Report file/line/category, never echo the potentially secret value.
            errors.append('{}:{}: {}'.format(relative, line, reason))
    for entry in entries:
        name = entry['name']
        try:
            if not NAME.fullmatch(name) or len(name) > 64 or not VERSION.fullmatch(entry['version']):
                raise ValueError('Invalid name or version')
            if entry['path'] != 'skills/' + name:
                raise ValueError('Skill path must be skills/<name>')
            folder = ROOT / entry['path']
            content = (folder / 'SKILL.md').read_text(encoding='utf-8')
            front = re.match(r'^---\n(.*?)\n---(?:\n|$)', content, re.S)
            metadata = yaml.safe_load(front.group(1)) if front else None
            if not isinstance(metadata, dict) or metadata.get('name') != name or not isinstance(metadata.get('description'), str) or not metadata['description'].strip():
                raise ValueError('Invalid SKILL.md frontmatter')
            issues = platform_errors(entry.get('platforms'))
            if issues:
                raise ValueError('; '.join(issues))
            for field in ('title', 'summary', 'category', 'license'):
                if not isinstance(entry.get(field), str) or not entry[field].strip():
                    raise ValueError(field + ' is required')
            for field in ('agents', 'requirements', 'tags'):
                if not isinstance(entry.get(field), list) or not entry[field] or not all(isinstance(v, str) and v.strip() for v in entry[field]):
                    raise ValueError(field + ' must be a nonempty string list')
            for field in ('documentation', 'validation_document'):
                safe_relative(entry[field])
                if not (ROOT / entry[field]).is_file() or not entry[field].startswith(entry['path'] + '/'):
                    raise ValueError(field + ' must refer to a file within the skill')
            if entry.get('builder'):
                safe_relative(entry['builder'])
                if not (folder / entry['builder']).is_file():
                    raise ValueError('Missing builder')
            tests = entry.get('test_command')
            if not isinstance(tests, list) or not all(isinstance(v, str) for v in tests):
                raise ValueError('test_command must be a list, possibly empty')
            package = folder / 'package.json'
            if package.exists() and json.loads(package.read_text(encoding='utf-8')).get('version') != entry['version']:
                raise ValueError('package.json version differs')
            artifact = entry['artifact']
            if Path(artifact['filename']).name != artifact['filename'] or not artifact['filename'].endswith('.zip'):
                raise ValueError('Invalid artifact filename')
            if not re.fullmatch('[a-f0-9]{64}', artifact['sha256']):
                raise ValueError('Artifact SHA-256 is required')
            manifest(folder)
        except (KeyError, TypeError, ValueError, OSError, yaml.YAMLError) as error:
            errors.append(name + ': ' + str(error))
    if errors:
        raise ValueError('\n'.join(errors))
    print('Validated {} skill(s): metadata, all platform declarations, source privacy scan and manifests'.format(len(entries)))


def choose(entries, name):
    try:
        return next(entry for entry in entries if entry['name'] == name)
    except StopIteration:
        raise ValueError('Unknown skill: ' + name)


def generic_build(entry, output):
    folder = ROOT / entry['path']
    files = list(manifest(folder)) + ['MANIFEST.sha256']
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name in sorted(files):
            data = (folder / name).read_bytes()
            info = zipfile.ZipInfo(entry['name'] + '/' + name, (2026, 1, 1, 0, 0, 0))
            info.create_system = 3
            mode = 0o755 if (folder / name).stat().st_mode & 0o111 else 0o644
            info.external_attr = (stat.S_IFREG | mode) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, data)


def verify_archive(entry, output):
    folder = ROOT / entry['path']
    files = manifest(folder)
    with zipfile.ZipFile(output) as archive:
        names = archive.namelist()
        expected = {entry['name'] + '/' + name for name in list(files) + ['MANIFEST.sha256']}
        if set(names) != expected or len(names) != len(expected) or archive.testzip():
            raise ValueError('Archive file set or integrity differs')
        for name in names:
            safe_relative(name)
            data = archive.read(name)
            if data != (folder / name[len(entry['name']) + 1:]).read_bytes():
                raise ValueError('Archive bytes differ from reviewed source')
            if private_findings(data):
                raise ValueError('Sensitive content detected in archive: ' + name)


def build(entry, record=False):
    folder = ROOT / entry['path']
    output = ROOT / 'dist' / entry['artifact']['filename']
    output.parent.mkdir(exist_ok=True)
    if entry.get('builder'):
        subprocess.run([sys.executable, '-B', str(folder / entry['builder']), str(output)], cwd=folder, check=True)
    else:
        generic_build(entry, output)
    verify_archive(entry, output)
    checksum = digest(output.read_bytes())
    if record:
        document, entries = catalog()
        choose(entries, entry['name'])['artifact']['sha256'] = checksum
        (ROOT / 'catalog.json').write_text(json.dumps(document, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    elif checksum != entry['artifact']['sha256']:
        raise ValueError('Artifact differs from catalog; do not replace an already released version')
    output.with_suffix('.zip.sha256').write_text(checksum + '  ' + output.name + '\n', encoding='utf-8')
    print('Verified archive: ' + output.name + ' SHA256 ' + checksum)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    for command in ('list', 'validate', 'test'):
        commands.add_parser(command)
    p = commands.add_parser('build'); p.add_argument('name'); p.add_argument('--record-hash', action='store_true')
    p = commands.add_parser('manifest'); p.add_argument('name')
    args = parser.parse_args()
    document, entries = catalog()
    if args.command == 'manifest':
        name = args.name
        if not NAME.fullmatch(name):
            raise ValueError('Invalid skill name')
        folder = ROOT / 'skills' / name
        if not (folder / 'SKILL.md').is_file():
            raise ValueError('Missing skill')
        rows = [digest(p.read_bytes()) + '  ' + p.relative_to(folder).as_posix()
                for p in source_files(folder) if p.name != 'MANIFEST.sha256']
        (folder / 'MANIFEST.sha256').write_text('\n'.join(rows) + '\n', encoding='utf-8')
        print('Manifest refreshed; review the file set before publishing')
    elif args.command == 'list':
        for entry in entries:
            print('{}\t{}\t{}'.format(entry['name'], entry['version'], entry['summary']))
    elif args.command == 'test':
        validate(entries)
        subprocess.run([sys.executable, '-B', '-m', 'unittest', 'discover', '-s', 'tools', '-p', 'test_*.py'], cwd=ROOT, check=True)
        for entry in entries:
            command = [part.replace('{python}', sys.executable) for part in entry['test_command']]
            if command:
                subprocess.run(command, cwd=ROOT / entry['path'], check=True)
            else:
                print(entry['name'] + ': no automated test command; see validation document')
    elif args.command == 'build':
        # A new version can record its hash after source/platform checks. The
        # temporary placeholder is never written unless the caller chose record.
        if args.record_hash:
            entry = choose(entries, args.name)
            entry['artifact']['sha256'] = '0' * 64
        validate(entries)
        build(choose(entries, args.name), args.record_hash)
    else:
        validate(entries)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print('Validation failed: ' + str(error), file=sys.stderr)
        sys.exit(1)
