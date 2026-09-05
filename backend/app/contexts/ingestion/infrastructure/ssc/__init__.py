"""SSC source adapter and manifest compatibility layer."""

from .download import DownloadValidationError, validate_pdf
from .models import DownloadResult, ReportMetadata
from .ssc_client import SSCSourceAdapter

__all__ = [
    "DownloadResult",
    "DownloadValidationError",
    "ReportMetadata",
    "SSCSourceAdapter",
    "validate_pdf",
]
