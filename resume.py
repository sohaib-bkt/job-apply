import shutil
import subprocess
from pathlib import Path

def extract_resume_text(path):
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"Resume not found: {path}")
    # Prefer pdftotext (available on this machine)
    if shutil.which("pdftotext"):
        try:
            out = subprocess.run(
                ["pdftotext", "-layout", str(path), "-"],
                capture_output=True, text=True, timeout=60,
            )
            if out.returncode == 0 and out.stdout.strip():
                return out.stdout.strip()
        except Exception:
            pass
    # Fallback: pypdf if installed
    try:
        from pypdf import PdfReader
        reader = PdfReader(str(path))
        text = "\n".join(p.extract_text() or "" for p in reader.pages)
        if text.strip():
            return text.strip()
    except ImportError:
        pass
    raise RuntimeError("Could not extract resume text (pdftotext/pypdf unavailable).")
