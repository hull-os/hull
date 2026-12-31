import unittest

import agent_search as s


class Parse(unittest.TestCase):
    def setUp(self):
        self.saved = s._post, s.real_url
        s.real_url = lambda u, timeout=8: u.replace("https://vertexaisearch.cloud.google.com/grounding-api-redirect/", "https://")

    def tearDown(self):
        s._post, s.real_url = self.saved

    def test_gemini_answer_and_its_real_links(self):
        s._post = lambda url, body, headers, timeout=60: ({
            "candidates": [{"content": {"parts": [{"text": "Apply at the form."}]},
                            "groundingMetadata": {"webSearchQueries": ["anthropic research credits"], "groundingChunks": [
                                {"web": {"uri": "https://vertexaisearch.cloud.google.com/grounding-api-redirect/anthropic.com/form", "title": "anthropic.com"}},
                                {"web": {"uri": "https://vertexaisearch.cloud.google.com/grounding-api-redirect/anthropic.com/form", "title": "dup"}}]}}],
            "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5}}, {})
        out, _, usage = s.gemini("k", "m", "q")
        self.assertEqual(out["sources"], [{"title": "anthropic.com", "url": "https://anthropic.com/form"}])
        self.assertEqual(usage, {"prompt_tokens": 10, "completion_tokens": 5})

    def test_groq_compound_sources(self):
        s._post = lambda url, body, headers, timeout=60: ({"choices": [{"message": {"content": "Here.", "executed_tools": [
            {"arguments": '{"query": "x"}', "search_results": {"results": [{"title": "A", "url": "https://a.example"}]}}]}}],
            "usage": {"total_tokens": 3}}, {})
        out, _, _ = s.groq("k", "groq/compound-mini", "q")
        self.assertEqual((out["answer"], out["sources"], out["queries"]), ("Here.", [{"title": "A", "url": "https://a.example"}], ["x"]))

    def test_falls_back_and_says_what_it_tried(self):
        calls = []

        def post(url, body, headers, timeout=60):
            calls.append(url)
            if "googleapis" in url:
                raise s.urllib.error.HTTPError(url, 429, "limit", {}, None)
            return {"choices": [{"message": {"content": "ok", "executed_tools": [
                {"search_results": {"results": [{"url": "https://b.example"}]}}]}}]}, {}
        s._post = post
        r = s.search("q", lambda p: "key", searchers=[("gemini", "g"), ("groq", "c")])
        self.assertEqual(r["by"], "groq:c")
        self.assertIn("gemini:g: HTTP 429", r["tried"])
        r = s.search("q", lambda p: None, searchers=[("gemini", "g")])
        self.assertIn("error", r)


if __name__ == "__main__":
    unittest.main()
