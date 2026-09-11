# RAG BASED AI TEACHING ASSISTANT(RBATA)

RBATA is a Flask-based RAG teaching assistant. It lets users upload documents, images, PDFs, and videos, build a per-user FAISS index, and ask questions against the uploaded content using local Ollama models.

The app also includes:

- local email/password authentication
- optional Google sign-in
- optional email verification and password reset by SMTP
- YouTube transcript ingestion
- OCR for images and scanned PDFs
- local video transcription with Whisper

## Recommended Setup.

For the smoothest setup on Windows, use:

- Windows 10 or later
- Python 3.11 x64 recommended
- latest stable Ollama for Windows

Notes:

- The codebase has been used with Python 3.11, 3.12, and 3.13, but Python 3.11 is the safest choice for package compatibility.
- As of April 10, 2026, the latest official Ollama release I verified is `v0.20.5`. For most developers, installing the latest stable release is the right choice.

## What Must Be Installed

### 1. Python packages

Install all Python dependencies from [requirements.txt](requirements.txt):

```powershell
python -m pip install -r requirements.txt
```

These include:

- `flask`, `werkzeug`
- `requests`, `numpy`, `faiss-cpu`
- `google-auth`
- `youtube-transcript-api`
- `openai-whisper`
- `pillow`, `pytesseract`, `openpyxl`, `python-pptx`, `python-docx`, `pdfplumber`, `pdf2image`

### 2. Ollama

Ollama is required for embeddings and answer generation.

This project uses:

- embedding model: `bge-m3`
- generation model: `llama3.2`

Official links:

- Download page: <https://ollama.com/download/windows>
- Windows docs: <https://docs.ollama.com/windows>
- Releases: <https://github.com/ollama/ollama/releases>
- `bge-m3` model: <https://ollama.com/library/bge-m3>
- `llama3.2` model: <https://ollama.com/library/llama3.2>

Install Ollama on Windows with either of these:

```powershell
irm https://ollama.com/install.ps1 | iex
```

or download the Windows installer from the official download page.

After installation:

```powershell
ollama -v
ollama pull bge-m3
ollama pull llama3.2
```

If Ollama is not already running in the background, start it from the Start menu or run:

```powershell
ollama serve
```

Quick test:

```powershell
ollama run llama3.2 "Say hello in one sentence."
```

By default, Ollama serves its API at:

```text
http://localhost:11434
```

That matches this project's default `OLLAMA_BASE_URL`.

### 3. Optional system tools

Some features need extra tools outside Python.

### ffmpeg

Required for local video ingestion from files such as `.mp4`, `.mov`, `.avi`, `.mkv`, and `.webm`.

Official site:

- <https://ffmpeg.org/download.html>

Requirement:

- `ffmpeg` must be available on `PATH`

### Tesseract OCR

Required for OCR on images and scanned PDFs.

Official docs:

- <https://tesseract-ocr.github.io/tessdoc/Installation.html>

Requirement:

- install Tesseract OCR
- add `tesseract` to `PATH`, or set `TESSERACT_CMD` in `.env`

### Poppler

Required by `pdf2image` for OCRing scanned PDFs.

Official project:

- <https://poppler.freedesktop.org/>

Requirement:

- install a Windows Poppler build
- set `POPPLER_PATH` to the Poppler `bin` folder if it is not already available

## Quick Start

### 1. Create and activate a virtual environment

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
```

### 2. Install Python dependencies

```powershell
python -m pip install -r requirements.txt
```

### 3. Install and prepare Ollama

```powershell
ollama -v
ollama pull bge-m3
ollama pull llama3.2
```

If needed:

```powershell
ollama serve
```

### 4. Create a local `.env` file

This app can run with minimal settings, but another developer will usually want a `.env` file in the project root.

Example:

```env
FLASK_SECRET_KEY=replace-with-a-long-random-value

OLLAMA_BASE_URL=http://localhost:11434
OLLAMA_EMBED_TIMEOUT_SEC=60
OLLAMA_GENERATE_TIMEOUT_SEC=180

GOOGLE_CLIENT_ID=

SMTP_HOST=
SMTP_PORT=587
SMTP_USER=
SMTP_PASS=
SMTP_FROM_EMAIL=
SMTP_USE_TLS=true
SMTP_USE_SSL=false
FEEDBACK_TO_EMAIL=

