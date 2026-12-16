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
    "should", "that", "the", "their", "there", "these", "they", "this",
    "those", "to", "was", "were", "what", "when", "where", "which", "who",
    "whom", "why", "will", "with", "would", "you", "your"
})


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
        return "I couldn't find relevant information to answer your query.", 0.0

    try:
        # Generate answer from chunks
        answer = generate_answer_from_context(query, similar_chunks)

        # Calculate confidence based on similarity scores
        avg_similarity = sum(chunk.get('similarity', 0) for chunk in similar_chunks) / len(similar_chunks)
        confidence = min(avg_similarity * 1.2, 1.0)  # Scale up slightly

        print(f"[INFO] Generated answer with confidence: {confidence:.2f}")
        return answer, confidence

    except Exception as e:
        print(f"[ERROR] Error generating answer: {str(e)}")
        return f"Error generating answer: {str(e)}", 0.0


def generate_answer_from_context(query: str, similar_chunks: List[Dict]) -> str:
    """
    Generate a concise, professional answer by synthesizing information from retrieved chunks.

    Args:
        query: User's question
        similar_chunks: List of relevant chunks

    Returns:
        Synthesized answer based on context
    """
    if not similar_chunks:
        return "No relevant information found to answer the query."

    # Extract and clean content from top chunks
    cleaned_chunks = []
    for chunk in similar_chunks[:5]:
        content = ' '.join((chunk.get('content') or '').split())
        if not content:
            continue
        cleaned_chunks.append({
            'content': content,
            'filename': chunk.get('filename', 'Unknown'),
            'similarity': float(chunk.get('similarity', 0.0))
        })

    if not cleaned_chunks:
        return "No relevant information found to answer the query."

    answer_text = synthesize_answer(query, cleaned_chunks)

    # Deduplicate sources while preserving highest similarity per document
    source_scores: Dict[str, float] = {}
    for chunk in cleaned_chunks:
        fname = chunk['filename']
        if fname not in source_scores or chunk['similarity'] > source_scores[fname]:
            source_scores[fname] = chunk['similarity']

    source_list = [
        f"{fname} ({sim:.0%})"
        for fname, sim in list(source_scores.items())[:3]
    ]

    if source_list:
        return f"{answer_text}\n\nSources: {', '.join(source_list)}"

    return answer_text


def synthesize_answer(query: str, chunks: List[Dict]) -> str:
    """
    Synthesize a concise, professional answer from retrieved chunks.
    Extracts key sentences using token overlap and vector similarity.

    Args:
        query: User's question
        chunks: Cleaned and relevant chunks

    Returns:
        Synthesized answer
    """
    if not chunks:
        return "I couldn't find relevant information to answer your question."

    all_query_tokens = _TOKEN_RE.findall((query or "").lower())
    query_keywords = {tok for tok in all_query_tokens if tok not in _STOPWORDS}
    if not query_keywords:
        query_keywords = set(all_query_tokens)

    scored_sentences = []
    seen_normalized = set()

    for chunk_rank, chunk in enumerate(chunks):
        chunk_sim = float(chunk.get('similarity', 0.0))
        raw_sentences = re.split(r'(?<=[.!?])\s+|\n+', chunk['content'])

        for sentence in raw_sentences:
            sentence = ' '.join(sentence.split()).strip()
            if len(sentence) < 15:
                continue

            norm_key = sentence.lower().rstrip('.!?')
            if norm_key in seen_normalized:
                continue
            seen_normalized.add(norm_key)

            sentence_tokens = set(_TOKEN_RE.findall(norm_key))
            if not sentence_tokens:
                continue

            exact_matches = len(query_keywords & sentence_tokens)
            # Also allow prefix/stem overlap (e.g. "topic" <-> "topics")
            stem_matches = sum(
                1 for qw in query_keywords
                if qw not in sentence_tokens and len(qw) >= 4 and any(
                    st.startswith(qw[:4]) for st in sentence_tokens if len(st) >= 4
                )
            )
            keyword_score = (exact_matches + 0.5 * stem_matches) / max(len(query_keywords), 1)
            combined_score = keyword_score * 2.0 + chunk_sim - (chunk_rank * 0.03)

            scored_sentences.append((sentence, combined_score, exact_matches))

    if not scored_sentences:
        text = chunks[0]['content'][:500].strip()
        if text and text[-1] not in '.!?':
            text += '.'
        return text

    scored_sentences.sort(key=lambda item: item[1], reverse=True)

    answer_sentences = []
    total_len = 0
    max_len = 650

    for sentence, _, _ in scored_sentences:
        if sentence[-1] not in '.!?':
            sentence += '.'
        if answer_sentences and total_len + len(sentence) + 1 > max_len:
            break
        answer_sentences.append(sentence)
        total_len += len(sentence) + 1
        if len(answer_sentences) >= 3:
            break

    return " ".join(answer_sentences)




