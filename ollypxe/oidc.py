"""OpenID Connect single sign-on: authorization code flow with PKCE and RS256 ID-token validation.

Configuration is environment driven (see README). Only the standard library is used; outbound HTTP goes through
the guarded opener in tasks.py so private/loopback targets stay blocked unless OLLY_PXE_FETCH_ALLOW_PRIVATE is set.
"""
import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import ollypxe.tasks as tasks

LOG = logging.getLogger('olly-pxe')

PENDING_TTL = 600
CACHE_TTL = 3600
HTTP_TIMEOUT = 10
MAX_RESPONSE = 1024 * 1024
_SHA256_DIGEST_INFO = bytes.fromhex('3031300d060960864801650304020105000420')

_LOCK = threading.Lock()
_PENDING = {}
_DISCOVERY = {}
_JWKS = {}

class OIDCError(ValueError):
    """A failed OIDC exchange or validation; the message is safe to log but not to show to the user."""

def issuer():
    return os.getenv('OLLY_PXE_OIDC_ISSUER', '').strip().rstrip('/')

def client_id():
    return os.getenv('OLLY_PXE_OIDC_CLIENT_ID', '').strip()

def client_secret():
    return os.getenv('OLLY_PXE_OIDC_CLIENT_SECRET', '')

def scopes():
    value = os.getenv('OLLY_PXE_OIDC_SCOPES', 'openid profile email').strip()
    return value or 'openid profile email'

def admin_group():
    return os.getenv('OLLY_PXE_OIDC_ADMIN_GROUP', '').strip()

def configured():
    return bool(issuer() and client_id())

def clear_caches():
    """Drop cached discovery documents, JWKS and pending login state (used by tests)."""
    with _LOCK:
        _PENDING.clear()
        _DISCOVERY.clear()
        _JWKS.clear()

def _b64url(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode('ascii')

def _unb64url(text):
    if not isinstance(text, str):
        raise OIDCError('Malformed base64url')
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))

def _require_https(url):
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme == 'https':
        return
    if parsed.scheme == 'http' and tasks.ALLOW_PRIVATE_FETCH:
        return
    raise OIDCError('OIDC endpoints must use https')

def _opener():
    return urllib.request.build_opener(tasks._GuardedHTTPHandler, tasks._GuardedHTTPSHandler, tasks._SafeRedirect)

def _fetch(url, data=None, headers=None):
    _require_https(url)
    request = urllib.request.Request(url, data=data, headers={'User-Agent': 'olly-pxe', **(headers or {})})
    try:
        with _opener().open(request, timeout=HTTP_TIMEOUT) as response:  # noqa: S310  # nosec B310  (scheme checked by _require_https)
            body = response.read(MAX_RESPONSE + 1)
    except (OSError, urllib.error.URLError, ValueError) as exc:
        raise OIDCError(f'OIDC request failed: {exc}') from None
    if len(body) > MAX_RESPONSE:
        raise OIDCError('OIDC response too large')
    return body

def _get_json(url):
    body = _fetch(url, headers={'Accept': 'application/json'})
    try:
        return json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise OIDCError('Invalid JSON from OIDC provider') from None

def _cached(store, key, loader):
    now = time.monotonic()
    with _LOCK:
        item = store.get(key)
        if item and item[0] > now:
            return item[1]
    value = loader()
    with _LOCK:
        store[key] = (now + CACHE_TTL, value)
    return value

def discovery():
    base = issuer()
    if not base:
        raise OIDCError('OIDC is not configured')
    def load():
        doc = _get_json(base + '/.well-known/openid-configuration')
        if not isinstance(doc, dict):
            raise OIDCError('Invalid discovery document')
        for field in ('authorization_endpoint', 'token_endpoint', 'jwks_uri'):
            if not isinstance(doc.get(field), str) or not doc[field]:
                raise OIDCError('Discovery document is missing ' + field)
        if doc.get('issuer') and doc['issuer'].rstrip('/') != base:
            raise OIDCError('Discovery issuer does not match OLLY_PXE_OIDC_ISSUER')
        return doc
    return _cached(_DISCOVERY, base, load)

