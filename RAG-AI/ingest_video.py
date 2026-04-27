import json
import os
import re
import subprocess
import tempfile
import uuid
from urllib.parse import parse_qs, urlparse

def env_int(name, default, minimum):
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return max(int(raw), minimum)
    except ValueError:
        return default


def env_float(name, default, minimum):
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return max(float(raw), minimum)
    except ValueError:
        return default


WORD_LIMIT = env_int("VIDEO_CHUNK_WORD_LIMIT", 240, 50)
TIME_LIMIT = env_float("VIDEO_CHUNK_TIME_LIMIT_SEC", 55.0, 5.0)


def clean_text(text):
    return " ".join(str(text or "").split()).strip()


def snippet_field(snippet, field, default=None):
    if isinstance(snippet, dict):
        return snippet.get(field, default)
    return getattr(snippet, field, default)


def to_float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def normalize_video_id(value):
    candidate = str(value or "").strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", candidate):
        return candidate
    return None


def extract_youtube_video_id(url):
    raw = str(url or "").strip()
    if not raw:
        return None

    if "://" not in raw:
        raw = f"https://{raw}"

    parsed = urlparse(raw)
    host = parsed.netloc.lower().split(":")[0]
    path = parsed.path.strip("/")

    if "youtu.be" in host:
        first_path = path.split("/")[0] if path else ""
        return normalize_video_id(first_path)

    if "youtube.com" in host:
        qs = parse_qs(parsed.query)
        if "v" in qs and qs["v"]:
            return normalize_video_id(qs["v"][0])

        for prefix in ("shorts/", "embed/", "live/"):
            if path.startswith(prefix):
                parts = path.split("/")
                if len(parts) > 1:
                    return normalize_video_id(parts[1])

    return None


def merge_segments(raw_segments, word_limit=WORD_LIMIT, time_limit=TIME_LIMIT):
    merged = []
    if not raw_segments:
        return merged

    normalized = []
    for segment in raw_segments:
        text = clean_text(snippet_field(segment, "text", ""))
        if not text:
            continue

        start = to_float(snippet_field(segment, "start", 0.0), 0.0)
        duration = max(0.0, to_float(snippet_field(segment, "duration", 0.0), 0.0))
        end_raw = snippet_field(segment, "end", None)
        if end_raw in (None, "", "None"):
            end = start + duration
        else:
            end = to_float(end_raw, start + duration)
        if end < start:
            end = start

        normalized.append({
            "start": start,
            "end": end,
            "text": text,
        })

    normalized.sort(key=lambda item: item["start"])
    if not normalized:
        return merged

    buffer_text = []
    buffer_start = normalized[0]["start"]
    buffer_end = normalized[0]["start"]

    for segment in normalized:
        if not buffer_text:
            buffer_start = segment["start"]
            buffer_end = segment["end"]

        buffer_text.append(segment["text"])
        buffer_end = max(buffer_end, segment["end"])

        joined = " ".join(buffer_text).strip()
        if not joined:
            continue

        word_count = len(joined.split())
        duration = max(0.0, buffer_end - buffer_start)
        if word_count >= word_limit or duration >= time_limit:
            merged.append({
                "start": round(buffer_start, 3),
                "end": round(buffer_end, 3),
                "text": joined,
            })
            buffer_text = []

    if buffer_text:
        tail = " ".join(buffer_text).strip()
        if tail:
            merged.append({
                "start": round(buffer_start, 3),
                "end": round(buffer_end, 3),
                "text": tail,
            })

    return merged


def remove_old_title_jsons(document_title, json_folder="jsons"):
    os.makedirs(json_folder, exist_ok=True)
    target = str(document_title).strip().lower()

    for fname in os.listdir(json_folder):
        if not fname.endswith(".json"):
            continue
        path = os.path.join(json_folder, fname)
        try:
            with open(path, "r", encoding="utf-8") as f:
                arr = json.load(f)
            if not arr:
                continue
            title = str(arr[0].get("title", "")).strip().lower()
            if title == target:
                os.remove(path)
        except Exception:
            continue


def extract_audio_wav(video_path, wav_path):
    try:
        proc = subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                video_path,
                "-vn",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-f",
                "wav",
                wav_path,
            ],
            capture_output=True,
            text=True
        )
    except FileNotFoundError as exc:
        raise ValueError("ffmpeg is required for video ingestion but was not found in PATH.") from exc

    if proc.returncode != 0:
        details = (proc.stderr or "").strip() or (proc.stdout or "").strip()
        if details:
            details = details.splitlines()[-1].strip()
        raise ValueError(details or "Failed to extract audio from video.")


