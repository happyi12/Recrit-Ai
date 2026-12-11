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
    try:
        tfidf = vect.fit_transform([text_a, text_b])
        return float(cosine_similarity(tfidf[0], tfidf[1])[0][0])
    except ValueError:
        return 0.0


def semantic_similarity(text_a: str, text_b: str) -> float:
    model = get_model()
    if model is None:
        return max(0.0, min(1.0, _tfidf_similarity(text_a, text_b)))
    from sentence_transformers import util
    emb = model.encode([text_a, text_b], convert_to_tensor=True, normalize_embeddings=True)
    score = util.cos_sim(emb[0], emb[1]).item()
    # cos sim in [-1,1] -> clamp/scale to [0,1]
    return max(0.0, min(1.0, (score + 1) / 2 if score < 0 else score))


def skill_overlap_score(resume_skills: list, jd_skills: list) -> float:
    if not jd_skills:
        return 1.0
    resume_set = {str(skill).strip().lower() for skill in resume_skills if str(skill).strip()}
    jd_set = {str(skill).strip().lower() for skill in jd_skills if str(skill).strip()}
    return len(resume_set & jd_set) / len(jd_set) if jd_set else 1.0


def skill_gap(resume_skills: list, jd_skills: list) -> dict:
    resume_set = {str(skill).strip().lower() for skill in resume_skills if str(skill).strip()}
    jd_set = {str(skill).strip().lower() for skill in jd_skills if str(skill).strip()}
    matched = sorted(resume_set & jd_set)
    missing = sorted(jd_set - resume_set)
    extra = sorted(resume_set - jd_set)

    missing_by_category = {}
    for s in missing:
        cat = SKILL_TO_CATEGORY.get(s, "Other")
        missing_by_category.setdefault(cat, []).append(s)

    return {
        "matched_skills": matched,
        "missing_skills": missing,
        "extra_skills": extra,
        "missing_by_category": missing_by_category,
        "match_percentage": round(100 * len(matched) / len(jd_set), 1) if jd_set else 100.0,
    }


def compute_ats_score(resume_text: str, resume_skills: list, jd_text: str, jd_skills: list,
                       experience_years: float = 0.0, required_experience: float = 0.0,
                       resume_education: list = None, job_education: list = None) -> dict:
    """
    Score job-related qualifications using base weights of 40% semantic,
    40% skills, and 20% experience, normalized over requirements present.
    Raw resume and job text remain accepted for compatibility, but are excluded
    from semantic comparison to avoid using personal attributes.
    """
    resume_skills_set = sorted({str(skill).strip().lower() for skill in resume_skills if str(skill).strip()})
    jd_skills_set = sorted({str(skill).strip().lower() for skill in jd_skills if str(skill).strip()})
    resume_education_set = sorted({
        str(item).strip().lower() for item in (resume_education or []) if str(item).strip()
    })
    job_education_set = sorted({
        str(item).strip().lower() for item in (job_education or []) if str(item).strip()
    })
    candidate_features = []
    job_features = []
    if jd_skills_set:
        skill_requirement = "Required skills: " + ", ".join(jd_skills_set)
        job_features.append(skill_requirement)
        semantic_job_features = [skill_requirement]
        if resume_skills_set:
            candidate_features.append("Relevant skills: " + ", ".join(resume_skills_set))
    else:
        semantic_job_features = []
    if job_education_set:
        education_requirement = "Required education: " + ", ".join(job_education_set)
        job_features.append(education_requirement)
        semantic_job_features.append(education_requirement)
        if resume_education_set:
            candidate_features.append("Relevant education: " + ", ".join(resume_education_set))
    if required_experience > 0:
        job_features.append(f"Minimum relevant experience: {required_experience:g} years")

    if not job_features:
        return {
            "ats_score": 0.0,
            "semantic_score": 0.0,
            "keyword_score": 0.0,
            "experience_score": 0.0,
            "verdict": "No requirements specified",
            "scoring_available": False,
            "scoring_weights": {},
            "scoring_version": "qualifications-v2",
        }

    active_components = []
    sem_score = None
    if semantic_job_features:
        sem_score = semantic_similarity("; ".join(candidate_features), "; ".join(semantic_job_features)) \
            if candidate_features else 0.0
        active_components.append(("semantic", 0.40, sem_score))
    kw_score = skill_overlap_score(resume_skills, jd_skills) if jd_skills_set else None
    if kw_score is not None:
        active_components.append(("skills", 0.40, kw_score))
    exp_score = None
    if required_experience > 0:
        exp_score = min(1.0, max(0.0, experience_years) / required_experience)
        active_components.append(("experience", 0.20, exp_score))

    active_weight = sum(weight for _, weight, _ in active_components)
    final = sum(weight * score for _, weight, score in active_components) / active_weight
    final_pct = round(final * 100, 1)
    scoring_weights = {
        component: round(weight * 100 / active_weight, 1)
        for component, weight, _ in active_components
    }

    return {
        "ats_score": final_pct,
        "semantic_score": round(sem_score * 100, 1) if sem_score is not None else None,
        "keyword_score": round(kw_score * 100, 1) if kw_score is not None else None,
        "experience_score": round(exp_score * 100, 1) if exp_score is not None else None,
        "verdict": _verdict(final_pct),
        "scoring_available": True,
        "scoring_weights": scoring_weights,
        "scoring_version": "qualifications-v2",
    }


def _verdict(score: float) -> str:
    if score >= 80:
        return "Excellent Match"
    if score >= 65:
        return "Strong Match"
    if score >= 45:
        return "Moderate Match"
    return "Weak Match"


def rank_candidates(candidates: list) -> list:
    """Sort scored candidates by ATS score and leave candidates without criteria unranked."""
    ranked = sorted(
        (candidate for candidate in candidates
         if candidate.get("verdict") != "No requirements specified"
         and candidate.get("scoring_version") != "legacy"),
        key=lambda candidate: candidate["ats_score"],
        reverse=True,
    )
    unranked = [
        candidate for candidate in candidates
        if candidate.get("verdict") == "No requirements specified"
        or candidate.get("scoring_version") == "legacy"
    ]
    for i, c in enumerate(ranked, start=1):
        c["rank"] = i
    for candidate in unranked:
        candidate["rank"] = None
    return ranked + unranked
