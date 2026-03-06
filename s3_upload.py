import logging
import mimetypes
import os
import uuid
from typing import Any

import boto3
from botocore.exceptions import ClientError
from django.conf import settings
from django.core.files.uploadedfile import UploadedFile

from config.settings.base import (
    AWS_S3_ACCESS_KEY_ID,
    AWS_S3_REGION,
    AWS_S3_SECRET_ACCESS_KEY,
)

logger = logging.getLogger(__name__)


class CommunityMediaUploader:
    """
    S3 uploader for community media files with type detection.
    """

    def __init__(self):
        self.s3_client = boto3.client(
            "s3",
            aws_access_key_id=AWS_S3_ACCESS_KEY_ID,
            aws_secret_access_key=AWS_S3_SECRET_ACCESS_KEY,
            region_name=getattr(settings, AWS_S3_REGION, "us-east-1"),
        )
        self.bucket_name = "niete-community-bucket"

    def _get_file_type(self, file: UploadedFile) -> str:
        """
        Determine if file is image or video based on mimetype.
        """
        mime_type = file.content_type or mimetypes.guess_type(file.name)[0]

        if mime_type:
            if mime_type.startswith("image/"):
                return "image"
            elif mime_type.startswith("video/"):
                return "video"

        # Fallback to file extension
        file_extension = os.path.splitext(file.name)[1].lower()
        image_extensions = [".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"]
        video_extensions = [".mp4", ".avi", ".mov", ".mkv", ".webm", ".flv"]

        if file_extension in image_extensions:
            return "image"
        elif file_extension in video_extensions:
            return "video"

        return "unknown"

    def _generate_s3_key(self, file: UploadedFile, user_id: int) -> str:
        """
        Generate S3 key with organized folder structure.
        """
        file_extension = os.path.splitext(file.name)[1]
        unique_filename = f"{uuid.uuid4()}{file_extension}"

        return f"community/posts/{unique_filename}"

    def upload_files(
        self, files: list[UploadedFile], user_id: int
    ) -> list[dict[str, Any]]:
        """
        Upload multiple files to S3 and return metadata for media_attachments.

        Returns:
            List of dictionaries for media_attachments field:
            [
                {
                    "type": "image",
                    "url": "https://bucket.s3.amazonaws.com/path/file.jpg",
                    "filename": "original_filename.jpg",
                    "size": 1024000,
                    "mime_type": "image/jpeg"
                },
                {
                    "type": "video",
                    "url": "https://bucket.s3.amazonaws.com/path/video.mp4",
                    "filename": "video.mp4",
                    "size": 5242880,
                    "mime_type": "video/mp4"
                }
            ]
        """
        if not files:
            return []

        media_attachments = []

        for file in files:
            try:
                # Generate S3 key
                s3_key = self._generate_s3_key(file, user_id)

                # Get file metadata
                file_type = self._get_file_type(file)
                file_size = file.size
                original_filename = file.name
                mime_type = file.content_type or mimetypes.guess_type(file.name)[0]

                # Upload to S3
                self.s3_client.upload_fileobj(
                    file,
                    self.bucket_name,
                    s3_key,
                    ExtraArgs={
                        "ContentType": mime_type,
                    },
                )

                # Generate public URL
                file_url = f"https://{self.bucket_name}.s3.amazonaws.com/{s3_key}"

                # Create metadata for media_attachments
                media_attachment = {
                    "type": file_type,
                    "url": file_url,
                    "filename": original_filename,
                    "size": file_size,
                    "mime_type": mime_type,
                }

                media_attachments.append(media_attachment)
                logger.info(f"Successfully uploaded {file_type}: {original_filename}")

            except ClientError as e:
                logger.error(f"Failed to upload file {file.name}: {str(e)}")
                raise Exception(f"Failed to upload file {file.name}: {str(e)}")
            except Exception as e:
                logger.error(f"Unexpected error uploading file {file.name}: {str(e)}")
                raise Exception(f"Failed to upload file {file.name}: {str(e)}")

        return media_attachments
