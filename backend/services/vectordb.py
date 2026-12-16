"""
Vector database service for storing and retrieving embeddings
Uses FAISS for efficient similarity search
Embeddings stored in SQLite, index kept in memory
"""
import math
import numpy as np
import re
import sqlite3
import threading
from typing import List, Optional, Dict

try:
    import faiss
except ImportError:
    faiss = None


_index = None
_index_to_chunk_id = {}
_lock = threading.RLock()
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


def _extract_keywords(text: str) -> List[str]:
    tokens = _TOKEN_RE.findall((text or "").lower())
    keywords = [t for t in tokens if t not in _STOPWORDS]
    return keywords if keywords else tokens


def _is_summary_query(query_text: str) -> bool:
    q = (query_text or "").lower()
    patterns = (
        "summar", "overview", "main topic", "key point", "what is this",
        "what is the document", "about this", "main idea", "main conclusion",
        "table of contents", "outline"
    )
    return any(p in q for p in patterns)


def _refresh_stale_embeddings(cursor, conn):
    """Regenerate stored vectors when the configured embedding backend changes."""
    from services.embeddings import (
        generate_embeddings,
        get_embedding_backend_id,
        get_embedding_dimension,
    )

    backend_id = get_embedding_backend_id()
    dimension = get_embedding_dimension()

    cursor.execute('''
        SELECT chunk_id, content
        FROM chunks
        WHERE embedding IS NULL
           OR COALESCE(embedding_backend, '') != ?
           OR COALESCE(embedding_dim, 0) != ?
        ORDER BY document_id, chunk_index
    ''', (backend_id, dimension))

    rows = cursor.fetchall()
    if not rows:
        return backend_id, dimension

    print(f"[INFO] Refreshing {len(rows)} embeddings for backend {backend_id}")
    batch_size = 64
    for i in range(0, len(rows), batch_size):
        batch = rows[i:i + batch_size]
        texts = [row[1] for row in batch]
        embeddings = generate_embeddings(texts)

        for (chunk_id, _), embedding in zip(batch, embeddings):
            cursor.execute('''
                UPDATE chunks
                SET embedding = ?, embedding_backend = ?, embedding_dim = ?
                WHERE chunk_id = ?
            ''', (embedding.astype(np.float32).tobytes(), backend_id, dimension, chunk_id))

    conn.commit()
    return backend_id, dimension


def _get_or_create_index(dimension: int):
    """Get existing index or create new one"""
    global _index
    if _index is None:
        _index = faiss.IndexFlatL2(dimension)
        _index_to_chunk_id.clear()
    return _index


def initialize_index(db_path: str, dimension: int = 384, refresh_stale: bool = True):
    """Initialize FAISS index from embeddings stored in database"""
    global _index, _index_to_chunk_id

    if faiss is None:
        raise Exception("FAISS not installed")

    with _lock:
        try:
            dimension = int(dimension)
            _index = faiss.IndexFlatL2(dimension)
            _index_to_chunk_id = {}

            conn = sqlite3.connect(db_path)
            cursor = conn.cursor()

            try:
                backend_id = None
                if refresh_stale:
                    backend_id, dimension = _refresh_stale_embeddings(cursor, conn)
                    _index = faiss.IndexFlatL2(int(dimension))

                if backend_id:
                    cursor.execute('''
                        SELECT chunk_id, embedding
                        FROM chunks
                        WHERE embedding IS NOT NULL
                          AND embedding_backend = ?
                          AND embedding_dim = ?
                        ORDER BY document_id, chunk_index
                    ''', (backend_id, int(dimension)))
                else:
                    cursor.execute('''
                        SELECT chunk_id, embedding
                        FROM chunks
                        WHERE embedding IS NOT NULL
                        ORDER BY document_id, chunk_index
                    ''')
                rows = cursor.fetchall()

                if rows:
                    embeddings_list = []
                    for chunk_id, emb_blob in rows:
                        emb_array = np.frombuffer(emb_blob, dtype=np.float32)
                        if len(emb_array) != int(dimension):
                            continue
                        _index_to_chunk_id[len(embeddings_list)] = chunk_id
                        embeddings_list.append(emb_array)

                    if embeddings_list:
                        embeddings_array = np.array(embeddings_list, dtype=np.float32)
                        embeddings_array = np.ascontiguousarray(embeddings_array)
                        _index.add(embeddings_array)
                        print(f"[INFO] Loaded {len(embeddings_list)} embeddings into index")
            except Exception as e:
                print(f"[WARN] Could not load embeddings from database: {e}")
            finally:
                conn.close()

            print("[INFO] Index initialized successfully")

        except Exception as e:
            print(f"[ERROR] Failed to initialize index: {e}")
            raise


