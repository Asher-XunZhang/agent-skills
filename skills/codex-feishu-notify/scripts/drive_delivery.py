"""Durable Drive upload receipts, private access and a single download card."""
from pathlib import Path
import html
import subprocess
from urllib.parse import urlsplit

from lark_client import DeliveryError, run_cli


def current_user(settings):
    status = run_cli(settings, ['auth', 'status', '--json'], auth_status=True)
    user = status.get('identities', {}).get('user', {})
    if not user.get('openId'):
        raise DeliveryError('云盘上传需要用户身份授权，请按 Skill 的云盘配置说明完成授权。', blocked=True)
    return user['openId']


def download_card(event, receipt):
    bundle = event['bundle']
    return {'schema': '2.0', 'config': {'width_mode': 'default'},
            'header': {'title': {'tag': 'plain_text', 'content': '完整结果包 · ' + (event.get('title') or 'Codex')[:100]}, 'template': 'blue'},
            'body': {'elements': [
                {'tag': 'markdown', 'content': '**{}**\n\n大小：{:.1f} MiB\n\n所有附件已合并为一个 ZIP；打开后下载，无需合并分卷。'.format(html.escape(bundle['name']), bundle['size'] / (1024 * 1024))},
                {'tag': 'button', 'text': {'tag': 'plain_text', 'content': '打开并下载完整 ZIP'},
                 'type': 'primary_filled', 'width': 'fill',
                 'behaviors': [{'type': 'open_url', 'default_url': receipt['url']}]}
            ]}}


def find_url(value, token=None):
    if isinstance(value, dict):
        for key in ('url', 'canonical_url', 'file_url', 'web_url'):
            url = value.get(key)
            if isinstance(url, str) and url.startswith('https://'):
                parsed = urlsplit(url)
                if token and token not in parsed.path.split('/'):
                    continue
                if not parsed.username and not parsed.password and parsed.hostname and any(
                        parsed.hostname == host or parsed.hostname.endswith('.' + host)
                        for host in ('feishu.cn', 'larksuite.com', 'larkoffice.com')):
                    return url
        for child in value.values():
            found = find_url(child, token)
            if found:
                return found
    return None


def prepare_cloud(settings, event, part, save):
    key = part['delivery_key']
    receipt = event.setdefault('cloud_uploads', {}).setdefault(key, {})
    if not receipt.get('file_token'):
        if receipt.get('uploading') or receipt.get('uncertain'):
            raise DeliveryError('云盘上传结果不明，已保留现场；请核对目标目录后补录回执，不能盲目重复上传或改发分卷。', blocked=True)
        owner = current_user(settings)
        own_chat = settings.get('recipient_type', 'user') == 'user' and settings.get('recipient_id') == owner
        if not own_chat and not (settings.get('drive_folder_token') and settings.get('drive_shared_folder')):
            raise DeliveryError('向群或其他人通知需配置接收人可读的云盘文件夹，并明确确认该目录已共享；不会自动公开权限。', blocked=True)
        source = Path(part['source']).resolve()
        args = ['drive', '+upload', '--as', 'user', '--file', source.name, '--name', source.name]
        if settings.get('drive_folder_token'):
            args += ['--folder-token', settings['drive_folder_token']]
        receipt.update(uploading=True, sha256=event['bundle']['sha256'], size=event['bundle']['size'])
        save()
        try:
            result = run_cli(settings, args, cwd=str(source.parent), timeout=settings.get('drive_upload_timeout', 600))
        except subprocess.TimeoutExpired as error:
            receipt['uncertain'] = True
            save()
            raise DeliveryError('云盘上传超时，服务端结果待核对；已停止自动重传。', blocked=True) from error
        except DeliveryError as error:
            if error.uncertain:
                receipt['uncertain'] = True
                save()
                raise DeliveryError('云盘上传返回结果不明，已保留现场并停止自动重传。', blocked=True) from error
            receipt['uploading'] = False
            save()
            raise
        except OSError:
            receipt['uploading'] = False
            save()
            raise
        token = result.get('file_token')
        if not token:
            receipt['uncertain'] = True
            save()
            raise DeliveryError('云盘上传未返回 file_token，结果待核对。', blocked=True)
        receipt.update(file_token=token, uploading=False, identity='user', owner_open_id=owner)
        if find_url(result, token):
            receipt['url'] = find_url(result, token)
        save()  # A later card retry must never repeat this upload.
    if not receipt.get('url'):
        result = run_cli(settings, ['drive', '+inspect', '--as', 'user', '--url', receipt['file_token'], '--type', 'file'])
        url = find_url(result, receipt['file_token'])
        if not url:
            raise DeliveryError('云盘文件已上传，但尚未取得可用下载链接；已保留文件回执。')
        receipt['url'] = url
        save()
    return {'kind': 'interactive', 'content': download_card(event, receipt)}
