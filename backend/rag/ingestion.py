import csv
import hashlib
import io
import os
import re
import unicodedata

from django.db import transaction
from django.utils import timezone
from pypdf import PdfReader
from collections import Counter

from .models import Chunk, Source
from .service import _embedder   # shared, cached model (loads on first use)

ALLOWED = {".pdf", ".txt", ".csv"}
MAX_BYTES = 5 * 1024 * 1024
QUOTES = {"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-"}


def chunk_text(text: str, max_words: int = 150, overlap: int = 20):
  """Paragraph-aware chunking: keeps each topic together and starts chunks at clean boundaries."""
  paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
  merged, i = [], 0
  while i < len(paras):
    p = paras[i]
    is_heading = len(p.split()) <= 8 and not p.endswith((".", "!", "?"))
    if is_heading and i + 1 < len(paras):
      merged.append(p + "\n" + paras[i + 1])   # glue a heading to the paragraph below it
      i += 2
    else:
      merged.append(p)
      i += 1

  chunks, current, count = [], [], 0

  def flush():
    nonlocal current, count
    if current:
      chunks.append("\n\n".join(current))
      current, count = [], 0

  for p in merged:
    words = p.split()
    if len(words) > max_words:
      flush()
      step = max_words - overlap
      for s in range(0, len(words), step):
        chunks.append(" ".join(words[s : s + max_words]))
        if s + max_words >= len(words):
          break
      continue
    if count + len(words) > max_words:
      flush()
    current.append(p)
    count += len(words)
  flush()
  return chunks


def ingest_document(title, publisher, url, text, category="", channel=""):
  text = clean_text(text.strip())
  if not text:
    raise ValueError("No readable text found.")
  content_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()

  text_chunks = [c for c in chunk_text(text) if len(c.split()) >= 20]
  if not text_chunks:
    raise ValueError("Not enough usable text after cleaning.")
  vectors = list(_embedder().embed(text_chunks))   # slow step first, outside the transaction

  with transaction.atomic():
    source, _ = Source.objects.update_or_create(
        url=url,
        defaults={
            "title": title,
            "publisher": publisher,
            "category": category,
            "channel": channel,
            "content_hash": content_hash,
            "last_ingested": timezone.now(),
        },
    )
    source.chunks.all().delete()
    Chunk.objects.bulk_create(
        Chunk(source=source, position=i, text=t, embedding=v.tolist())
        for i, (t, v) in enumerate(zip(text_chunks, vectors))
    )
  return source


def extract_text(data: bytes, ext: str) -> str:
  if ext == ".pdf":
    try:
      reader = PdfReader(io.BytesIO(data))
      return "\n\n".join((p.extract_text() or "") for p in reader.pages)
    except Exception:
      raise ValueError("Could not read this PDF (it may be encrypted or corrupted).")
  text = data.decode("utf-8", errors="ignore")
  if ext == ".csv":
    return "\n".join(", ".join(row) for row in csv.reader(io.StringIO(text)))
  return text


def ingest_upload(cleaned):
  uploaded = cleaned.get("file")
  if uploaded:
    ext = os.path.splitext(uploaded.name)[1].lower()
    if ext not in ALLOWED:
      raise ValueError("Only PDF, TXT, and CSV files are allowed.")
    if uploaded.size > MAX_BYTES:
      raise ValueError("File is too large (5 MB max).")
    text = extract_text(uploaded.read(), ext)
  else:
    text = cleaned["raw_text"]
  return ingest_document(
      title=cleaned["title"],
      publisher=cleaned["publisher"],
      url=cleaned["url"],
      text=text,
      category=cleaned.get("category", ""),
      channel=cleaned.get("channel", ""),
  )

def clean_text(text: str) -> str:
  text = unicodedata.normalize("NFKC", text)                  
  for fancy, plain in QUOTES.items():                          
    text = text.replace(fancy, plain)
  text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", " ", text)   
  text = re.sub(r"-\n(?=[a-z])", "", text)                    
  lines = [ln.strip() for ln in text.splitlines()]
  lines = [ln for ln in lines
           if not re.fullmatch(r"(page\s*)?\d{1,3}(\s*of\s*\d{1,3})?", ln, re.I)]   
  counts = Counter(ln for ln in lines if ln)                   
  lines = [ln for ln in lines if not (ln and len(ln.split()) <= 8 and counts[ln] >= 2)]
  text = "\n".join(lines)
  text = re.sub(r"\n{3,}", "\n\n", text)                      
  text = re.sub(r"[ \t]+", " ", text)                        
  return text.strip()