import numpy as np

from pipeline import build_embeddings as be


def test_vector_literal() -> None:
    assert be.vector_literal(np.array([0.5, -0.25, 1e-8], dtype=np.float32)) == "[0.5,-0.25,1e-08]"


def test_cache_reorders_and_requires_all_ids(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(be, "EMB_DIR", tmp_path)
    vectors = np.array([[1.0, 0.0], [0.0, 1.0], [0.6, 0.8]], dtype=np.float32)
    be.save_cache("bge-m3", "full", ["A", "B", "C"], vectors)
    got = be.load_cache("bge-m3", "full", ["C", "A"])
    assert got.tolist() == [vectors[2].tolist(), vectors[0].tolist()]
    assert be.load_cache("bge-m3", "full", ["A", "D"]) is None
    assert be.load_cache("bge-m3", "name", ["A"]) is None


def test_only_tables_without_a_vector_are_computed(tmp_path, monkeypatch) -> None:
    tables = [{"tbl_id": t, "survey_name": "조사", "table_name": t} for t in ("A", "B", "C")]
    docs = [be.build(t, "full") for t in tables]
    stored = {
        "A": (docs[0], np.array([1.0, 0.0], dtype=np.float32)),
        "B": ("예전 문서", np.array([0.0, 1.0], dtype=np.float32)),
    }
    asked = []

    def embed(model, texts):
        asked.extend(texts)
        return np.full((len(texts), 2), 0.5, dtype=np.float32)

    monkeypatch.setattr(be, "EMB_DIR", tmp_path)
    monkeypatch.setattr(be, "stored_vectors", lambda url, model, preset: stored)
    monkeypatch.setattr(be, "embed", embed)
    _, vectors, _ = be.vectors_for(tables, "bge-m3", "full", "url")
    assert asked == docs[1:]
    assert vectors.tolist() == [[1.0, 0.0], [0.5, 0.5], [0.5, 0.5]]
