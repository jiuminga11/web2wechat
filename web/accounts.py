"""单管理员、受邀成员。管理员仍由原来的 auth.json 管理，成员只有独立排版权限。"""
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path

SCRYPT = dict(n=2**14, r=8, p=1)
HASHING = threading.BoundedSemaphore(2)


class Invalid(Exception):
    """只带可公开的错误原因。"""


def normalized(name):
    return unicodedata.normalize('NFKC', name).casefold()


def matches(password, record):
    with HASHING:
        value = hashlib.scrypt(password.encode(), salt=bytes.fromhex(record['salt']), **SCRYPT)
    return hmac.compare_digest(value.hex(), record['hash'])


def new_password(password):
    if not isinstance(password, str) or not 12 <= len(password) <= 128 or password.strip() != password or not password.isprintable():
        raise Invalid('密码须为 12 到 128 个字符，首尾不能有空格')
    salt = secrets.token_bytes(16)
    with HASHING:
        value = hashlib.scrypt(password.encode(), salt=salt, **SCRYPT)
    return {'salt': salt.hex(), 'hash': value.hex()}


@dataclass(frozen=True)
class Workspace:
    uid: str
    name: str
    root: Path
    session: str  # 内部随机标识；不使用登录 cookie 作上传键

    @property
    def admin(self):
        return self.uid == 'admin'


class Accounts:
    def __init__(self, conf, articles, admin):
        self.path = conf / 'users.json'
        self.admin = admin
        self.articles = articles
        self.sessions = {}
        self.change_attempts = {}
        self.lock = threading.RLock()
        self.members = self._load()

    def _load(self):
        if not self.path.exists():
            return {}
        try:
            if self.path.is_symlink() or self.path.stat().st_mode & 0o077:
                return None
            users = json.loads(self.path.read_text('utf-8'))
            if not isinstance(users, dict):
                return None
            for uid, record in users.items():
                if (not re.fullmatch('[a-f0-9]{32}', uid) or not isinstance(record['name'], str)
                        or type(record['enabled']) is not bool or not re.fullmatch('[0-9a-f]{32}', record['salt'])
                        or not re.fullmatch('[0-9a-f]{128}', record['hash'])):
                    return None
            return users
        except (OSError, ValueError, TypeError, KeyError):
            return None  # 损坏时不覆盖；管理员仍可进自己的工作区

    def _store(self, members):
        tmp = self.path.with_suffix('.new-' + secrets.token_hex(8))
        with os.fdopen(os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w', encoding='utf-8') as f:
            json.dump(members, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)
        self.members = members

    def _revoke(self, uid):
        self.sessions = {key: pair for key, pair in self.sessions.items() if pair[0].uid != uid}

    def manage(self, ctx, q):
        if not ctx.admin:
            raise Invalid('仅管理员可管理用户')
        with self.lock:
            if self.members is None:
                raise Invalid('成员配置不可用，请检查文件和权限')
            members = self.members.copy()
            action = q.get('action')
            if action == 'create':
                name = q.get('name')
                if not isinstance(name, str) or not re.fullmatch(r'[\u3400-\u9fffA-Za-z0-9_-]{3,32}', name):
                    raise Invalid('用户名限 3 到 32 个汉字、英文字母、数字、下划线或短横线')
                names = [self.admin['user'], *(v['name'] for v in members.values())]
                if any(normalized(n) == normalized(name) for n in names):
                    raise Invalid('这个用户名已被使用')
                uid = secrets.token_hex(16)
                members[uid] = {'name': name, 'enabled': True, **new_password(q.get('password'))}
            elif action in ('reset', 'disable', 'enable'):
                uid = q.get('id')
                if not isinstance(uid, str) or uid not in members:
                    raise Invalid('找不到该成员')
                change = new_password(q.get('password')) if action == 'reset' else {'enabled': action == 'enable'}
                members[uid] = {**members[uid], **change}
            elif action != 'list':
                raise Invalid('不支持的管理操作')
            if action != 'list':
                self._store(members)
                self._revoke(uid)
            return {'users': [{'id': k, 'name': v['name'], 'enabled': v['enabled']} for k, v in members.items()]}

    def change(self, ctx, q):
        old = q.get('old')
        with self.lock:
            entry = (self.members or {}).get(ctx.uid)
            now = time.monotonic()
            attempts = [t for t in self.change_attempts.get(ctx.uid, []) if now-t < 600]
            if len(attempts) >= 10:
                raise Invalid('密码尝试次数过多，请 10 分钟后再试')
            self.change_attempts[ctx.uid] = attempts + [now]
        if not entry or not entry['enabled'] or not isinstance(old, str) or not matches(old, entry):
            raise Invalid('当前密码不正确')
        if old == q.get('password'):
            raise Invalid('新密码不能和当前密码相同')
        update = new_password(q.get('password'))
        with self.lock:
            if self.members.get(ctx.uid) is not entry or not any(c == ctx and until > time.monotonic() for c, until in self.sessions.values()):
                raise Invalid('登录已失效，请重新登录')
            self._store({**self.members, ctx.uid: {**entry, **update}})
            self._revoke(ctx.uid)
            self.change_attempts.pop(ctx.uid, None)
            return {'ok': True}

    def login(self, name, password, lifetime):
        with self.lock:
            # 同名时绝不能让成员凭据取得管理员身份。
            if normalized(name) == normalized(self.admin['user']):
                uid, record = 'admin', self.admin
            else:
                uid, record = next(((k, v) for k, v in (self.members or {}).items()
                                    if normalized(v['name']) == normalized(name)), (None, self.admin))
        if not matches(password, record) or not uid:
            return None
        with self.lock:
            if uid == 'admin':
                if name != self.admin['user']:
                    return None
                root = self.articles
            else:
                if record is not self.members.get(uid) or not record['enabled']:
                    return None
                name = record['name']
                root = self.articles.parent / 'user-articles' / uid
                if root.parent.is_symlink() or root.is_symlink():
                    raise Invalid('工作区不可用')
                root.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                root.mkdir(mode=0o700, exist_ok=True)
            now = time.monotonic()
            self.sessions = {k:v for k,v in self.sessions.items() if v[1] > now}
            mine = [k for k, v in self.sessions.items() if v[0].uid == uid]
            for key in mine[:-15]:
                self.sessions.pop(key)
            token = secrets.token_hex(32)
            self.sessions[token] = (Workspace(uid, name, root, secrets.token_hex(16)), now + lifetime)
            return token

    def resolve(self, token, *, logout=False):
        with self.lock:
            ctx, expiry = self.sessions.get(token, (None, 0))
            if not ctx or expiry <= time.monotonic() or logout:
                self.sessions.pop(token, None)
                return None
            return ctx
