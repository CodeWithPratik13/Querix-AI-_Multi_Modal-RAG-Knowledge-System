import os
import subprocess
import re

os.makedirs("audios", exist_ok=True)   # ensure folder exists

files = os.listdir("video")

for file in files:

    if not file.lower().endswith(".mp4"):
        continue   # skip non-video files

    # remove only last extension (.mp4)
    file_without_ext = os.path.splitext(file)[0]

    # split on #
    parts = file_without_ext.split("#")

    tutorial_number = parts[-1].strip()

    raw_name = parts[0]

    # ----- CLEANING THE NAME -----
    clean_name = raw_name

    # remove any ".mp4" or "mp4"
    clean_name = re.sub(r"\.?mp4", "", clean_name, flags=re.I)

    # remove special characters (VERY IMPORTANT)
    clean_name = re.sub(r"[^A-Za-z0-9 ]", "", clean_name)

    # remove extra spaces
    clean_name = re.sub(r"\s+", " ", clean_name).strip()

    # replace spaces with underscore (professional filename)
    clean_name = clean_name.replace(" ", "_")

    input_path = f"video/{file}"
    output_path = f"audios/{tutorial_number}_{clean_name}.mp3"

    print(f"Converting: {file} → {output_path}")

    subprocess.run(
        ["ffmpeg", "-y", "-i", input_path, output_path],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL
    )

print("\n✅ All videos converted to clean MP3 files!")