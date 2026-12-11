import os
import unittest
from unittest.mock import patch

from utils.matcher import compute_ats_score, get_model, rank_candidates, skill_gap


class MatcherTests(unittest.TestCase):
    def test_sentence_transformer_can_be_disabled_by_configuration(self):
        with patch.dict(os.environ, {"SENTENCE_TRANSFORMER_ENABLED": "false"}):
            with patch("utils.matcher._MODEL", None):
                with patch("utils.matcher._MODEL_LOAD_FAILED", False):
                    with patch(
                        "builtins.__import__",
                        side_effect=AssertionError("unexpected model import"),
                    ):
                        self.assertIsNone(get_model())

    def test_scoring_uses_only_job_related_features(self):
        with patch("utils.matcher.semantic_similarity", return_value=0.8) as similarity:
            result = compute_ats_score(
                resume_text="Personal name, age, gender, religion, and address",
                resume_skills=["Python"],
                jd_text="Protected traits and unrelated personal requirements",
                jd_skills=["python"],
                experience_years=2,
                required_experience=2,
                resume_education=["Bachelor"],
                job_education=["Bachelor"],
            )

        candidate_features, job_features = similarity.call_args.args
        self.assertNotIn("Personal name", candidate_features)
        self.assertNotIn("gender", candidate_features.lower())
        self.assertNotIn("Protected traits", job_features)
        self.assertIn("python", candidate_features)
        self.assertIn("bachelor", job_features)
        self.assertEqual(result["ats_score"], 92.0)

    def test_absent_requirements_are_neutral_not_a_penalty(self):
        with patch("utils.matcher.semantic_similarity") as similarity:
            result = compute_ats_score(
                resume_text="",
                resume_skills=[],
                jd_text="",
                jd_skills=[],
            )

        similarity.assert_not_called()
        self.assertEqual(result["ats_score"], 0.0)
        self.assertFalse(result["scoring_available"])
        self.assertEqual(result["verdict"], "No requirements specified")
        self.assertEqual(skill_gap([], [])["match_percentage"], 100.0)

    def test_candidates_without_requirements_are_not_ranked(self):
        candidates = [
            {"id": 1, "ats_score": 0, "verdict": "No requirements specified"},
            {"id": 2, "ats_score": 70, "verdict": "Strong Match"},
        ]

        ranked = rank_candidates(candidates)

        self.assertEqual(ranked[0]["id"], 2)
        self.assertEqual(ranked[0]["rank"], 1)
        self.assertEqual(ranked[1]["rank"], None)

    def test_legacy_scores_are_not_compared_with_current_scores(self):
        ranked = rank_candidates([
            {"id": 1, "ats_score": 99, "verdict": "Excellent Match", "scoring_version": "legacy"},
            {"id": 2, "ats_score": 70, "verdict": "Strong Match", "scoring_version": "qualifications-v2"},
        ])

        self.assertEqual(ranked[0]["id"], 2)
        self.assertEqual(ranked[0]["rank"], 1)
        self.assertEqual(ranked[1]["id"], 1)
        self.assertIsNone(ranked[1]["rank"])

    def test_only_applicable_score_components_affect_the_final_score(self):
        with patch("utils.matcher.semantic_similarity") as similarity:
            result = compute_ats_score(
                resume_text="",
                resume_skills=[],
                jd_text="",
                jd_skills=[],
                experience_years=2,
                required_experience=4,
            )

        similarity.assert_not_called()
        self.assertEqual(result["ats_score"], 50.0)
        self.assertIsNone(result["semantic_score"])
        self.assertIsNone(result["keyword_score"])
        self.assertEqual(result["scoring_weights"], {"experience": 100.0})


if __name__ == "__main__":
    unittest.main()
