import os
import subprocess
import sys
from urllib.parse import urlparse


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOCAL_VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".webm"}


def arg_value(flag, default):
    if flag in sys.argv:
        idx = sys.argv.index(flag)
        if idx + 1 < len(sys.argv):
            return sys.argv[idx + 1]
    return default


def is_http_url(value):
    parsed = urlparse(str(value or "").strip())
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


if len(sys.argv) < 2:
    print("ERROR: Please provide a file path or URL")
    print("Example:")
    print("  python ingest.py file.pdf")
    print("  python ingest.py https://youtube.com/...")
    sys.exit(1)

source_raw = str(sys.argv[1] or "").strip()
json_folder = os.path.abspath(arg_value("--json-folder", "jsons"))
index_folder = os.path.abspath(arg_value("--index-folder", "faiss_index"))

if is_http_url(source_raw):
    source = source_raw
    source_ext = ""
else:
    source = os.path.abspath(os.path.expanduser(source_raw))
    if not os.path.exists(source):
        print(f"Ingestion error: File not found: {source}")
        sys.exit(1)
    source_ext = os.path.splitext(source)[1].lower()

try:
    if is_http_url(source):
        from ingest_video import ingest_video
        ingest_video(source, json_folder=json_folder)
    elif source_ext in LOCAL_VIDEO_EXTS:
        from ingest_video import ingest_local_video
        ingest_local_video(source, json_folder=json_folder)
    else:
        from ingest_doc import ingest_document
        ingest_document(source, json_folder=json_folder)
except Exception as e:
    print(f"Ingestion error: {e}")
    sys.exit(1)

# rebuild embeddings
emb_proc = subprocess.run(
    [
        sys.executable,
        os.path.join(BASE_DIR, "read_chunks.py"),
        "--json-folder",
        json_folder,
        "--index-folder",
        index_folder,
    ],
    capture_output=True,
    text=True,
    cwd=BASE_DIR,
)
if emb_proc.returncode != 0:
    details = (emb_proc.stderr or "").strip() or (emb_proc.stdout or "").strip()
    if details:
        print(details)
    else:
        print("Embedding rebuild failed.")
    sys.exit(1)

print("Ingestion and embeddings completed.")
