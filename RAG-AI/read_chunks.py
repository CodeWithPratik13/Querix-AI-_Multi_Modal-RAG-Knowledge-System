import os
import json
import numpy as np
import requests
import sys
import hashlib
import pickle

try:
    import faiss
except ModuleNotFoundError:
    print("ERROR: Missing dependency 'faiss'. Install with: pip install faiss-cpu")
    sys.exit(1)

def arg_value(flag, default):
    if flag in sys.argv:
        idx = sys.argv.index(flag)
        if idx + 1 < len(sys.argv):
            return sys.argv[idx + 1]
    return default


JSON_FOLDER = os.path.abspath(arg_value("--json-folder", "jsons"))
INDEX_FOLDER = os.path.abspath(arg_value("--index-folder", "faiss_index"))
EMBED_MODEL = "bge-m3"
OLLAMA_URL = "http://localhost:11434/api/embed"
BATCH_SIZE = 32
EMBEDDING_CACHE_FILE = os.path.join(INDEX_FOLDER, "embedding_cache.pkl")
MANIFEST_FILE = os.path.join(INDEX_FOLDER, "manifest.json")
METADATA_FILE = os.path.join(INDEX_FOLDER, "metadata.json")
INDEX_FILE = os.path.join(INDEX_FOLDER, "index.faiss")
HTTP_SESSION = requests.Session()

os.makedirs(INDEX_FOLDER, exist_ok=True)


def request_embeddings(inputs, retries=2):
    last_err = None
    for _ in range(retries + 1):
        try:
            r = HTTP_SESSION.post(
                OLLAMA_URL,
                json={"model": EMBED_MODEL, "input": inputs},
                timeout=120
            )
            r.raise_for_status()
            return r.json()["embeddings"]
        except Exception as e:
            last_err = e
    raise last_err


def text_cache_key(text):
    digest = hashlib.sha256(str(text).encode("utf-8", errors="ignore")).hexdigest()
    return f"{EMBED_MODEL}:{digest}"


def load_embedding_cache(path=EMBEDDING_CACHE_FILE):
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "rb") as f:
            cached = pickle.load(f)
        if isinstance(cached, dict):
            return cached
    except Exception:
        print("Embedding cache is unreadable. Rebuilding cache from scratch.")
    return {}


def save_embedding_cache(cache, path=EMBEDDING_CACHE_FILE):
    temp_path = f"{path}.tmp"
    with open(temp_path, "wb") as f:
        pickle.dump(cache, f, protocol=pickle.HIGHEST_PROTOCOL)
    os.replace(temp_path, path)


def create_embedding(texts, embedding_cache, batch_size=BATCH_SIZE):
    embeddings = [None] * len(texts)
    keep_indices = []
    skipped_indices = []
    missing_indices = []
    missing_texts = []

    for i, text in enumerate(texts):
        key = text_cache_key(text)
        cached = embedding_cache.get(key)
        if isinstance(cached, list) and cached:
            embeddings[i] = cached
        else:
            missing_indices.append(i)
            missing_texts.append(text)

    for start in range(0, len(missing_texts), batch_size):
        batch = missing_texts[start:start + batch_size]
        batch_indices = missing_indices[start:start + batch_size]
        try:
            batch_embeddings = request_embeddings(batch)
            if len(batch_embeddings) != len(batch_indices):
                raise ValueError("Embedding API returned mismatched batch length.")
            for local_idx, emb in zip(batch_indices, batch_embeddings):
                embeddings[local_idx] = emb
                embedding_cache[text_cache_key(texts[local_idx])] = emb
        except Exception:
            # Fallback item-by-item for problematic batches.
            for local_index, text in zip(batch_indices, batch):
                candidates = [text, text[:4000], text[:2000], text[:1000]]
                embedded = False
                for candidate in candidates:
                    if not candidate:
                        continue
                    try:
                        emb = request_embeddings([candidate])[0]
                        embeddings[local_index] = emb
                        embedding_cache[text_cache_key(text)] = emb
                        embedded = True
                        break
                    except Exception:
                        continue
                if not embedded:
                    skipped_indices.append(local_index)
                    print(f"Embedding API error at item index {local_index}. Skipping this chunk.")

    final_embeddings = []
    for i, emb in enumerate(embeddings):
        if emb is None:
            continue
        final_embeddings.append(emb)
        keep_indices.append(i)
    return final_embeddings, keep_indices, skipped_indices