def transcribe_local_video(video_path):
    try:
        import whisper
    except Exception as exc:
        raise ValueError("OpenAI Whisper is required for video ingestion. Install package 'openai-whisper'.") from exc

    model_name = (os.getenv("WHISPER_MODEL") or "tiny").strip()
    task_name = (os.getenv("WHISPER_TASK") or "translate").strip().lower() or "translate"
    language = (os.getenv("WHISPER_LANGUAGE") or "").strip() or None

    with tempfile.TemporaryDirectory(prefix="rbata_vid_") as tmpdir:
        wav_path = os.path.join(tmpdir, "audio.wav")
        extract_audio_wav(video_path, wav_path)

        model = whisper.load_model(model_name)
        tasks = [task_name]
        if task_name == "translate":
            tasks.append("transcribe")
        elif task_name == "transcribe":
            tasks.append("translate")
        else:
            tasks.extend(["translate", "transcribe"])

        tried = []
        for task in tasks:
            if task in tried:
                continue
            tried.append(task)

            result = model.transcribe(
                audio=wav_path,
                language=language,
                task=task,
                word_timestamps=False,
                fp16=False
            )
            segments = result.get("segments") or []
            merged = merge_segments(segments)
            if merged:
                return merged

    raise ValueError("No speech/text could be transcribed from video.")


def build_video_chunks(segments, number, title):
    chunks = []
    for idx, segment in enumerate(segments):
        text = clean_text(segment.get("text", ""))
        if not text:
            continue

        start = max(0.0, to_float(segment.get("start", 0.0), 0.0))
        end = max(start, to_float(segment.get("end", start), start))
        chunks.append({
            "number": number,
            "title": title,
            "start": round(start, 3),
            "end": round(end, 3),
            "page": 1,
            "chunk_id": idx,
            "text": text,
        })
    return chunks


def ingest_local_video(path, json_folder="jsons"):
    if not os.path.exists(path):
        raise FileNotFoundError(f"File not found: {os.path.abspath(path)}")

    ext = os.path.splitext(path)[1].lower()
    if ext not in (".mp4", ".mov", ".avi", ".mkv", ".webm"):
        raise ValueError("Unsupported local video format.")

    full_path = os.path.abspath(path)
    document_name = os.path.basename(full_path)
    merged_segments = transcribe_local_video(full_path)
    chunks = build_video_chunks(merged_segments, "VIDEO", document_name)

    if not chunks:
        raise ValueError("No speech/text could be transcribed from video.")

    remove_old_title_jsons(document_name, json_folder=json_folder)
    os.makedirs(json_folder, exist_ok=True)
    out = os.path.join(json_folder, f"vid_{uuid.uuid4().hex}.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(chunks, f, indent=2, ensure_ascii=False)

    print(f"Local video ingested: {full_path}")
    print(f"Total chunks: {len(chunks)}")
    print(f"Saved to: {out}")


def ingest_video(url, json_folder="jsons"):
    try:
        from youtube_transcript_api import YouTubeTranscriptApi
        from youtube_transcript_api._errors import (
            CouldNotRetrieveTranscript,
            NoTranscriptFound,
            TranscriptsDisabled,
            VideoUnavailable,
            VideoUnplayable,
            YouTubeRequestFailed,
        )
    except Exception as exc:
        raise ValueError(
            "YouTube transcript support requires the 'youtube-transcript-api' package. "
            "Install it with: python -m pip install youtube-transcript-api"
        ) from exc

    os.makedirs(json_folder, exist_ok=True)
    video_id = extract_youtube_video_id(url)
    if not video_id:
        raise ValueError("Only valid YouTube links are supported.")

    api = YouTubeTranscriptApi()
    try:
        transcript = api.fetch(video_id, languages=("en", "en-US", "en-GB"))
    except NoTranscriptFound:
        transcript_list = api.list(video_id)
        transcripts = list(transcript_list)
        if not transcripts:
            raise ValueError("No transcript is available for this YouTube video.")
        transcript = transcripts[0].fetch()
    except TranscriptsDisabled:
        raise ValueError(
            "Subtitles are disabled for this YouTube video. Use a video with captions enabled."
        )
    except (VideoUnavailable, VideoUnplayable):
        raise ValueError("This YouTube video is unavailable or cannot be played.")
    except YouTubeRequestFailed:
        raise ValueError("Could not reach YouTube transcript service. Try again.")
    except CouldNotRetrieveTranscript:
        raise ValueError("Could not retrieve transcript for this YouTube video.")

    merged_segments = merge_segments(transcript)
    if not merged_segments:
        raise ValueError("Transcript is empty for this YouTube video.")

    title = f"YouTube Video ({video_id})"
    chunks = build_video_chunks(merged_segments, video_id, title)
    if not chunks:
        raise ValueError("Transcript is empty for this YouTube video.")

    remove_old_title_jsons(title, json_folder=json_folder)
    out = os.path.join(json_folder, f"yt_{uuid.uuid4().hex}.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(chunks, f, indent=2, ensure_ascii=False)

    print(f"YouTube video ingested: {video_id}")
    print(f"Total chunks: {len(chunks)}")
    print(f"Saved to: {out}")