def store_embeddings(chunk_ids: List[str], embeddings: List[np.ndarray],
                     chunks: List[str], document_id: int, db_path: str):
    """Store embeddings in database and FAISS index"""
    global _index, _index_to_chunk_id

    if faiss is None:
        raise Exception("FAISS not installed")

    with _lock:
        try:
            if not chunk_ids or not embeddings or not chunks:
                raise ValueError("Empty inputs")

            if len(chunk_ids) != len(embeddings) or len(embeddings) != len(chunks):
                raise ValueError("Length mismatch")

            embedding_dim = None
            for i, emb in enumerate(embeddings):
                if not isinstance(emb, np.ndarray):
                    raise TypeError(f"Embedding {i} is not numpy array")
                if emb.ndim != 1:
                    raise ValueError(f"Embedding {i} is not 1D")
                if embedding_dim is None:
                    embedding_dim = int(len(emb))
                elif len(emb) != embedding_dim:
                    raise ValueError(f"Dimension mismatch at {i}")

            if _index is None:
                initialize_index(db_path, embedding_dim)

            if _index.d != embedding_dim:
                raise ValueError(f"Index dimension {_index.d} != embedding dimension {embedding_dim}")

            embeddings_list = []
            for e in embeddings:
                arr = e.astype(np.float32, copy=False)
                embeddings_list.append(np.ascontiguousarray(arr))

            embeddings_array = np.array(embeddings_list, dtype=np.float32)
            embeddings_array = np.ascontiguousarray(embeddings_array)

            print(f"[INFO] Adding {len(embeddings_array)} embeddings to index")

            start_idx = _index.ntotal
            _index.add(embeddings_array)

            for i, chunk_id in enumerate(chunk_ids):
                _index_to_chunk_id[start_idx + i] = chunk_id

            conn = sqlite3.connect(db_path)
            cursor = conn.cursor()

            from services.embeddings import get_embedding_backend_id
            backend_id = get_embedding_backend_id()

            for chunk_id, embedding in zip(chunk_ids, embeddings):
                emb_blob = embedding.astype(np.float32).tobytes()
                cursor.execute('''
                    UPDATE chunks
                    SET embedding = ?, embedding_backend = ?, embedding_dim = ?
                    WHERE chunk_id = ?
                ''', (emb_blob, backend_id, embedding_dim, chunk_id))

            conn.commit()
            conn.close()

            final_count = _index.ntotal
            print(f"[INFO] Stored {len(chunk_ids)} embeddings. Index size: {final_count}")

        except Exception as e:
            print(f"[ERROR] Failed to store embeddings: {str(e)}")
            import traceback
            traceback.print_exc()
            raise Exception(f"Error storing embeddings: {str(e)}")


