"""Verify NEXUS Firebase ID tokens, then check the Binary's active access.

Identity comes only from a signed ID token. The Binary remains the authority
for subscription/trial status and explicit session revocations.
"""
import asyncio
import base64
import hashlib
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import logging

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from fastapi import HTTPException

log = logging.getLogger("nexus.auth")

PROJECT_ID = "nexus-binary"
CERTS_URL = "https://www.googleapis.com/robot/v1/metadata/x509/securetoken@system.gserviceaccount.com"
ACCESS_URL = "https://nexus-binary-web-production.up.railway.app/web-api/access/entitlement"
FIREBASE_API_KEY = os.getenv("NEXUS_FIREBASE_API_KEY", "AIzaSyDH4y0fNtOOUaLHwIV7lhxuu2nH0Ig1ldc")
REFRESH_URL = "https://securetoken.googleapis.com/v1/token"
_certs = {}
_certs_until = 0.0
_access_cache = {}


def _part(value):
    return json.loads(base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)))


def _download_certs():
    global _certs, _certs_until
    if _certs and time.time() < _certs_until:
        return _certs
    with urllib.request.urlopen(CERTS_URL, timeout=5) as response:
        data = json.load(response)
        cache_header = response.headers.get("Cache-Control", "")
    if not isinstance(data, dict) or not data:
        raise ValueError("no Firebase public certificates")
    import re
    match = re.search(r"max-age=(\d+)", cache_header)
    _certs, _certs_until = data, time.time() + max(60, int(match.group(1)) if match else 3600)
    return _certs


def verify_id_token(token):
    """Return the signed UID and expiry; never trust browser-supplied IDs."""
    if not isinstance(token, str) or len(token) > 8192:
        raise ValueError("invalid token")
    head, body, sig = token.split(".")
    header, claims = _part(head), _part(body)
    now = int(time.time())
    if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
        raise ValueError("invalid algorithm")
    uid = claims.get("sub")
    if (claims.get("aud") != PROJECT_ID
            or claims.get("iss") != f"https://securetoken.google.com/{PROJECT_ID}"
            or not isinstance(uid, str) or not 1 <= len(uid) <= 128
            or int(claims.get("exp", 0)) <= now
            or int(claims.get("iat", 0)) > now + 60):
        raise ValueError("invalid claims")
    pem = _download_certs().get(header["kid"])
    if not pem:
        raise ValueError("unknown signing key")
    cert = x509.load_pem_x509_certificate(pem.encode())
    signature = base64.urlsafe_b64decode(sig + "=" * (-len(sig) % 4))
    cert.public_key().verify(signature, f"{head}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return uid, int(claims["exp"])


def _check_access(token, uid):
    # The existing Binary endpoint checks revocation and returns whether a
    # commercial-access decision is degraded by a stale Firestore cache.
    request = urllib.request.Request(ACCESS_URL, headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(request, timeout=15) as response:
        data = json.load(response)
    access = data.get("access") if isinstance(data, dict) else None
    return (data.get("ok") is True and isinstance(access, dict)
            and access.get("allowed") is True and access.get("degraded") is not True)


async def authenticated_uid(authorization):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Login NEXUS necessário")
    token = authorization[7:].strip()
    stage = "firebase_certificates"
    try:
        uid, expires_at = await asyncio.to_thread(verify_id_token, token)
        stage = "binary_entitlement"
        key = hashlib.sha256(token.encode()).hexdigest()
        if time.time() >= _access_cache.get(key, 0):
            if not await asyncio.to_thread(_check_access, token, uid):
                raise HTTPException(403, "Acesso NEXUS inativo")
            _access_cache[key] = min(time.time() + 60, _certs_until)
        if len(_access_cache) > 5000:
            now = time.time()
            for k, until in list(_access_cache.items()):
                if until < now:
                    _access_cache.pop(k, None)
        return uid, expires_at
    except HTTPException:
        raise
    except urllib.error.HTTPError as exc:
        log.warning("NEXUS_AUTH_HTTP_ERROR stage=%s status=%s", stage, exc.code)
        if exc.code in (401, 403):
            raise HTTPException(401, "Sessão NEXUS inválida") from exc
        raise HTTPException(503, "Verificação NEXUS indisponível") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        log.warning("NEXUS_AUTH_NETWORK_ERROR stage=%s reason_type=%s reason=%s", stage, type(reason).__name__, str(reason)[:180])
        raise HTTPException(503, "Verificação NEXUS indisponível") from exc
    except Exception as exc:
        raise HTTPException(401, "Token NEXUS inválido") from exc


def _exchange_refresh_token(refresh_token):
    if not isinstance(refresh_token, str) or not 20 <= len(refresh_token) <= 4096:
        raise ValueError("invalid Firebase refresh token")
    body = urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": refresh_token}).encode()
    request = urllib.request.Request(
        REFRESH_URL + "?" + urllib.parse.urlencode({"key": FIREBASE_API_KEY}),
        data=body, headers={"Content-Type": "application/x-www-form-urlencoded"}, method="POST")
    with urllib.request.urlopen(request, timeout=5) as response:
        data = json.load(response)
    if not isinstance(data, dict) or not all(isinstance(data.get(k), str) and data[k]
                                             for k in ("id_token", "refresh_token", "user_id")):
        raise ValueError("invalid Firebase refresh response")
    return data


async def exchange_refresh_token(refresh_token, expected_uid):
    """Exchange and validate a renewable session against Firebase and Binary."""
    try:
        data = await asyncio.to_thread(_exchange_refresh_token, refresh_token)
        uid, expiry = await authenticated_uid("Bearer " + data["id_token"])
        if uid != expected_uid or data["user_id"] != expected_uid:
            raise HTTPException(403, "Sessão NEXUS pertence a outra conta")
        return data["refresh_token"], expiry
    except HTTPException:
        raise
    except urllib.error.HTTPError as exc:
        if exc.code in (400, 401, 403):
            raise HTTPException(401, "Sessão NEXUS expirada ou revogada") from exc
        raise HTTPException(503, "Renovação NEXUS indisponível") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise HTTPException(503, "Renovação NEXUS indisponível") from exc
    except Exception as exc:
        raise HTTPException(401, "Sessão NEXUS inválida") from exc
