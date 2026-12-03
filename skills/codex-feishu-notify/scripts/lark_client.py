"""Shared CLI transport; credentials remain owned by the official CLI."""
import json
import os
import re
import subprocess
from platform_support import hidden_process


class DeliveryError(RuntimeError):
    def __init__(self, message, blocked=False, uncertain=False):
        super().__init__(message)
        self.blocked = blocked
        self.uncertain = uncertain


def environment(settings):
    env = os.environ.copy()
    if settings.get('proxy'):
        for name in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            env[name] = settings['proxy']
        env['NO_PROXY'] = 'localhost,127.0.0.1,::1'
    env['LARKSUITE_CLI_NO_UPDATE_NOTIFIER'] = '1'
    env['LARKSUITE_CLI_NO_SKILLS_NOTIFIER'] = '1'
    return env


def command(settings):
    result = [settings['lark_cli']]
    if settings.get('profile'):
        result += ['--profile', settings['profile']]
    return result


def redact(text):
    return re.sub(r'(?i)(bearer\s+|(?:access_token|app_secret|refresh_token)["\s:=]+)[^\s,"}]+',
                  r'\1[REDACTED]', str(text))[:400]


def run_cli(settings, args, payload=None, cwd=None, timeout=90, auth_status=False):
    process = subprocess.run(command(settings) + args, input=payload, cwd=cwd,
                             env=environment(settings), text=True, encoding='utf-8',
                             capture_output=True, timeout=timeout, **hidden_process())
    response = None
    for output in (process.stdout, process.stderr):
        try:
            candidate = json.loads(output)
            if isinstance(candidate, dict):
                response = candidate
                break
        except ValueError:
            pass
    if response is None:
        raise DeliveryError('lark-cli exit {}: {}'.format(process.returncode, redact(process.stderr or process.stdout)),
                            blocked=process.returncode == 10, uncertain=process.returncode != 10)
    if auth_status and not process.returncode and response.get('identities'):
        return response
    if process.returncode or response.get('ok') is not True:
        error = response.get('error') or {}
        rejected = error.get('type') in ('authorization', 'validation', 'permission', 'risk', 'confirmation_required')
        raise DeliveryError('lark-cli exit {}: {} {}'.format(process.returncode, error.get('type', ''),
                                                            redact(error.get('message', ''))), blocked=process.returncode == 10,
                            uncertain=not rejected and process.returncode != 10)
    return response.get('data', response)