def chunk_key(c):
    return (
        str(c.get("number", "DOC")),
        str(c.get("title", "Unknown")),
        str(c.get("page", 1)),
        str(c.get("start", None)),
        str(c.get("end", None)),
        str(c.get("chunk_id", 0)),
        str(c.get("text", "")),
    )

def json_files_in_folder(folder):
    return sorted([name for name in os.listdir(folder) if name.endswith(".json")])


def file_signature(path):
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return {"size": stat.st_size, "mtime": int(stat.st_mtime)}


def build_manifest(folder, files):
    manifest = {}
    for name in files:
        sig = file_signature(os.path.join(folder, name))
        if sig is not None:
            manifest[name] = sig
    return manifest


def load_manifest(path=MANIFEST_FILE):
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("files"), dict):
            return data
    except Exception:
        pass
    return None


def save_manifest(files_manifest, path=MANIFEST_FILE):
    payload = {"version": 1, "files": files_manifest}
    temp_path = f"{path}.tmp"
    with open(temp_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    os.replace(temp_path, path)


def compare_manifests(previous, current):
    prev_set = set(previous)
    cur_set = set(current)
    removed = prev_set - cur_set
    new = cur_set - prev_set
    changed = {name for name in (prev_set & cur_set) if previous[name] != current[name]}
    return new, changed, removed


def load_chunks_from_files(files, json_folder, seen_keys=None):
    all_texts = []
    metadata = []
    if seen_keys is None:
        seen_keys = set()

    for file in files:
        path = os.path.join(json_folder, file)
        try:
            with open(path, "r", encoding="utf-8") as f:
                chunks = json.load(f)
        except Exception:
            print(f"Skipping unreadable JSON file: {file}")
            continue

        for c in chunks:
            text = str(c.get("text", "") or "").strip()
            if not text:
                continue

            item = {
                "number": c.get("number", "DOC"),
                "title": c.get("title", "Unknown"),
                "page": c.get("page", 1),
                "start": c.get("start", None),
                "end": c.get("end", None),
                "chunk_id": c.get("chunk_id", 0),
                "text": text,
            }
            key = chunk_key(item)
            if key in seen_keys:
                continue
            seen_keys.add(key)

            all_texts.append(text)
            metadata.append(item)

    return all_texts, metadata, seen_keys


# -------- LOAD CHUNKS --------
all_texts = []
metadata = []
seen_keys = set()

if not os.path.exists(JSON_FOLDER):
    print("jsons folder not found.")
    sys.exit(1)

json_files = json_files_in_folder(JSON_FOLDER)
if not json_files:
    print("No chunks found to index.")
    sys.exit(1)

current_manifest = build_manifest(JSON_FOLDER, json_files)
saved_manifest = load_manifest()
manifest_files = saved_manifest.get("files") if saved_manifest else None

index_exists = os.path.exists(INDEX_FILE)
metadata_exists = os.path.exists(METADATA_FILE)

use_incremental = False
new_files = json_files

if manifest_files and index_exists and metadata_exists:
    new, changed, removed = compare_manifests(manifest_files, current_manifest)
    if not changed and not removed:
        use_incremental = True
        new_files = sorted(new)

if use_incremental and not new_files:
    print("No new documents to index. Index is up to date.")
    save_manifest(current_manifest)
    sys.exit(0)

if use_incremental:
    try:
        with open(METADATA_FILE, "r", encoding="utf-8") as f:
            metadata = json.load(f)
        if not isinstance(metadata, list):
            raise ValueError("metadata.json is not a list.")
        seen_keys = {chunk_key(item) for item in metadata}
        index = faiss.read_index(INDEX_FILE)
    except Exception:
        use_incremental = False

if use_incremental:
    print(f"Incremental index update for {len(new_files)} new file(s).")
    all_texts, new_metadata, seen_keys = load_chunks_from_files(
        new_files, JSON_FOLDER, seen_keys=seen_keys
    )
    if not all_texts:
        print("No new chunks found to index.")
        save_manifest(current_manifest)
        sys.exit(0)
    print(f"New chunks loaded: {len(all_texts)}")
else:
    all_texts, metadata, seen_keys = load_chunks_from_files(json_files, JSON_FOLDER)
    if not all_texts:
        print("No chunks found to index.")
        sys.exit(1)
    print(f"Total chunks loaded: {len(all_texts)}")


# -------- CREATE EMBEDDINGS --------
print("Creating embeddings...")
embedding_cache = load_embedding_cache()
cache_before = len(embedding_cache)

embeddings, keep_indices, skipped_indices = create_embedding(all_texts, embedding_cache)
if not embeddings:
    print("No embeddings could be created.")
    sys.exit(1)

if skipped_indices:
    print(f"Skipped chunks during embedding: {len(skipped_indices)}")

if use_incremental:
    new_metadata = [new_metadata[i] for i in keep_indices]
else:
    metadata = [metadata[i] for i in keep_indices]
embeddings = np.array(embeddings, dtype="float32")

if len(embedding_cache) > cache_before:
    save_embedding_cache(embedding_cache)
    print(f"Embedding cache updated (+{len(embedding_cache) - cache_before}).")

# Normalize for cosine similarity
faiss.normalize_L2(embeddings)

dimension = embeddings.shape[1]


# -------- BUILD FAISS INDEX --------
print("Building FAISS index...")

if use_incremental:
    if index.d != dimension:
        print("Embedding dimension changed. Rebuilding full index.")
        use_incremental = False
        # Rebuild full index to align dimensions.
        all_texts, metadata, seen_keys = load_chunks_from_files(json_files, JSON_FOLDER)
        if not all_texts:
            print("No chunks found to index.")
            sys.exit(1)
        print(f"Total chunks loaded: {len(all_texts)}")

        cache_before = len(embedding_cache)
        embeddings, keep_indices, skipped_indices = create_embedding(all_texts, embedding_cache)
        if not embeddings:
            print("No embeddings could be created.")
            sys.exit(1)
        if skipped_indices:
            print(f"Skipped chunks during embedding: {len(skipped_indices)}")
        metadata = [metadata[i] for i in keep_indices]
        embeddings = np.array(embeddings, dtype="float32")
        if len(embedding_cache) > cache_before:
            save_embedding_cache(embedding_cache)
            print(f"Embedding cache updated (+{len(embedding_cache) - cache_before}).")
        faiss.normalize_L2(embeddings)
        dimension = embeddings.shape[1]

if use_incremental:
    index.add(embeddings)
    metadata.extend(new_metadata)
    temp_path = os.path.join(INDEX_FOLDER, "index_temp.faiss")
    faiss.write_index(index, temp_path)
    os.replace(temp_path, INDEX_FILE)
    with open(METADATA_FILE, "w", encoding="utf-8") as f:
        json.dump(metadata, f, indent=2, ensure_ascii=False)
    save_manifest(current_manifest)
    print("FAISS index updated successfully.")
    print(f"Saved inside: {INDEX_FOLDER}")
else:
    index = faiss.IndexFlatIP(dimension)  # cosine similarity
    index.add(embeddings)

    temp_path = os.path.join(INDEX_FOLDER, "index_temp.faiss")
    faiss.write_index(index, temp_path)

    # Replace only after successful write
    os.replace(temp_path, INDEX_FILE)

    # Save metadata separately
    with open(METADATA_FILE, "w", encoding="utf-8") as f:
        json.dump(metadata, f, indent=2, ensure_ascii=False)

    save_manifest(current_manifest)
    print("FAISS index created successfully.")
    print(f"Saved inside: {INDEX_FOLDER}")
