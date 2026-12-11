import shutil
import subprocess
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from pypdf import PdfReader


@dataclass(frozen=True)
class LoadedResume:
    path: Path
    data: bytes
    text: str


def load_resume(path):
    path = Path(path).expanduser()
    try:
        data = path.read_bytes()
    except OSError as err:
        raise ValueError(f"Cannot read resume: {path}") from err
    if b"%PDF-" not in data[:1024]:
        raise ValueError(f"Invalid PDF: {path}")
    text = ""
    if shutil.which("pdftotext"):
        try:
            result = subprocess.run(["pdftotext", "-layout", "-", "-"], input=data,
                                    capture_output=True, timeout=60)
            if result.returncode == 0:
                text = result.stdout.decode("utf-8", errors="replace").strip()
        except (OSError, subprocess.TimeoutExpired):
            pass
    if not text:
        try:
            reader = PdfReader(BytesIO(data))
            text = "\n".join(page.extract_text() or "" for page in reader.pages).strip()
        except Exception as err:
            raise ValueError(f"Invalid or unreadable PDF: {path}") from err
    if not text:
        raise ValueError(f"No extractable resume text: {path}")
    return LoadedResume(path, data, text)


def extract_resume_text(path):
    return load_resume(path).text
