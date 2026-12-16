"""
Text chunking service for splitting documents into manageable pieces
"""
from typing import List
import re


def chunk_text(text: str, chunk_size: int = 700, overlap: int = 100) -> List[str]:
    """
    Split text into overlapping chunks

    Args:
        text: Input text to chunk
        chunk_size: Maximum size of each chunk in characters (default: 700, range 500-800)
        overlap: Number of characters to overlap between chunks (default: 100, range 50-100)

    Returns:
        List of text chunks
    """
    if not text or len(text.strip()) == 0:
        print("[WARN] Empty text provided for chunking")
        return []

    chunk_size = max(100, int(chunk_size))
    overlap = max(0, min(int(overlap), chunk_size // 2))

    # Clean the text while preserving paragraph boundaries
    text = clean_text(text)

    # Try semantic chunking first (by paragraphs/sentences)
    chunks = semantic_chunking(text, chunk_size, overlap)

    # If semantic chunking produces too few chunks for long text, fall back to simple chunking
    if len(chunks) < 2 and len(text) > chunk_size:
        print("[INFO] Semantic chunking produced too few chunks, using simple chunking")
        chunks = simple_chunking(text, chunk_size, overlap)

    print(f"[INFO] Created {len(chunks)} chunks from {len(text)} characters")
    return chunks


def clean_text(text: str) -> str:
    """Clean and normalize text while preserving paragraph boundaries."""
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    # Collapse horizontal whitespace without erasing newlines
    text = re.sub(r'[^\S\n]+', ' ', text)
    # Trim spaces immediately around newlines
    text = re.sub(r' *\n *', '\n', text)
    # Collapse 3+ newlines into double newlines
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


def _split_long_paragraph(para: str, chunk_size: int, overlap: int) -> List[str]:
    """Split a paragraph larger than chunk_size along sentence boundaries."""
    sentences = re.split(r'(?<=[.!?])\s+', para)
    if len(sentences) <= 1:
        return simple_chunking(para, chunk_size, overlap)

    parts = []
    current = ""
    for sentence in sentences:
        sentence = sentence.strip()
        if not sentence:
            continue

        if len(sentence) > chunk_size:
            if current:
                parts.append(current.strip())
                current = ""
            parts.extend(simple_chunking(sentence, chunk_size, overlap))
            continue

        if current and len(current) + 1 + len(sentence) > chunk_size:
            parts.append(current.strip())
            if overlap > 0 and len(current) > overlap:
                overlap_text = current[-overlap:]
                space_idx = overlap_text.find(' ')
                if space_idx != -1 and space_idx + 1 < len(overlap_text):
                    overlap_text = overlap_text[space_idx + 1:]
                current = overlap_text + " " + sentence
            else:
                current = sentence
        else:
            current = f"{current} {sentence}".strip() if current else sentence

    if current:
        parts.append(current.strip())

    return parts


def semantic_chunking(text: str, chunk_size: int, overlap: int) -> List[str]:
    """
    Chunk text semantically by preserving paragraph and sentence boundaries
    """
    chunks = []

    # Split by paragraphs, expanding any oversized paragraph into smaller units
    raw_paragraphs = [p.strip() for p in re.split(r'\n\n+', text) if p.strip()]
    units: List[str] = []
    for para in raw_paragraphs:
        if len(para) > chunk_size:
            units.extend(_split_long_paragraph(para, chunk_size, overlap))
        else:
            units.append(para)

    current_chunk = ""

    for unit in units:
        # If adding this unit exceeds chunk size
        if len(current_chunk) + 2 + len(unit) > chunk_size and current_chunk:
            chunks.append(current_chunk.strip())

            # Create overlap by taking last part of current chunk
            if overlap > 0 and len(current_chunk) > overlap:
                overlap_text = current_chunk[-overlap:]
                sentences = re.split(r'(?<=[.!?])\s+', overlap_text)
                if len(sentences) > 1:
                    overlap_text = ' '.join(sentences[1:])
                else:
                    space_idx = overlap_text.find(' ')
                    if space_idx != -1 and space_idx + 1 < len(overlap_text):
                        overlap_text = overlap_text[space_idx + 1:]
                current_chunk = f"{overlap_text} {unit}".strip()
                if len(current_chunk) > chunk_size:
                    current_chunk = unit
            else:
                current_chunk = unit
        else:
            if current_chunk:
                current_chunk += "\n\n" + unit
            else:
                current_chunk = unit

    if current_chunk:
        chunks.append(current_chunk.strip())

    return chunks


def simple_chunking(text: str, chunk_size: int, overlap: int) -> List[str]:
    """
    Simple character-based chunking with overlap
    """
    chunks = []
    start = 0
    text_length = len(text)

    while start < text_length:
        prev_start = start
        end = min(start + chunk_size, text_length)

        # If not at the end, try to break at a space
        if end < text_length:
            break_point = text.rfind(' ', start, end)
            if break_point > start:
                end = break_point

        chunk = text[start:end].strip()
        if chunk:
            chunks.append(chunk)

        if end >= text_length:
            break

        # Move start position with overlap while guaranteeing forward progress
        next_start = end - overlap if overlap > 0 else end
        if next_start <= prev_start:
            next_start = end
        start = next_start

    return chunks