EMAIL_VERIFY_TOKEN_TTL_SEC=86400
PASSWORD_RESET_OTP_TTL_SEC=600
INGEST_TIMEOUT_SEC=3600

WHISPER_MODEL=tiny
WHISPER_TASK=translate
WHISPER_LANGUAGE=

TESSERACT_CMD=
POPPLER_PATH=
```

Notes:

- `GOOGLE_CLIENT_ID` is only needed for Google sign-in.
- SMTP variables are only needed for signup verification, forgot password OTP, and feedback email delivery.
- `WHISPER_MODEL=tiny` is the default and the lightest option for local video transcription.
- If Tesseract or Poppler are installed but not on `PATH`, use `TESSERACT_CMD` and `POPPLER_PATH`.

### 5. Run the app

```powershell
python app.py
```

Then open:

```text
http://127.0.0.1:5000
```

## Supported Upload Types

Supported upload extensions from the app:

- documents: `.pdf`, `.docx`, `.txt`, `.md`, `.csv`, `.xlsx`, `.pptx`
- images: `.png`, `.jpg`, `.jpeg`, `.webp`, `.gif`, `.bmp`, `.tif`, `.tiff`
- videos: `.mp4`, `.mov`, `.avi`, `.mkv`, `.webm`

Notes:

- legacy `.doc` files are not supported; convert them to `.docx`
- scanned PDFs need Tesseract plus Poppler for OCR
- local videos need `ffmpeg`
- YouTube links work only when a transcript can be retrieved

## Feature Dependencies

Use this section as a quick checklist for another developer:

- basic app startup: Python + `requirements.txt`
- ask/upload flow: Python + Ollama + `bge-m3` + `llama3.2`
- local video upload: `ffmpeg` + `openai-whisper`
- YouTube ingestion: `youtube-transcript-api`
- scanned PDF/image OCR: Tesseract + Poppler
- Google sign-in: `GOOGLE_CLIENT_ID`
- email verification and password reset: SMTP settings

## Project Data Created At Runtime

These are created automatically when the app runs:

- `uploads/`
- `uploads/users/`
- `jsons/users/`
- `faiss_index/users/`
- `users.db`

## Helpful Commands

Check Ollama version:

```powershell
ollama -v
```

List locally available models:

```powershell
ollama list
```

Check currently loaded models:

```powershell
ollama ps
```

Run the app:

```powershell
python app.py
```

## Troubleshooting

### `Could not reach the local Ollama service`

Make sure Ollama is installed and running.

Try:

```powershell
ollama -v
ollama list
ollama serve
```

Also confirm:

- `OLLAMA_BASE_URL=http://localhost:11434`

### `Missing dependency 'faiss'` or install issues

Use Python 3.11 x64 if possible, recreate the virtual environment, then reinstall:

```powershell
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

### Video ingestion fails

Check:

- `ffmpeg` is installed and on `PATH`
- `openai-whisper` is installed
- the selected Whisper model can be downloaded

### OCR fails on images or scanned PDFs

Check:

- Tesseract is installed
- `TESSERACT_CMD` is set if Tesseract is not on `PATH`
- Poppler is installed
- `POPPLER_PATH` points to the Poppler `bin` folder when needed

### Google login fails

Check:

- `GOOGLE_CLIENT_ID` is set correctly
- the Google OAuth client is configured for the correct frontend origin

### Email verification or reset password fails

Check:

- `SMTP_HOST`
- `SMTP_PORT`
- `SMTP_USER`
- `SMTP_PASS`
- `SMTP_FROM_EMAIL`
- TLS or SSL settings

## References

- Ollama Windows docs: <https://docs.ollama.com/windows>
- Ollama Windows download: <https://ollama.com/download/windows>
- Ollama FAQ: <https://docs.ollama.com/faq>
- Ollama releases: <https://github.com/ollama/ollama/releases>
- ffmpeg downloads: <https://ffmpeg.org/download.html>
- Tesseract installation docs: <https://tesseract-ocr.github.io/tessdoc/Installation.html>
- Poppler project: <https://poppler.freedesktop.org/>
