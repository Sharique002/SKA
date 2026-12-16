"""
End-to-end tests for the SKA backend using Flask's test client.
Run with: python -m unittest discover -s tests -v
"""
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path

# Add repo root and backend to path
REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "backend"))


class SKABackendTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        os.environ["UPLOAD_FOLDER"] = os.path.join(self.temp_dir.name, "uploads")
        os.environ["DATABASE_PATH"] = os.path.join(self.temp_dir.name, "db", "test.db")
        os.environ["SKA_EMBEDDING_BACKEND"] = "hash"

        import backend.app as app_module
        from services.vectordb import clear_vector_db

        self.app_module = app_module
        self.app = app_module.app
        self.app.config["UPLOAD_FOLDER"] = os.environ["UPLOAD_FOLDER"]
        self.app.config["DATABASE"] = os.environ["DATABASE_PATH"]
        os.makedirs(self.app.config["UPLOAD_FOLDER"], exist_ok=True)
        os.makedirs(os.path.dirname(self.app.config["DATABASE"]), exist_ok=True)

        app_module.init_database()
        clear_vector_db(self.app.config["DATABASE"])
        self.client = self.app.test_client()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_health_and_stats_empty(self):
        resp = self.client.get("/api/health")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertEqual(data["status"], "healthy")
        self.assertEqual(data["database"], "connected")

        stats_resp = self.client.get("/api/admin/stats")
        self.assertEqual(stats_resp.status_code, 200)
        stats = stats_resp.get_json()
        self.assertEqual(stats["total_documents"], 0)
        self.assertEqual(stats["vector_db"]["total_vectors"], 0)

    def test_chunker_preserves_paragraphs_and_overlap(self):
        from services.chunker import chunk_text

        para1 = "Paragraph one explains Python packaging and virtual environments. " * 6
        para2 = "Paragraph two covers FAISS vector search and SQLite metadata storage. " * 6
        text = f"{para1.strip()}\n\n{para2.strip()}"

        chunks = chunk_text(text, chunk_size=350, overlap=80)
        self.assertGreaterEqual(len(chunks), 2)
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 420)

    def test_upload_query_search_inspect_and_delete(self):
        sample_text = (
            "Smart Knowledge Assistant (SKA) uses FAISS for fast vector similarity search.\n\n"
            "Documents can be uploaded in PDF, DOCX, TXT, and Markdown formats. "
            "The release date for version 1.0 was December 12, 2026."
        ).encode("utf-8")

        upload_resp = self.client.post(
            "/api/upload/",
            data={"file": (io.BytesIO(sample_text), "笔记_overview.txt")},
            content_type="multipart/form-data",
        )
        self.assertEqual(upload_resp.status_code, 200)
        upload_data = upload_resp.get_json()
        self.assertTrue(upload_data["success"])
        doc_id = upload_data["document_id"]
        self.assertGreaterEqual(upload_data["num_chunks"], 1)

        # Stats should report real vector count (> 0)
        stats_resp = self.client.get("/api/admin/stats")
        stats = stats_resp.get_json()
        self.assertEqual(stats["total_documents"], 1)
        self.assertGreater(stats["vector_db"]["total_vectors"], 0)
        self.assertEqual(stats["vector_db"]["dimension"], 384)

        # Document details should include chunk content
        details_resp = self.client.get(f"/api/admin/documents/{doc_id}")
        self.assertEqual(details_resp.status_code, 200)
        details = details_resp.get_json()
        self.assertTrue(details["chunks"][0]["content"])

        # RAG query
        query_resp = self.client.post(
            "/api/query/",
            json={"query": "When was version 1.0 released?", "top_k": 3, "filter_docs": [doc_id]},
        )
        self.assertEqual(query_resp.status_code, 200)
        query_data = query_resp.get_json()
        self.assertIn("December 12, 2026", query_data["answer"])
        self.assertGreater(len(query_data["sources"]), 0)

        # Unrelated query should not return bogus irrelevant chunks
        unrelated_resp = self.client.post(
            "/api/query/",
            json={"query": "What is the capital of Mars and quantum banana recipe?", "top_k": 3},
        )
        self.assertEqual(unrelated_resp.status_code, 200)
        unrelated_data = unrelated_resp.get_json()
        self.assertEqual(unrelated_data["confidence"], 0.0)
        self.assertEqual(unrelated_data["sources"], [])

        # Keyword search
        search_resp = self.client.post(
            "/api/query/search",
            json={"keywords": "FAISS", "filter_docs": [doc_id]},
        )
        self.assertEqual(search_resp.status_code, 200)
        search_data = search_resp.get_json()
        self.assertEqual(search_data["total_documents"], 1)

        # Delete document and verify vectors drop back to 0
        del_resp = self.client.delete(f"/api/admin/documents/{doc_id}")
        self.assertEqual(del_resp.status_code, 200)
        stats_after = self.client.get("/api/admin/stats").get_json()
        self.assertEqual(stats_after["total_documents"], 0)
        self.assertEqual(stats_after["vector_db"]["total_vectors"], 0)


if __name__ == "__main__":
    unittest.main()
