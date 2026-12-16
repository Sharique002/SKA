"""
Query route for handling knowledge queries
"""
import sqlite3
import sys
import time
import traceback
from pathlib import Path

from flask import Blueprint, request, jsonify, current_app

# Ensure services can be imported
backend_dir = Path(__file__).parent.parent
sys.path.insert(0, str(backend_dir))

query_bp = Blueprint('query', __name__)


@query_bp.route('/', methods=['POST'])
def query_knowledge():
    """
    Query the knowledge base
    Accepts: JSON with 'query' field
    Returns: JSON with answer, sources, and confidence
    """
    try:
        start_time = time.time()

        # Get query from request
        data = request.get_json(silent=True)

        if not data or not isinstance(data.get('query'), str):
            print("[ERROR] No query provided in request")
            return jsonify({'error': 'No query provided'}), 400

        query_text = data['query'].strip()
        top_k = data.get('top_k', 5)
        raw_filter_docs = data.get('filter_docs', None)
        filter_docs = None
        if isinstance(raw_filter_docs, list) and len(raw_filter_docs) > 0:
            try:
                filter_docs = [int(doc_id) for doc_id in raw_filter_docs]
            except (TypeError, ValueError):
                return jsonify({'error': 'filter_docs must be a list of integer document IDs'}), 400

        if not query_text or len(query_text) == 0:
            print("[ERROR] Query is empty")
            return jsonify({'error': 'Query cannot be empty'}), 400

        # Validate top_k
        if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 1 or top_k > 50:
            print(f"[WARN] Invalid top_k value: {top_k}, using default 5")
            top_k = 5

        print(f"[INFO] Processing query: '{query_text[:100]}...' with top_k={top_k}")

        try:
            # Step 1: Generate embedding for the query
            print(f"[INFO] Generating embedding for query...")
            from services.embeddings import generate_embeddings
            query_embeddings = generate_embeddings([query_text])

            if not query_embeddings or len(query_embeddings) == 0:
                print("[ERROR] Failed to generate query embedding")
                return jsonify({
                    'error': 'Failed to generate query embedding',
                    'processing_time': time.time() - start_time
                }), 500

            query_embedding = query_embeddings[0]
            print(f"[INFO] Query embedding shape: {query_embedding.shape}")

        except Exception as e:
            print(f"[ERROR] Embedding generation failed: {str(e)}")
            traceback.print_exc()
            return jsonify({
                'error': f'Embedding generation failed: {str(e)}',
                'processing_time': time.time() - start_time
            }), 500

        try:
            # Step 2: Search for similar chunks
            print(f"[INFO] Searching for similar chunks...")
            from services.vectordb import search_similar
            similar_chunks = search_similar(
                query_embedding,
                top_k=top_k,
                filter_docs=filter_docs,
                db_path=current_app.config['DATABASE'],
                query_text=query_text,
            )
            print(f"[INFO] Found {len(similar_chunks)} similar chunks")

        except Exception as e:
            print(f"[ERROR] Search failed: {str(e)}")
            traceback.print_exc()
            return jsonify({
                'error': f'Vector search failed: {str(e)}',
                'processing_time': time.time() - start_time
            }), 500

        if not similar_chunks:
            print("[INFO] No similar chunks found")
            return jsonify({
                'answer': 'I could not find relevant information to answer your query. Please try rephrasing or upload more documents.',
                'sources': [],
                'confidence': 0.0,
                'processing_time': time.time() - start_time
            }), 200

        try:
            # Step 3: Generate answer using RAG
            print(f"[INFO] Generating answer from {len(similar_chunks)} chunks...")
            from services.rag import generate_answer
            answer, confidence = generate_answer(query_text, similar_chunks)
            print(f"[INFO] Answer generated with confidence: {confidence:.2f}")

        except Exception as e:
            print(f"[ERROR] Answer generation failed: {str(e)}")
            traceback.print_exc()
            return jsonify({
                'error': f'Answer generation failed: {str(e)}',
                'processing_time': time.time() - start_time
            }), 500

        # Prepare sources with safety checks
        sources = []
        for chunk in similar_chunks:
            try:
                source_item = {
                    'document_id': chunk.get('document_id'),
                    'filename': chunk.get('filename', 'Unknown'),
                    'content': chunk['content'][:300] + '...' if len(chunk.get('content', '')) > 300 else chunk.get('content', ''),
                    'similarity': float(chunk.get('similarity', 0.0))
                }
                sources.append(source_item)
            except Exception as e:
                print(f"[WARN] Error processing source: {str(e)}")
                continue

        processing_time = time.time() - start_time
        print(f"[INFO] Query processing completed in {processing_time:.2f}s")

        return jsonify({
            'answer': answer,
            'sources': sources,
            'confidence': float(confidence),
            'processing_time': processing_time,
            'num_sources': len(similar_chunks)
        }), 200

    except Exception as e:
        print(f"[ERROR] Query processing failed: {str(e)}")
        traceback.print_exc()
        return jsonify({
            'error': f'Unexpected error: {str(e)}',
            'processing_time': time.time() - start_time if 'start_time' in locals() else 0
        }), 500