def jwks(jwks_uri):
    def load():
        doc = _get_json(jwks_uri)
        keys = doc.get('keys') if isinstance(doc, dict) else None
        if not isinstance(keys, list) or not keys:
            raise OIDCError('No signing keys found')
        return keys
    return _cached(_JWKS, jwks_uri, load)

def authorization_url(redirect_uri, client_ip):
    """Start a login: returns (authorization_url, state). State is kept server-side, bound to this client IP."""
    doc = discovery()
    _require_https(doc['authorization_endpoint'])
    state = secrets.token_urlsafe(24)
    nonce = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(48)
    challenge = _b64url(hashlib.sha256(verifier.encode('ascii')).digest())
    now = time.monotonic()
    with _LOCK:
        for key in [k for k, v in _PENDING.items() if v['expires'] <= now]:
            _PENDING.pop(key, None)
        _PENDING[state] = {
            'nonce': nonce, 'verifier': verifier, 'redirect_uri': redirect_uri, 'ip': client_ip, 'expires': now + PENDING_TTL,
        }
    params = {
        'response_type': 'code',
        'client_id': client_id(),
        'redirect_uri': redirect_uri,
        'scope': scopes(),
        'state': state,
        'nonce': nonce,
        'code_challenge': challenge,
        'code_challenge_method': 'S256',
    }
    separator = '&' if '?' in doc['authorization_endpoint'] else '?'
    return doc['authorization_endpoint'] + separator + urllib.parse.urlencode(params), state

def consume_state(state, client_ip):
    """Validate and consume a pending state exactly once. Returns the pending entry or None."""
    if not state or not isinstance(state, str):
        return None
    now = time.monotonic()
    with _LOCK:
        entry = _PENDING.pop(state, None)
        if not entry:
            return None
    if entry['expires'] <= now:
        return None
    if not hmac.compare_digest(str(entry['ip']).encode(), str(client_ip).encode()):
        return None
    return entry

def _verify_rs256(signing_input, signature, n, e):
    size = (n.bit_length() + 7) // 8
    if size < 256 or len(signature) != size:
        return False
    value = int.from_bytes(signature, 'big')
    if value >= n:
        return False
    encoded = pow(value, e, n).to_bytes(size, 'big')
    digest = hashlib.sha256(signing_input).digest()
    tail = _SHA256_DIGEST_INFO + digest
    if size < len(tail) + 11:
        return False
    expected = b'\x00\x01' + b'\xff' * (size - len(tail) - 3) + b'\x00' + tail
    return hmac.compare_digest(encoded, expected)

