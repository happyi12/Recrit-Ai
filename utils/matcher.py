"""
Semantic Skill Matching (Sentence-BERT) + ATS Score + Skill Gap Analysis
-------------------------------------------------------------------------
Loads a Sentence-BERT model once (singleton) and exposes:
  - semantic_similarity(text_a, text_b)      -> float 0..1
  - ats_score(resume, job)                   -> dict with sub-scores
  - skill_gap(resume_skills, jd_skills)      -> dict
"""
import os

from .skills_data import SKILL_TO_CATEGORY


_MODEL = None
_MODEL_LOAD_FAILED = False
MODEL_NAME = "all-MiniLM-L6-v2"  # lightweight Sentence-BERT, 384-dim




def get_model():
    """Lazily load Sentence-BERT. If it can't be downloaded (no internet /
    first run without cached weights), fall back to TF-IDF similarity so
    the app keeps working instead of crashing."""
    global _MODEL, _MODEL_LOAD_FAILED
    if os.environ.get("SENTENCE_TRANSFORMER_ENABLED", "true").strip().lower() in {
        "0", "false", "no", "off"
    }:
        if not _MODEL_LOAD_FAILED:
            print("[matcher] Sentence-BERT disabled by configuration; using TF-IDF similarity.")
        _MODEL_LOAD_FAILED = True
        return None
    if _MODEL is None and not _MODEL_LOAD_FAILED:
        try:
            from sentence_transformers import SentenceTransformer
            _MODEL = SentenceTransformer(MODEL_NAME)
        except Exception as e:
            print(f"[matcher] Could not load Sentence-BERT ({e}). "
                  f"Falling back to TF-IDF similarity. Fix internet access "
                  f"or pre-download the model to use real BERT embeddings.")
            _MODEL_LOAD_FAILED = True
    return _MODEL




def _tfidf_similarity(text_a: str, text_b: str) -> float:
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics.pairwise import cosine_similarity
    vect = TfidfVectorizer(stop_words="english")
