from __future__ import annotations

import unittest

from app.infrastructure.embeddings.provider import (
    DeterministicHashEmbeddingProvider,
    LocalSentenceTransformerProvider,
)


class TestEmbeddingProviderIsolation(unittest.TestCase):
    def test_hash_provider_is_explicit_and_dimensioned(self) -> None:
        provider = DeterministicHashEmbeddingProvider(dimensions=384)
        vectors = provider.embed_texts(["dead battery in an underground car park"])
        self.assertEqual(len(vectors), 1)
        self.assertEqual(len(vectors[0]), 384)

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
