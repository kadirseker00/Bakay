"""Deneyde bütçe, kaynak genişlemesi ve etiket sızıntısı için kontroller."""
import unittest

from app.rag.retrieval import LexicalIndex
from evaluation.iccde_study import bounded_hits, evidence_metrics, prompt_for, rankings, summary


class StudyTests(unittest.TestCase):
    def setUp(self):
        self.index = LexicalIndex([
            {"id": "ug::0::a", "document": "ug", "title": "Lisans Yönetmeliği",
             "text": "Ders saydırma: AKTS ve içerik uygunluğu gerekir."},
            {"id": "pg::0::b", "document": "pg", "title": "Lisansüstü Yönetmeliği",
             "text": "Ders saydırma: başka bir lisansüstü hüküm."},
        ])

    def test_scope_ablation_uses_identical_candidate_lists(self):
        result = rankings(self.index, "Yüksek lisans ders saydırma", ["ug::0::a", "pg::0::b"],
                          ["ug::0::a", "pg::0::b"])
        self.assertEqual(result["rrf"][0], "ug::0::a")
        self.assertEqual(result["rrf_scope"][0], "pg::0::b")
        self.assertEqual(result["rrf"], result["rrf_window"])
        self.assertEqual(result["rrf_scope"], result["rrf_scope_window"])

    def test_budget_caps_total_source_text_and_records_omissions(self):
        hits, budget = bounded_hits(self.index, ["ug::0::a", "pg::0::b"], max_chars=12)
        self.assertEqual(sum(len(h["context_text"]) for h in hits), 12)
        self.assertEqual(len(budget["truncated_ids"]), 2)
        with self.assertRaises(ValueError):
            bounded_hits(self.index, [], max_chars=0)

    def test_expansion_carries_condition_but_keeps_raw_hit(self):
        index = LexicalIndex([
            {"id": "ug::0::a", "document": "ug", "title": "Lisans Yönetmeliği",
             "text": "Ders saydırmada uygunluk zorunludur ve"},
            {"id": "ug::1::b", "document": "ug", "title": "Lisans Yönetmeliği",
             "text": "içerik eşleşmesi gerekir."},
        ])
        plain, _ = bounded_hits(index, ["ug::0::a"])
        expanded, _ = bounded_hits(index, ["ug::0::a"], expand=True)
        query = {"citations": [{"evidence_id": "u", "quote": "içerik eşleşmesi gerekir."}]}
        sources, units = {"s": {"path": "ug"}}, {"u": {"source_id": "s"}}
        self.assertEqual(evidence_metrics(query, plain, sources, units)["ranks"], [None])
        self.assertEqual(evidence_metrics(query, expanded, sources, units)["ranks"], [1])
        self.assertNotIn("içerik eşleşmesi", expanded[0]["text"])
        self.assertIn("içerik eşleşmesi", expanded[0]["context_text"])

    def test_prompt_does_not_include_review_fields(self):
        hits, _ = bounded_hits(self.index, ["ug::0::a"])
        hits[0].update(answer="GİZLİ_CEVAP", required_points=["GİZLİ_KOŞUL"],
                       forbidden_claims=["GİZLİ_ETİKET"])
        prompt = prompt_for("Ders saydırma nedir?", hits)
        self.assertIn("AKTS", prompt)
        for value in ("GİZLİ_CEVAP", "GİZLİ_KOŞUL", "GİZLİ_ETİKET"):
            self.assertNotIn(value, prompt)

    def test_unanswerable_cases_do_not_inflate_retrieval_denominator(self):
        common = {"ranks": [1], "full_quotes_found_at_5": [True],
                  "source_chars": 20, "truncated_ids": []}
        result = summary([{**common, "behavior": "answer"},
                          {**common, "behavior": "clarify"},
                          {**common, "behavior": "abstain"}])
        self.assertEqual(result["n_answer_queries"], 1)
        self.assertEqual(result["all_full_quotes_at_5"], 1)

    def test_short_quote_requires_same_document(self):
        query = {"citations": [{"evidence_id": "u", "quote": "CC gerekir."}]}
        hits = [{"document": "wrong", "text": "CC gerekir."}]
        result = evidence_metrics(query, hits, {"s": {"path": "right"}},
                                  {"u": {"source_id": "s"}})
        self.assertEqual(result["ranks"], [None])
        self.assertEqual(result["full_quotes_found_at_5"], [False])


if __name__ == "__main__":
    unittest.main()
