"""
RAG (Retrieval Augmented Generation) service for generating answers
"""
import re
from typing import List, Dict, Tuple


_TOKEN_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "been", "by", "can", "could",
    "did", "do", "does", "for", "from", "had", "has", "have", "how", "i",
    "in", "is", "it", "its", "may", "might", "of", "on", "or", "shall",
    "should", "tell", "that", "the", "their", "there", "these", "they", "this",
    "those", "to", "was", "were", "what", "when", "where", "which", "who",
    "whom", "why", "will", "with", "would", "you", "your", "about", "me", "please"
})


def _stem_token(token: str) -> str:
    if len(token) <= 4:
        return token
    for suffix in ("ation", "tions", "ments", "ment", "ing", "ies", "ied", "ed", "es", "ly", "s"):
        if token.endswith(suffix) and len(token) - len(suffix) >= 3:
            if suffix in ("ies", "ied"):
                return token[:-3] + "y"
            return token[:-len(suffix)]
    return token


def _is_summary_query(query: str) -> bool:
    q = (query or "").lower()
    patterns = (
        "summar", "overview", "main topic", "key point", "what is this",
        "what is the document", "about this", "main idea", "main conclusion",
        "table of contents", "outline"
    )
    return any(p in q for p in patterns)


def _normalize_chunk_text(text: str) -> str:
    # Unwrap mid-sentence line breaks common in PDF extraction while keeping paragraph breaks
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"(?<![.!?:;])\n(?=[a-z0-9(\[])", " ", text)
    text = re.sub(r"[^\S\n]+", " ", text)
    return text.strip()


def _extract_candidate_units(content: str) -> List[str]:
    """Build coherent sentence/heading+body units from a chunk."""
    normalized = _normalize_chunk_text(content)
    blocks = [b.strip() for b in re.split(r"\n+", normalized) if b.strip()]
    units: List[str] = []

    i = 0
    while i < len(blocks):
        block = blocks[i]
        # Pair short headings (e.g. "Installation" or "Key Dates:") with their following block
        is_heading = (len(block) < 85 and block[-1] not in ".!?" and i + 1 < len(blocks))
        if is_heading:
            combined = f"{block}: {blocks[i + 1]}" if not block.endswith(":") else f"{block} {blocks[i + 1]}"
            units.append(combined)
            i += 2
            continue

        sentences = re.split(r"(?<=[.!?])\s+", block)
        for idx, s in enumerate(sentences):
            s = s.strip()
            if not s:
                continue
            # Include the following sentence when current sentence is short for context
            if len(s) < 65 and idx + 1 < len(sentences):
                units.append(f"{s} {sentences[idx + 1].strip()}")
            else:
                units.append(s)
        i += 1

    return units


def generate_answer(query: str, similar_chunks: List[Dict]) -> Tuple[str, float]:
    """
    Generate an answer based on the query and retrieved chunks

    Args:
        query: User's query
        similar_chunks: List of similar chunks retrieved from vector DB

    Returns:
        Tuple of (answer, confidence_score)
    """
    if not similar_chunks:
        return "I couldn't find relevant information in your uploaded documents to answer that question.", 0.0

    try:
        answer, lexical_conf = generate_answer_from_context(query, similar_chunks)
        top_sim = float(similar_chunks[0].get('similarity', 0.0))
        if _is_summary_query(query):
            confidence = min(max(top_sim * 1.1, 0.55), 0.95)
        else:
            confidence = min(max(0.6 * lexical_conf + 0.4 * top_sim, 0.0), 0.98)

        print(f"[INFO] Generated answer with confidence: {confidence:.2f}")
        return answer, confidence

    except Exception as e:
        print(f"[ERROR] Error generating answer: {str(e)}")
        return f"Error generating answer: {str(e)}", 0.0


def generate_answer_from_context(query: str, similar_chunks: List[Dict]) -> Tuple[str, float]:
    """
    Generate a concise, grounded answer by extracting the most relevant passage from retrieved chunks.
    """
    if not similar_chunks:
        return "No relevant information found to answer the query.", 0.0

    cleaned_chunks = []
    for chunk in similar_chunks[:5]:
        raw = (chunk.get('content') or '').strip()
        if not raw:
            continue
        cleaned_chunks.append({
            'content': raw,
            'filename': chunk.get('filename', 'Unknown'),
            'similarity': float(chunk.get('similarity', 0.0)),
            'chunk_index': int(chunk.get('chunk_index', 0)),
        })

    if not cleaned_chunks:
        return "No relevant information found to answer the query.", 0.0

    answer_text, best_coverage = synthesize_answer(query, cleaned_chunks)

    source_scores: Dict[str, float] = {}
    for chunk in cleaned_chunks:
        fname = chunk['filename']
        if fname not in source_scores or chunk['similarity'] > source_scores[fname]:
            source_scores[fname] = chunk['similarity']

    source_list = [
        f"{fname} ({sim:.0%})"
        for fname, sim in list(source_scores.items())[:3]
    ]

    if source_list and "couldn't find relevant information" not in answer_text.lower():
        return f"{answer_text}\n\nSources: {', '.join(source_list)}", best_coverage

    return answer_text, best_coverage


