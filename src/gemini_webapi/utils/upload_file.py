import io
import mimetypes
import random
import uuid
from collections.abc import Callable
from pathlib import Path

from curl_cffi import CurlMime
from curl_cffi.requests import AsyncSession
from pydantic import ConfigDict, validate_call

from gemini_webapi.constants import Endpoint, Headers, format_http_version

from .logger import logger

# Called with (bytes_sent, total_bytes) as the request body is read by the transport.
UploadProgress = Callable[[int, int], None]


def _generate_random_name(extension: str = ".txt") -> str:
    """Generate a random filename using a large integer for better performance."""
    return f"input_{random.randint(1000000, 9999999)}{extension}"


class _ProgressBody(io.BytesIO):
    """An in-memory multipart body that reports how far the transport has read.

    curl reads a seekable file-like body in chunks as it sends it, so each read is a
    point at which the upload has moved on. The callback gets the byte offset after the read.
    """

    def __init__(self, data: bytes, on_progress: UploadProgress) -> None:
        super().__init__(data)
        self._total = len(data)
        self._on_progress = on_progress

    def read(self, size: int | None = -1) -> bytes:
        chunk = super().read(size)
        if chunk:
            self._on_progress(self.tell(), self._total)
        return chunk


def _multipart_body(filename: str, content_type: str, content: bytes) -> tuple[bytes, str]:
    """Build a single-part multipart/form-data body for the "file" field.

    Returns the body and its Content-Type header value. Used only when an upload reports
    progress; the default path still uses curl_cffi's CurlMime.
    """
    boundary = f"----gchat{uuid.uuid4().hex}"
    escaped = filename.replace("\\", "\\\\").replace('"', '\\"')
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{escaped}"\r\n'
        f"Content-Type: {content_type}\r\n\r\n"
    ).encode()
    tail = f"\r\n--{boundary}--\r\n".encode()
    return head + content + tail, f"multipart/form-data; boundary={boundary}"


@validate_call(config=ConfigDict(arbitrary_types_allowed=True))
async def upload_file(
    file: str | Path | bytes | io.BytesIO,
    client: AsyncSession,
    push_id: str,
    filename: str | None = None,
    verbose: bool = False,
    on_progress: UploadProgress | None = None,
) -> str:
    """Upload a file to Google's server and return its identifier.

    Parameters
    ----------
    file : `str` | `Path` | `bytes` | `io.BytesIO`
        Path to the file or file content to be uploaded.
    client: `curl_cffi.requests.AsyncSession`
        Shared async session to use for upload.
    push_id: `str`
        Push-ID header.
    filename: `str`, optional
        Name of the file to be uploaded. Required if file is bytes or BytesIO.
    verbose: `bool`, optional
        If `True`, will print more infomation in logs.
    on_progress: `Callable[[int, int], None]`, optional
        Called with (bytes_sent, total_bytes) while the body is sent. Without it the
        upload uses curl_cffi's multipart encoder, as before.

    Returns
    -------
    `str`
        Identifier of the uploaded file.
        E.g. "/contrib_service/ttl_1d/1709764705i7wdlyx3mdzndme3a767pluckv4flj"

    Raises
    ------
    `curl_cffi.requests.exceptions.HTTPError`
        If the upload request failed.

    """
    if isinstance(file, (str, Path)):
        file_path = Path(file)
        if not file_path.is_file():
            raise ValueError(f"{file_path} is not a valid file.")
        if not filename:
            filename = file_path.name
        file_content = file_path.read_bytes()
    elif isinstance(file, io.BytesIO):
        file_content = file.getvalue()
        if not filename:
            filename = _generate_random_name()
    elif isinstance(file, bytes):
        file_content = file
        if not filename:
            filename = _generate_random_name()
    else:
        raise ValueError(f"Unsupported file type: {type(file)}")

    content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"

    request_headers = {
        **Headers.REFERER.value,
        **Headers.UPLOAD.value,
        "Push-ID": push_id,
    }

    if on_progress is None:
        mime_part = CurlMime()
        mime_part.addpart(
            name="file",
            content_type=content_type,
            filename=filename,
            data=file_content,
        )
        try:
            response = await client.post(
                url=Endpoint.UPLOAD,
                headers=request_headers,
                multipart=mime_part,
                allow_redirects=True,
            )
        finally:
            mime_part.close()
    else:
        body, multipart_type = _multipart_body(filename, content_type, file_content)
        response = await client.post(
            url=Endpoint.UPLOAD,
            headers={**request_headers, "Content-Type": multipart_type},
            content=_ProgressBody(body, on_progress),
            allow_redirects=True,
        )

    if verbose:
        logger.debug(
            f"HTTP Request: POST {Endpoint.UPLOAD} [{response.status_code}] (HTTP/{format_http_version(response.http_version)})"
        )
    response.raise_for_status()
    return response.text


def parse_file_name(file: str | Path | bytes | io.BytesIO) -> str:
    """Parse the file name from the given path or generate a random one for in-memory data.

    Parameters
    ----------
    file : `str` | `Path` | `bytes` | `io.BytesIO`
        Path to the file or file content.

    Returns
    -------
    `str`
        File name with extension.

    """
    if isinstance(file, (str, Path)):
        file = Path(file)
        if not file.is_file():
            raise ValueError(f"{file} is not a valid file.")
        return file.name

    return _generate_random_name()
