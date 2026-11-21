"""Video endpoints: upload a file, or import from a link. Both feed the same pipeline (services/ingest.py)."""
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, File, HTTPException, Request, UploadFile, status

from app.config import get_settings
from app.schemas import FromUrlRequest, VideoOut
from app.services import storage
from app.services.ingest import display_name, ingest_file
from app.services.media_validation import ValidationError
from app.services.url_fetch import download_video

router = APIRouter(prefix="/api/videos", tags=["videos"])

CHUNK_SIZE = 1024 * 1024  # read the upload 1 MB at a time so big files never sit in memory


@router.post("/upload", response_model=VideoOut, status_code=status.HTTP_201_CREATED, summary="Upload a video")
def upload_video(request: Request, file: UploadFile = File(..., description="MP4, MOV, M4V, WebM, MKV or AVI")):
    """Accept a video, validate it (size, extension, real format) and store it in temporary storage.

    Returns the new `video_id` and its processing `status` ("uploaded").
    """
    settings = get_settings()

    # Cheap early rejection using the declared size (a client can lie, so the stream is counted again below).
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > settings.max_upload_bytes + CHUNK_SIZE:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, f"File is larger than the {settings.max_upload_mb} MB limit.")

    original = display_name(file.filename)
    extension = Path(original).suffix.lower().lstrip(".")
    if extension not in settings.allowed_extension_set:
        allowed = ", ".join(sorted(settings.allowed_extension_set))
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, f"Unsupported file type '.{extension}'. Allowed: {allowed}.")

    video_id = storage.new_video_id()
    dest = storage.video_file_path(video_id, extension)

    try:
        size = 0
        with dest.open("wb") as out:  # stream to disk, counting real bytes as they arrive
            while chunk := file.file.read(CHUNK_SIZE):
                size += len(chunk)
                if size > settings.max_upload_bytes:
                    raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, f"File is larger than the {settings.max_upload_mb} MB limit.")
                out.write(chunk)
        if size == 0:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "The uploaded file is empty.")
        try:
            return ingest_file(video_id=video_id, path=dest, extension=extension, original_filename=original, size_bytes=size)
        except ValidationError as e:
            raise HTTPException(e.status_code, e.message) from None
    except BaseException:
        storage.delete_quietly(dest)  # never leave rejected / partial files behind
        raise
    finally:
        file.file.close()


@router.post("/from-url", response_model=VideoOut, status_code=status.HTTP_201_CREATED, summary="Import a video from a link")
def import_from_url(body: FromUrlRequest):
    """Download a video from a direct link on an authorised host, then run it through the same validation
    and storage pipeline as an upload.

    Returns the new `video_id` and its processing `status` ("uploaded"). Needs `ALLOWED_URL_HOSTS` to be set.
    """
    video_id = storage.new_video_id()
    # The real extension is only known after the response headers arrive; fetch into a neutral name first.
    staging = storage.video_file_path(video_id, "download")
    final: Path | None = None
    try:
        try:
            got = download_video(body.url, staging)
            final = storage.video_file_path(video_id, got.extension)
            staging.replace(final)  # same folder: an instant rename
            return ingest_file(
                video_id=video_id, path=final, extension=got.extension, original_filename=display_name(got.original_filename),
                size_bytes=got.size_bytes, source_type="url", source_url=got.safe_url,
            )
        except ValidationError as e:
            raise HTTPException(e.status_code, e.message) from None
    except BaseException:
        storage.delete_quietly(staging)
        if final is not None:
            storage.delete_quietly(final)
        raise


@router.get("/{video_id}", response_model=VideoOut, summary="Get a video's status")
def get_video(video_id: UUID):
    record = storage.load_metadata(str(video_id))
    if record is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Video not found.")
    return record
