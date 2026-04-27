import whisper
import json
import os

# Load Whisper model
model = whisper.load_model("medium")

# Make sure folders exist
os.makedirs("jsons", exist_ok=True)
os.makedirs("audios", exist_ok=True)

audios = os.listdir("audios")

# Configurable limits
WORD_LIMIT = 350       # max words per chunk
TIME_LIMIT = 45.0      # max duration (seconds) per chunk

for audio in audios:

    if "_" in audio and audio.endswith(".mp3"):

        number = audio.split("_")[0]
        title = audio.split("_")[1][:-4]  # remove .mp3

        print(f"Processing → Number: {number}, Title: {title}")

        result = model.transcribe(
            audio=f"audios/{audio}",
            language="hi",
            task="translate",
            word_timestamps=False
        )

        raw_segments = result["segments"]

        merged_chunks = []
        temp_text = ""
        temp_start = raw_segments[0]["start"] if raw_segments else 0
        temp_end = raw_segments[0]["end"] if raw_segments else 0

        for segment in raw_segments:
            seg_words = segment["text"].split()
            seg_duration = segment["end"] - temp_start

            temp_text += " " + segment["text"]
            temp_end = segment["end"]

            # Merge conditions: either word limit OR time limit reached
            if len(temp_text.split()) >= WORD_LIMIT or seg_duration >= TIME_LIMIT:
                merged_chunks.append({
                    "number": number,
                    "title": title,
                    "start": temp_start,
                    "end": temp_end,
                    "page": 1,
                    "chunk_id": len(merged_chunks),
                    "text": temp_text.strip()
                })
                temp_text = ""
                temp_start = segment["end"]  # start new chunk

        # Add any remaining text
        if temp_text.strip():
            merged_chunks.append({
                "number": number,
                "title": title,
                "start": temp_start,
                "end": temp_end,
                "text": temp_text.strip()
            })

        # Save JSON
        json_name = f"{number}_{title}.json"
        with open(f"jsons/{json_name}", "w", encoding="utf-8") as f:
            json.dump(merged_chunks, f, indent=2, ensure_ascii=False)

        print(f"✅ Saved {len(merged_chunks)} merged chunks for {title}")

print("\n✅ All audio files processed successfully!")