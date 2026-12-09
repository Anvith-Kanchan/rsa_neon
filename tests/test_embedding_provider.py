from __future__ import annotations

import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.config import Settings
from app.infrastructure.embeddings.provider import (
    DeterministicHashEmbeddingProvider,
    LocalSentenceTransformerProvider,
)


class TestEmbeddingProviderIsolation(unittest.TestCase):

    def test_local_provider_requires_an_immutable_huggingface_revision(self) -> None:
        with patch.dict(os.environ, {"EMBEDDING_MODEL_REVISION": "main"}, clear=False):
            with self.assertRaisesRegex(ValueError, "immutable 40-character Hugging Face commit SHA"):
                Settings.from_env(
                    database_url_override="postgresql+psycopg://user:pass@localhost/db",
                    embedding_provider_override="local",
                )

    def test_hash_provider_is_explicit_and_dimensioned(self) -> None:
        provider = DeterministicHashEmbeddingProvider(dimensions=384)
        vectors = provider.embed_texts(["dead battery in an underground car park"])
        self.assertEqual(len(vectors), 1)
        self.assertEqual(len(vectors[0]), 384)

    def test_local_model_loader_explicitly_disables_remote_code(self) -> None:
        expected_model = object()
        constructor = Mock(return_value=expected_model)
        provider = LocalSentenceTransformerProvider(
            model_name="sentence-transformers/test-model",
            revision="a" * 40,
        )
        fake_module = SimpleNamespace(SentenceTransformer=constructor)
        with patch.dict(sys.modules, {"sentence_transformers": fake_module}):
            loaded = provider._load_model()
        self.assertIs(loaded, expected_model)
        constructor.assert_called_once_with(
            "sentence-transformers/test-model",
            revision="a" * 40,
            trust_remote_code=False,
        )

    def test_local_provider_failure_does_not_change_vector_space(self) -> None:
        provider = LocalSentenceTransformerProvider(
            model_name="sentence-transformers/test-model",
            revision="immutable-test-revision",
            dimensions=384,
        )

        def unavailable_model():
            raise RuntimeError("model download unavailable")

        provider._load_model = unavailable_model
        with self.assertRaisesRegex(RuntimeError, "model download unavailable"):
            provider.embed_texts(["battery failure"])

        self.assertEqual(
            provider.model_name,
            "sentence-transformers/test-model@immutable-test-revision",
        )


if __name__ == "__main__":
    unittest.main()
