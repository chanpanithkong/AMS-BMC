"""Attachment security (magic-byte verification) & MinIO/S3 SigV4 storage service (`NFR-SEC-010`, `SEC-004`, `SEC-005`)."""

from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import httpx

from app.core.config import get_settings
from app.core.exceptions import AppError

MAX_UPLOAD_BYTES = 20 * 1024 * 1024  # 20 MB

ALLOWED_CONTENT_TYPES: dict[str, str] = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".pdf": "application/pdf",
}

EICAR_SIGNATURE = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"


def matches_magic_bytes(ext: str, data: bytes) -> bool:
    """Verify binary header matches file extension (`SEC-004`, `NFR-SEC-010`, `TC-038`)."""
    ext = ext.lower()
    if EICAR_SIGNATURE in data:
        return False
    if ext in {".jpg", ".jpeg"}:
        return len(data) >= 3 and data[:3] == b"\xff\xd8\xff"
    if ext == ".png":
        return len(data) >= 8 and data[:8] == b"\x89PNG\r\n\x1a\n"
    if ext == ".webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if ext == ".pdf":
        return len(data) >= 5 and data[:5] == b"%PDF-"
    return False


def validate_attachment_upload(file_name: str, data: bytes) -> tuple[str, str]:
    """Validate file size, extension allow-list, malware test pattern, and binary magic bytes."""
    if not file_name or "." not in file_name:
        raise AppError(400, "ERR_INVALID_FILE_SIGNATURE", "Attachment must have a valid file extension (.jpg, .png, .webp, .pdf).")
    if len(data) == 0:
        raise AppError(400, "ERR_INVALID_FILE_SIGNATURE", "Uploaded file is empty.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise AppError(422, "VALIDATION_ERROR", "Uploaded file exceeds maximum allowed size of 20 MB.")

    ext = "." + file_name.rsplit(".", 1)[-1].lower()
    if ext not in ALLOWED_CONTENT_TYPES:
        raise AppError(
            400,
            "ERR_INVALID_FILE_SIGNATURE",
            f"Unsupported attachment extension '{ext}'. Allowed: .jpg, .png, .webp, .pdf.",
        )
    if not matches_magic_bytes(ext, data):
        raise AppError(
            400,
            "ERR_INVALID_FILE_SIGNATURE",
            f"File binary signature does not match extension '{ext}'.",
        )
    sha256_hex = hashlib.sha256(data).hexdigest()
    return ALLOWED_CONTENT_TYPES[ext], sha256_hex


def _sign(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _signing_key(secret_key: str, datestamp: str, region: str, service: str = "s3") -> bytes:
    k_date = _sign(("AWS4" + secret_key).encode("utf-8"), datestamp)
    k_region = _sign(k_date, region)
    k_service = _sign(k_region, service)
    return _sign(k_service, "aws4_request")


def generate_presigned_url(object_key: str, expires_seconds: int | None = None) -> dict:
    """Generate a 15-minute (`expires_seconds=900`) AWS SigV4 query-signed URL (`SEC-005`)."""
    settings = get_settings()
    expires = expires_seconds or settings.PRESIGNED_EXPIRES_SECONDS
    scheme = "https" if settings.MINIO_SECURE else "http"
    host = settings.MINIO_PUBLIC_ENDPOINT
    bucket = settings.MINIO_BUCKET
    region = settings.MINIO_REGION

    now = datetime.now(timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    datestamp = now.strftime("%Y%m%d")
    credential_scope = f"{datestamp}/{region}/s3/aws4_request"
    credential = f"{settings.MINIO_ACCESS_KEY}/{credential_scope}"

    canonical_uri = f"/{quote(bucket, safe='')}/{quote(object_key, safe='/')}"
    query_params = {
        "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
        "X-Amz-Credential": credential,
        "X-Amz-Date": amz_date,
        "X-Amz-Expires": str(expires),
        "X-Amz-SignedHeaders": "host",
    }
    canonical_qs = "&".join(f"{quote(k, safe='')}={quote(v, safe='')}" for k, v in sorted(query_params.items()))
    canonical_headers = f"host:{host}\n"
    canonical_request = "\n".join(
        [
            "GET",
            canonical_uri,
            canonical_qs,
            canonical_headers,
            "host",
            "UNSIGNED-PAYLOAD",
        ]
    )
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            credential_scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )
    signing_key = _signing_key(settings.MINIO_SECRET_KEY, datestamp, region, "s3")
    signature = hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    url = f"{scheme}://{host}{canonical_uri}?{canonical_qs}&X-Amz-Signature={signature}"
    return {
        "url": url,
        "expires_in": expires,
        "algorithm": "AWS4-HMAC-SHA256",
        "bucket": bucket,
        "object_key": object_key,
    }


async def _s3_put_object(object_key: str, data: bytes, content_type: str) -> bool:
    settings = get_settings()
    scheme = "https" if settings.MINIO_SECURE else "http"
    host = settings.MINIO_ENDPOINT
    bucket = settings.MINIO_BUCKET
    region = settings.MINIO_REGION
    now = datetime.now(timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    datestamp = now.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(data).hexdigest()

    async with httpx.AsyncClient(timeout=3.0) as client:
        for method, uri, body_bytes, body_hash, ctype in [
            ("PUT", f"/{bucket}", b"", hashlib.sha256(b"").hexdigest(), ""),
            ("PUT", f"/{bucket}/{quote(object_key, safe='/')}", data, payload_hash, content_type),
        ]:
            headers_to_sign = {"host": host, "x-amz-content-sha256": body_hash, "x-amz-date": amz_date}
            if ctype:
                headers_to_sign["content-type"] = ctype
            signed_headers = ";".join(sorted(headers_to_sign.keys()))
            canonical_headers = "".join(f"{k}:{headers_to_sign[k]}\n" for k in sorted(headers_to_sign.keys()))
            canonical_req = f"{method}\n{uri}\n\n{canonical_headers}\n{signed_headers}\n{body_hash}"
            scope = f"{datestamp}/{region}/s3/aws4_request"
            sts = f"AWS4-HMAC-SHA256\n{amz_date}\n{scope}\n{hashlib.sha256(canonical_req.encode()).hexdigest()}"
            sig = hmac.new(_signing_key(settings.MINIO_SECRET_KEY, datestamp, region), sts.encode(), hashlib.sha256).hexdigest()
            auth = f"AWS4-HMAC-SHA256 Credential={settings.MINIO_ACCESS_KEY}/{scope}, SignedHeaders={signed_headers}, Signature={sig}"
            req_headers = {**headers_to_sign, "Authorization": auth}
            resp = await client.request(method, f"{scheme}://{host}{uri}", content=body_bytes, headers=req_headers)
            if method == "PUT" and uri != f"/{bucket}" and resp.status_code not in (200, 201, 204):
                return False
    return True


async def put_bytes(object_key: str, data: bytes, content_type: str = "application/octet-stream") -> str:
    """Persist object to local storage mirror AND MinIO S3 bucket when reachable."""
    settings = get_settings()
    local_path = Path(settings.STORAGE_DIR) / object_key
    local_path.parent.mkdir(parents=True, exist_ok=True)
    local_path.write_bytes(data)
    try:
        await _s3_put_object(object_key, data, content_type)
    except Exception:
        pass
    return object_key


async def get_bytes(object_key: str) -> bytes:
    settings = get_settings()
    local_path = Path(settings.STORAGE_DIR) / object_key
    if local_path.exists():
        return local_path.read_bytes()
    raise AppError(404, "NOT_FOUND", "Stored file not found.")


async def check_minio_health() -> dict:
    settings = get_settings()
    scheme = "https" if settings.MINIO_SECURE else "http"
    url = f"{scheme}://{settings.MINIO_ENDPOINT}/minio/health/live"
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            resp = await client.get(url)
            return {"status": "UP" if resp.status_code == 200 else "DEGRADED", "endpoint": settings.MINIO_ENDPOINT}
    except Exception:
        return {"status": "LOCAL_FALLBACK", "endpoint": settings.MINIO_ENDPOINT}
