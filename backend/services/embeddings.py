"""
Embedding generation service
"""
from collections import Counter
from typing import Iterable, List
import hashlib
import math
import os
import re
import ssl

import numpy as np


# Global model instance
_model = None
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "been", "by", "can", "could",
    "did", "do", "does", "for", "from", "had", "has", "have", "how", "i",
    "in", "is", "it", "its", "may", "might", "of", "on", "or", "shall",
    "should", "that", "the", "their", "there", "these", "they", "this",
    "those", "to", "was", "were", "what", "when", "where", "which", "who",
    "whom", "why", "will", "with", "would", "you", "your"
})


class HashingEmbeddingModel:
    """Small deterministic embedder that keeps Docker builds lightweight."""

    def __init__(self, dimension: int = 384):
        self.dimension = int(dimension)

    def get_sentence_embedding_dimension(self) -> int:
        return self.dimension

    def encode(self, texts: Iterable[str], show_progress_bar: bool = False,
               convert_to_numpy: bool = True):
        embeddings = [self._embed(text) for text in texts]
        result = np.vstack(embeddings).astype(np.float32)
        if convert_to_numpy:
            return result
        return result.tolist()

    def _add_feature(self, vector: np.ndarray, feature: str, weight: float):
        digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
        bucket = int.from_bytes(digest[:4], "little") % self.dimension
        sign = 1.0 if digest[4] & 1 else -1.0
        vector[bucket] += sign * weight

    def _embed(self, text: str) -> np.ndarray:
        tokens = _TOKEN_RE.findall((text or "").lower())
        vector = np.zeros(self.dimension, dtype=np.float32)

        if not tokens:
            return vector

        content_tokens = [tok for tok in tokens if tok not in _STOPWORDS]
        unigram_counts = Counter(tokens)
        for token, count in unigram_counts.items():
            base_weight = 0.2 if token in _STOPWORDS else 1.0
            self._add_feature(vector, f"w:{token}", base_weight * (1.0 + math.log(count)))

        # Use content tokens for bigrams so filler words don't dominate phrases
        bigram_source = content_tokens if len(content_tokens) >= 2 else tokens
        bigram_counts = Counter(f"{left}_{right}" for left, right in zip(bigram_source, bigram_source[1:]))
        for bigram, count in bigram_counts.items():
            self._add_feature(vector, f"b:{bigram}", 0.8 * (1.0 + math.log(count)))

        # Character 4-grams help match morphological variants (e.g., topic/topics)
        for token in set(content_tokens):
            if len(token) >= 5:
                padded = f"<{token}>"
                for i in range(len(padded) - 3):
                    self._add_feature(vector, f"c:{padded[i:i+4]}", 0.3)

        norm = np.linalg.norm(vector)
        if norm > 0:
            vector /= norm

        return vector


def _disable_ssl_verification_for_model_downloads():
    """Optional escape hatch for corporate proxies with self-signed certs."""
    os.environ['CURL_CA_BUNDLE'] = ''
    os.environ['REQUESTS_CA_BUNDLE'] = ''

    import requests
    requests.packages.urllib3.disable_warnings()
    original_session_init = requests.Session.__init__

    def patched_session_init(self, *args, **kwargs):
        original_session_init(self, *args, **kwargs)
        self.verify = False

    requests.Session.__init__ = patched_session_init

    try:
        default_context = ssl.create_default_context()
        default_context.check_hostname = False
        default_context.verify_mode = ssl.CERT_NONE
        ssl._create_default_https_context = ssl._create_unverified_context
    except Exception:
        pass