def search_similar(query_embedding: np.ndarray, top_k: int = 5,
                   filter_docs: Optional[List[int]] = None, db_path: str = None,
                   query_text: Optional[str] = None) -> List[Dict]:
    """Search for similar chunks using hybrid vector + lexical BM25 scoring."""
    global _index, _index_to_chunk_id

    if faiss is None:
        raise Exception("FAISS not installed")

    with _lock:
        try:
            if not isinstance(query_embedding, np.ndarray):
                raise TypeError("Query embedding must be numpy array")
            if query_embedding.ndim != 1:
                raise ValueError("Query embedding must be 1D")

            if not db_path:
                from flask import current_app
                db_path = current_app.config['DATABASE']

            if _index is None:
                from services.embeddings import get_embedding_dimension
                initialize_index(db_path, get_embedding_dimension())

            if _index.ntotal == 0:
                print("[WARN] Index is empty")
                return []

            if len(query_embedding) != _index.d:
                raise ValueError(f"Dimension mismatch: {len(query_embedding)} vs {_index.d}")

            query_embedding = query_embedding.astype(np.float32)
            query_array = np.array([query_embedding], dtype=np.float32)
            query_array = np.ascontiguousarray(query_array)

            # Pull a broader candidate pool from FAISS so hybrid reranking doesn't miss lexical matches
            search_k = _index.ntotal if (filter_docs or query_text) else min(max(top_k * 3, 10), _index.ntotal)
            distances, indices = _index.search(query_array, search_k)

            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()

            filter_doc_set = set(filter_docs) if filter_docs else None
            candidates = []
            for i, idx in enumerate(indices[0]):
                if idx == -1:
                    continue

                chunk_id = _index_to_chunk_id.get(int(idx))
                if not chunk_id:
                    continue

                cursor.execute('''
                    SELECT c.*, d.filename
                    FROM chunks c
                    JOIN documents d ON c.document_id = d.id
                    WHERE c.chunk_id = ?
                ''', (chunk_id,))

                row = cursor.fetchone()
                if row:
                    doc_id = row['document_id']
                    if filter_doc_set is not None and doc_id not in filter_doc_set:
                        continue

                    distance = float(distances[0][i])
                    vec_sim = 1.0 / (1.0 + distance)
                    cos_sim = max(0.0, 1.0 - distance / 2.0)

                    candidates.append({
                        'chunk_id': chunk_id,
                        'document_id': doc_id,
                        'filename': row['filename'],
                        'content': row['content'],
                        'chunk_index': row['chunk_index'],
                        'vec_sim': vec_sim,
                        'cos_sim': cos_sim,
                    })

            conn.close()

            if not candidates:
                return []

            if not query_text:
                return [
                    {
                        'chunk_id': c['chunk_id'],
                        'document_id': c['document_id'],
                        'filename': c['filename'],
                        'content': c['content'],
                        'chunk_index': c['chunk_index'],
                        'similarity': float(c['vec_sim']),
                    }
                    for c in candidates[:top_k]
                ]

            summary_mode = _is_summary_query(query_text)
            q_keywords = _extract_keywords(query_text)
            q_stems = [_stem_token(k) for k in q_keywords]
            q_clean = " ".join(q_keywords)

            # Compute document frequencies across candidates for IDF weighting
            chunk_token_sets = []
            chunk_stem_lists = []
            df = {s: 0 for s in set(q_stems)}
            for c in candidates:
                toks = _TOKEN_RE.findall((c['content'] or '').lower())
                stems = [_stem_token(t) for t in toks]
                stem_set = set(stems)
                chunk_token_sets.append(set(toks))
                chunk_stem_lists.append(stems)
                for s in df:
                    if s in stem_set:
                        df[s] += 1

            n_docs = len(candidates)
            avg_len = sum(len(s) for s in chunk_stem_lists) / max(n_docs, 1)
            max_idf_sum = sum(
                math.log((n_docs - df[s] + 0.5) / (df[s] + 0.5) + 1.0)
                for s in set(q_stems)
            ) or 1.0

            scored = []
            for c, tok_set, stems in zip(candidates, chunk_token_sets, chunk_stem_lists):
                doc_len = max(len(stems), 1)
                stem_counts = {}
                for st in stems:
                    stem_counts[st] = stem_counts.get(st, 0) + 1

                bm25 = 0.0
                matched_stems = 0
                for kw, st in zip(q_keywords, q_stems):
                    tf = stem_counts.get(st, 0)
                    if tf > 0:
                        matched_stems += 1
                        idf = math.log((n_docs - df[st] + 0.5) / (df[st] + 0.5) + 1.0)
                        denom = tf + 1.5 * (1.0 - 0.5 + 0.5 * (doc_len / max(avg_len, 1.0)))
                        bm25 += idf * ((tf * 2.5) / denom)
                        if kw in tok_set:
                            bm25 += 0.25 * idf

                norm_lexical = min(1.0, bm25 / (max_idf_sum * 1.6)) if q_stems else 0.0
                coverage = matched_stems / max(len(q_stems), 1) if q_stems else 0.0

                content_lower = (c['content'] or '').lower()
                phrase_bonus = 0.2 if (len(q_keywords) >= 2 and q_clean in content_lower) else 0.0

                if summary_mode:
                    intro_bonus = 0.35 if c['chunk_index'] == 0 else (0.18 if c['chunk_index'] == 1 else 0.0)
                    combined = min(0.99, 0.45 * c['vec_sim'] + 0.35 * norm_lexical + intro_bonus + phrase_bonus)
                else:
                    combined = min(0.99, 0.55 * norm_lexical + 0.25 * coverage + 0.25 * c['cos_sim'] + phrase_bonus)

                scored.append({
                    'chunk_id': c['chunk_id'],
                    'document_id': c['document_id'],
                    'filename': c['filename'],
                    'content': c['content'],
                    'chunk_index': c['chunk_index'],
                    'similarity': float(combined),
                    'lexical_coverage': float(coverage),
                    'cos_sim': float(c['cos_sim']),
                })

            scored.sort(key=lambda item: item['similarity'], reverse=True)

            # Reject completely irrelevant results on specific factual queries
            if not summary_mode and scored:
                best = scored[0]
                if best['lexical_coverage'] == 0.0 and best['cos_sim'] < 0.15:
                    return []

            return scored[:top_k]

        except Exception as e:
            print(f"[ERROR] Search failed: {str(e)}")
            import traceback
            traceback.print_exc()
            raise Exception(f"Error searching: {str(e)}")