def verify_id_token(token, expected_nonce, issuer_url=None, audience=None):
    """Validate an RS256 ID token and return its claims. Raises OIDCError on any failure."""
    if not isinstance(token, str) or token.count('.') != 2:
        raise OIDCError('Malformed ID token')
    encoded_header, encoded_claims, encoded_signature = token.split('.')
    try:
        header = json.loads(_unb64url(encoded_header))
        claims = json.loads(_unb64url(encoded_claims))
        signature = _unb64url(encoded_signature)
    except (ValueError, UnicodeDecodeError, OIDCError):
        raise OIDCError('Malformed ID token') from None
    if not isinstance(header, dict) or not isinstance(claims, dict):
        raise OIDCError('Malformed ID token')
    if header.get('alg') != 'RS256':
        raise OIDCError('Unsupported ID token algorithm')
    doc = discovery()
    keys = jwks(doc['jwks_uri'])
    signing_input = (encoded_header + '.' + encoded_claims).encode('ascii')
    kid = header.get('kid')
    candidates = [k for k in keys if isinstance(k, dict) and k.get('kty') == 'RSA']
    if kid is not None:
        candidates = [k for k in candidates if k.get('kid') == kid]
    verified = False
    for key in candidates:
        try:
            n = int.from_bytes(_unb64url(key['n']), 'big')
            e = int.from_bytes(_unb64url(key['e']), 'big')
        except (KeyError, ValueError, OIDCError):
            continue
        if _verify_rs256(signing_input, signature, n, e):
            verified = True
            break
    if not verified:
        raise OIDCError('ID token signature verification failed')
    expected_issuer = (issuer_url if issuer_url is not None else issuer()).rstrip('/')
    if str(claims.get('iss', '')).rstrip('/') != expected_issuer:
        raise OIDCError('ID token issuer mismatch')
    expected_audience = audience if audience is not None else client_id()
    aud = claims.get('aud')
    if isinstance(aud, str):
        audiences = [aud]
    elif isinstance(aud, list):
        audiences = aud
    else:
        audiences = []
    if expected_audience not in audiences:
        raise OIDCError('ID token audience mismatch')
    if len(audiences) > 1 and 'azp' in claims and claims.get('azp') != expected_audience:
        raise OIDCError('ID token authorized party mismatch')
    now = time.time()
    try:
        exp = float(claims['exp'])
    except (KeyError, TypeError, ValueError):
        raise OIDCError('ID token has no expiry') from None
    if now >= exp + 60:
        raise OIDCError('ID token has expired')
    if 'nbf' in claims:
        try:
            if now < float(claims['nbf']) - 60:
                raise OIDCError('ID token is not valid yet')
        except (TypeError, ValueError):
            raise OIDCError('ID token has an invalid nbf claim') from None
    nonce = claims.get('nonce')
    if not isinstance(nonce, str) or not expected_nonce or not hmac.compare_digest(nonce.encode(), str(expected_nonce).encode()):
        raise OIDCError('ID token nonce mismatch')
    if not isinstance(claims.get('sub'), str) or not claims['sub']:
        raise OIDCError('ID token has no subject')
    return claims

def exchange_code(code, redirect_uri, verifier):
    """Exchange an authorization code for tokens and return the raw ID token string."""
    if not code:
        raise OIDCError('Missing authorization code')
    doc = discovery()
    _require_https(doc['token_endpoint'])
    credentials = urllib.parse.quote(client_id(), safe='') + ':' + urllib.parse.quote(client_secret(), safe='')
    form = urllib.parse.urlencode({
        'grant_type': 'authorization_code',
        'code': code,
        'redirect_uri': redirect_uri,
        'code_verifier': verifier,
    }).encode('ascii')
    body = _fetch(doc['token_endpoint'], data=form, headers={
        'Accept': 'application/json',
        'Content-Type': 'application/x-www-form-urlencoded',
        'Authorization': 'Basic ' + base64.b64encode(credentials.encode('utf-8')).decode('ascii'),
    })
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise OIDCError('Invalid token response') from None
    if not isinstance(payload, dict) or not isinstance(payload.get('id_token'), str):
        error = payload.get('error') if isinstance(payload, dict) else None
        raise OIDCError(f'Token exchange failed: {error or "no id_token"}')
    return payload['id_token']

def claims_to_username(claims):
    """Derive a valid local username candidate from standard OIDC claims."""
    base = ''
    for field in ('preferred_username', 'email', 'name'):
        value = claims.get(field)
        if isinstance(value, str) and value.strip():
            base = value.strip()
            if field == 'email':
                base = base.split('@', 1)[0]
            break
    if not base:
        return 'oidc-' + hashlib.sha256(str(claims.get('sub', '')).encode()).hexdigest()[:12]
    return base

def role_for_claims(claims):
    group = admin_group()
    if not group:
        return 'user'
    groups = claims.get('groups')
    if isinstance(groups, str):
        groups = groups.split()
    if isinstance(groups, list) and group in groups:
        return 'admin'
    return 'user'