def get_model():
    """
    Load and cache the embedding model
    """
    global _model
    
    if _model is None:
        backend = get_embedding_backend()

        if backend == 'sentence-transformers':
            try:
                os.environ['HF_HUB_DISABLE_TELEMETRY'] = '1'
                os.environ.setdefault('TRANSFORMERS_OFFLINE', '0')

                if os.getenv('SKA_DISABLE_SSL_VERIFY', '').lower() in {'1', 'true', 'yes'}:
                    _disable_ssl_verification_for_model_downloads()

                from sentence_transformers import SentenceTransformer

                model_name = os.getenv('SKA_SENTENCE_MODEL', 'all-MiniLM-L6-v2')
                print(f"Loading embedding model: {model_name}")
                _model = SentenceTransformer(model_name)
                print("Sentence-transformers model loaded successfully")
            except ImportError as e:
                raise Exception(
                    "sentence-transformers backend requested, but optional ML "
                    "packages are not installed. Install requirements-ml.txt "
                    "or unset SKA_EMBEDDING_BACKEND."
                ) from e
            except Exception as e:
                raise Exception(f"Error loading embedding model: {str(e)}")
        else:
            dimension = int(os.getenv('SKA_EMBEDDING_DIM', '384'))
            _model = HashingEmbeddingModel(dimension)
            print(f"[INFO] Using built-in hashing embeddings ({dimension} dimensions)")
    
    return _model


def get_embedding_backend() -> str:
    """Return the normalized embedding backend name."""
    backend = os.getenv('SKA_EMBEDDING_BACKEND', 'hash').strip().lower()
    if backend in {'sentence-transformers', 'sentence_transformers', 'transformers'}:
        return 'sentence-transformers'
    return 'hash'


def get_embedding_backend_id() -> str:
    """Return a stable identifier for persisted embedding compatibility."""
    backend = get_embedding_backend()
    if backend == 'sentence-transformers':
        model_name = os.getenv('SKA_SENTENCE_MODEL', 'all-MiniLM-L6-v2')
        return f"{backend}:{model_name}"
    dimension = int(os.getenv('SKA_EMBEDDING_DIM', '384'))
    return f"{backend}-v2:{dimension}"


def generate_embeddings(texts: List[str]) -> List[np.ndarray]:
    """
    Generate embeddings for a list of texts

    Args:
        texts: List of text strings to embed

    Returns:
        List of embedding vectors (numpy arrays)
    """
    if not texts:
        return []

    try:
        model = get_model()
        print(f"[INFO] Generating embeddings for {len(texts)} texts...")

        # Process in batches to avoid memory issues
        batch_size = 32
        all_embeddings = []

        for i in range(0, len(texts), batch_size):
            batch = texts[i:i+batch_size]
            batch_num = i//batch_size + 1
            total_batches = (len(texts) + batch_size - 1) // batch_size
            print(f"[INFO] Processing batch {batch_num}/{total_batches}")

            # Generate embeddings for batch
            batch_embeddings = model.encode(batch, show_progress_bar=False, convert_to_numpy=True)

            # batch_embeddings is always 2D: (batch_size, embedding_dim)
            # Convert to list of 1D arrays
            if isinstance(batch_embeddings, np.ndarray):
                if len(batch_embeddings.shape) == 1:
                    # Single embedding case, reshape to 2D then back to list
                    all_embeddings.append(batch_embeddings)
                else:
                    # Multiple embeddings, convert each row to a 1D array
                    all_embeddings.extend([batch_embeddings[j] for j in range(batch_embeddings.shape[0])])
            else:
                raise TypeError(f"Expected numpy array, got {type(batch_embeddings)}")

        print(f"[INFO] Generated {len(all_embeddings)} embeddings with dimension {len(all_embeddings[0]) if all_embeddings else 0}")
        return all_embeddings

    except Exception as e:
        print(f"[ERROR] Embedding generation failed: {str(e)}")
        raise Exception(f"Error generating embeddings: {str(e)}")


def get_embedding_dimension() -> int:
    """
    Get the dimension of the embedding vectors
    
    Returns:
        Dimension size (e.g., 384 for all-MiniLM-L6-v2)
    """
    model = get_model()
    return model.get_sentence_embedding_dimension()