@query_bp.route('/search', methods=['POST'])
def search_documents():
    """
    Search for documents containing specific keywords
    Accepts: JSON with 'keywords' field (and optional 'filter_docs')
    Returns: JSON with matching documents
    """
    try:
        data = request.get_json(silent=True)

        if not data or not isinstance(data.get('keywords'), str):
            return jsonify({'error': 'No keywords provided'}), 400

        keywords = data['keywords'].strip()
        if not keywords:
            return jsonify({'error': 'Keywords cannot be empty'}), 400

        raw_filter_docs = data.get('filter_docs', None)
        filter_docs = None
        if isinstance(raw_filter_docs, list) and len(raw_filter_docs) > 0:
            try:
                filter_docs = [int(doc_id) for doc_id in raw_filter_docs]
            except (TypeError, ValueError):
                return jsonify({'error': 'filter_docs must be a list of integer document IDs'}), 400

        db_path = current_app.config['DATABASE']

        # Exact/substring SQLite matches first
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()

        terms = [t for t in keywords.lower().split() if len(t) >= 2] or [keywords.lower()]
        where_clauses = ["LOWER(c.content) LIKE ?" for _ in terms]
        params = [f"%{term}%" for term in terms]

        sql = f'''
            SELECT c.chunk_id, c.document_id, c.content, c.chunk_index, d.filename
            FROM chunks c
            JOIN documents d ON c.document_id = d.id
            WHERE ({' OR '.join(where_clauses)})
        '''
        if filter_docs:
            placeholders = ','.join('?' for _ in filter_docs)
            sql += f' AND c.document_id IN ({placeholders})'
            params.extend(filter_docs)
        sql += ' LIMIT 25'

        cursor.execute(sql, params)
        exact_rows = cursor.fetchall()
        conn.close()

        # Vector search for semantic matches
        from services.embeddings import generate_embeddings
        keyword_embedding = generate_embeddings([keywords])[0]
        from services.vectordb import search_similar
        vector_results = search_similar(
            keyword_embedding, top_k=10, filter_docs=filter_docs, db_path=db_path
        )

        # Merge exact and vector results without duplicate chunks
        doc_results = {}
        seen_chunks = set()

        def add_match(doc_id, filename, chunk_id, content, similarity):
            if chunk_id in seen_chunks:
                return
            seen_chunks.add(chunk_id)
            if doc_id not in doc_results:
                doc_results[doc_id] = {
                    'document_id': doc_id,
                    'filename': filename or 'Unknown',
                    'matches': []
                }
            snippet = content[:220] + '...' if len(content) > 220 else content
            doc_results[doc_id]['matches'].append({
                'chunk_id': chunk_id,
                'content': snippet,
                'similarity': float(similarity)
            })

        for row in exact_rows:
            content_lower = row['content'].lower()
            matched_terms = sum(1 for t in terms if t in content_lower)
            exact_score = min(0.95, 0.65 + 0.3 * (matched_terms / len(terms)))
            add_match(row['document_id'], row['filename'], row['chunk_id'], row['content'], exact_score)

        for result in vector_results:
            add_match(
                result['document_id'],
                result.get('filename', 'Unknown'),
                result['chunk_id'],
                result['content'],
                result.get('similarity', 0.0)
            )

        return jsonify({
            'results': list(doc_results.values()),
            'total_documents': len(doc_results)
        }), 200

    except Exception as e:
        return jsonify({'error': str(e)}), 500
