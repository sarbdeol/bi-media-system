"""
MinIO (S3-compatible) storage abstraction.
Supports large file uploads via presigned URLs and chunked streaming.
"""
import hashlib
import io
from datetime import timedelta

from minio import Minio
from minio.error import S3Error

from app.config import settings

_client: Minio | None = None


def get_minio_client() -> Minio:
    global _client
    if _client is None:
        _client = Minio(
            settings.MINIO_ENDPOINT,
            access_key=settings.MINIO_ACCESS_KEY,
            secret_key=settings.MINIO_SECRET_KEY,
            secure=settings.MINIO_SECURE,
        )
        # Ensure bucket exists
        if not _client.bucket_exists(settings.MINIO_BUCKET):
            _client.make_bucket(settings.MINIO_BUCKET)
            # Block public access – media only accessible via presigned URLs
            _client.set_bucket_policy(settings.MINIO_BUCKET, _private_policy())
    return _client


def upload_file(
    data: bytes,
    object_key: str,
    content_type: str,
) -> None:
    client = get_minio_client()
    client.put_object(
        bucket_name=settings.MINIO_BUCKET,
        object_name=object_key,
        data=io.BytesIO(data),
        length=len(data),
        content_type=content_type,
    )


def generate_presigned_download_url(object_key: str, expires_minutes: int = 60) -> str:
    """Returns a time-limited URL for secure direct download."""
    client = get_minio_client()
    url = client.presigned_get_object(
        bucket_name=settings.MINIO_BUCKET,
        object_name=object_key,
        expires=timedelta(minutes=expires_minutes),
    )
    return url


def delete_object(object_key: str) -> None:
    client = get_minio_client()
    client.remove_object(settings.MINIO_BUCKET, object_key)


def compute_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_storage_key(villa_id: str, asset_id: str, version: int, filename: str) -> str:
    """
    Organises storage hierarchically:
    villas/{villa_id}/assets/{asset_id}/v{version}/{filename}
    """
    safe_name = filename.replace(" ", "_")
    return f"villas/{villa_id}/assets/{asset_id}/v{version}/{safe_name}"


def _private_policy() -> str:
    import json
    return json.dumps({
        "Version": "2012-10-17",
        "Statement": [{
            "Effect": "Deny",
            "Principal": "*",
            "Action": "s3:GetObject",
            "Resource": f"arn:aws:s3:::{settings.MINIO_BUCKET}/*",
        }],
    })