def synthesize_answer(query: str, chunks: List[Dict]) -> Tuple[str, float]:
    """
    Synthesize a grounded, coherent answer from retrieved chunks.
    """
    if not chunks:
        return "I couldn't find relevant information to answer your question.", 0.0

    summary_mode = _is_summary_query(query)
    all_query_tokens = _TOKEN_RE.findall((query or "").lower())
    query_keywords = [tok for tok in all_query_tokens if tok not in _STOPWORDS]
    if not query_keywords:
        query_keywords = all_query_tokens
    query_stems = [_stem_token(tok) for tok in query_keywords]

    if summary_mode:
        ordered = sorted(chunks, key=lambda c: (c.get('chunk_index', 0), -c.get('similarity', 0)))
        summary_parts = []
        seen = set()
        total_len = 0
        for chunk in ordered[:3]:
            for unit in _extract_candidate_units(chunk['content']):
                clean_u = ' '.join(unit.split()).strip()
                norm = clean_u.lower().rstrip('.!?')
                if len(clean_u) < 20 or norm in seen:
                    continue
                seen.add(norm)
                if clean_u[-1] not in '.!?':
                    clean_u += '.'
                if summary_parts and total_len + len(clean_u) + 1 > 650:
                    break
                summary_parts.append(clean_u)
                total_len += len(clean_u) + 1
                if len(summary_parts) >= 4:
                    break
            if len(summary_parts) >= 4 or total_len >= 650:
                break
        if summary_parts:
            return " ".join(summary_parts), 0.75

    scored_units = []
    seen_normalized = set()
    query_phrase = " ".join(query_keywords)

    for chunk_rank, chunk in enumerate(chunks):
        chunk_sim = float(chunk.get('similarity', 0.0))
        for unit in _extract_candidate_units(chunk['content']):
            sentence = ' '.join(unit.split()).strip()
            if len(sentence) < 20:
                continue

            norm_key = sentence.lower().rstrip('.!?')
            if norm_key in seen_normalized:
                continue
            seen_normalized.add(norm_key)

            sentence_tokens = set(_TOKEN_RE.findall(norm_key))
            if not sentence_tokens:
                continue
            sentence_stems = {_stem_token(t) for t in sentence_tokens}

            exact_matches = sum(1 for qw in query_keywords if qw in sentence_tokens)
            stem_matches = sum(
                1 for qw, qs in zip(query_keywords, query_stems)
                if qw not in sentence_tokens and qs in sentence_stems
            )
            coverage = (exact_matches + 0.75 * stem_matches) / max(len(query_keywords), 1)
            phrase_bonus = 0.35 if (len(query_keywords) >= 2 and query_phrase in norm_key) else 0.0
            combined_score = coverage * 2.5 + phrase_bonus + chunk_sim - (chunk_rank * 0.04)

            scored_units.append((sentence, combined_score, coverage))

    if not scored_units:
        text = ' '.join(chunks[0]['content'].split())[:500].strip()
        if text and text[-1] not in '.!?':
            text += '.'
        return text, 0.2

    scored_units.sort(key=lambda item: item[1], reverse=True)
    best_coverage = scored_units[0][2]

    # Reject completely unrelated units when no query keywords matched
    if not summary_mode and best_coverage == 0.0 and float(chunks[0].get('similarity', 0.0)) < 0.35:
        return (
            "I couldn't find relevant information matching your question in the uploaded documents.",
            0.0,
        )

    answer_sentences = []
    total_len = 0
    max_len = 700
    min_required = best_coverage * 0.45 if best_coverage > 0 else 0.0

    for sentence, _, cov in scored_units:
        if answer_sentences and cov < min_required:
            continue
        if sentence[-1] not in '.!?':
            sentence += '.'
        if answer_sentences and total_len + len(sentence) + 1 > max_len:
            break
        answer_sentences.append(sentence)
        total_len += len(sentence) + 1
        if len(answer_sentences) >= 3:
            break

    return " ".join(answer_sentences), min(best_coverage, 1.0)