def delete_document_embeddings(document_id: int, db_path: str):
    """Delete embeddings for a document"""
    global _index, _index_to_chunk_id

    with _lock:
        try:
            conn = sqlite3.connect(db_path)
            cursor = conn.cursor()
            cursor.execute('UPDATE chunks SET embedding = NULL WHERE document_id = ?', (document_id,))
            conn.commit()
            conn.close()

            _index = None
            _index_to_chunk_id.clear()

            from services.embeddings import get_embedding_dimension
            initialize_index(db_path, get_embedding_dimension(), refresh_stale=False)

            print(f"Removed embeddings for document {document_id}")

        except Exception as e:
            print(f"[WARN] Could not delete embeddings: {e}")


def get_vector_db_stats(db_path: str = None) -> Dict:
    """Get vector database statistics"""
    global _index

    with _lock:
        try:
            if _index is None and db_path:
                from services.embeddings import get_embedding_dimension
                initialize_index(db_path, get_embedding_dimension())

            if _index is not None:
                return {
                    'total_vectors': int(_index.ntotal),
                    'dimension': int(_index.d),
                    'index_type': 'FAISS IndexFlatL2 (in-memory)'
                }
        except Exception as e:
            print(f"[ERROR] Error in get_vector_db_stats: {e}")

    return {
        'total_vectors': 0,
        'dimension': 0,
        'index_type': 'Not initialized'
    }


def clear_vector_db(db_path: str):
    """Clear all vectors"""
    global _index, _index_to_chunk_id

    if faiss is None:
        return

    with _lock:
        try:
            conn = sqlite3.connect(db_path)
            cursor = conn.cursor()
            cursor.execute('UPDATE chunks SET embedding = NULL')
            conn.commit()
            conn.close()

            from services.embeddings import get_embedding_dimension
            dimension = get_embedding_dimension()
            _index = faiss.IndexFlatL2(dimension)
            _index_to_chunk_id.clear()

            print("Vector database cleared")
        except Exception as e:
            print(f"[WARN] Could not clear vector database: {e}")
