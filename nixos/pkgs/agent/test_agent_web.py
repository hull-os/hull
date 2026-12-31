"""agent_web: web search sources and the browser trail as cards (python3 -m unittest test_agent_web)."""
import json
import unittest

import agent_web

SEARCH = """Two programs give researchers API credits.

### 1. AI for Science
* [Overview](https://www.anthropic.com/news/ai-for-science)

Sources (gemini:gemini-3.8-flash):
- anthropic.com: https://www.anthropic.com/news/ai-for-science-program
- claude.com: https://support.claude.com/en/articles/9125743-what-is-the-external-researcher-access-program
- anthropic.com: https://www.anthropic.com/news/ai-for-science-program"""


class Sources(unittest.TestCase):
    def test_the_sources_become_chips_and_the_answer_folds(self):
        c = agent_web.sources_card("research credits", SEARCH, "s1")
        self.assertEqual((c["kind"], c["by"], c["query"]), ("sources", "gemini:gemini-3.8-flash", "research credits"))
        self.assertEqual([s["url"] for s in c["sources"]], ["https://www.anthropic.com/news/ai-for-science-program",
                                                             "https://support.claude.com/en/articles/9125743-what-is-the-external-researcher-access-program"])
        self.assertTrue(c["answer"].startswith("Two programs") and "Sources (" not in c["answer"])

    def test_the_model_hears_them_numbered_like_the_chips(self):
        text = agent_web.for_model(agent_web.sources_card("q", SEARCH, "s"))
        self.assertTrue(text.startswith("Two programs"))
        self.assertIn("[2] claude.com: https://support.claude.com", text)
        self.assertNotIn("[3]", text)   # the repeated link is one chip

    def test_no_sources_no_card(self):
        self.assertIsNone(agent_web.sources_card("x", "web search failed: no model answered (gemini: no key)", "s"))
        self.assertIsNone(agent_web.sources_card("x", "", "s"))

    def test_history_numbers_them(self):
        line = agent_web.line(agent_web.sources_card("q", SEARCH, "s"))
        self.assertIn("[2] claude.com: https://support.claude.com", line)


OPEN = json.dumps({"url": "https://support.claude.com/en/articles/9125743", "title": "What is the External Researcher Access Program? | Claude Help Center", "headings": ["FAQ"]})
FIELDS = json.dumps({"fields": [{"ref": "f0:0", "label": "Your email", "required": True}, {"ref": "f0:1", "label": "Org", "required": False}]})


class Browser(unittest.TestCase):
    def test_each_call_in_words(self):
        s = agent_web.step("browser__browser_open", ['{"url": "https://support.anthropic.com/x"}'], True, OPEN, "1")
        self.assertEqual((s["text"][:27], s["detail"], s["ok"]), ("Opened What is the External", "support.claude.com", True))
        s = agent_web.step("browser__browser_fields", [], True, FIELDS, "2")
        self.assertEqual((s["text"], s["detail"]), ("Read 2 form fields", "1 required"))
        s = agent_web.step("browser__browser_fill", {"args": {"values": {}}}, True, json.dumps({"results": [{"ref": "a", "ok": True}, {"ref": "b", "error": "field is disabled/read-only"}]}), "3")
        self.assertEqual((s["text"], s["ok"]), ("Filled 1 field", True))
        self.assertIn("1 failed", s["detail"])
        s = agent_web.step("browser__browser_scroll", {"to": "bottom"}, True, json.dumps({"scrolled": "bottom"}), "4")
        self.assertEqual(s["text"], "Scrolled to the bottom")

    def test_an_error_is_a_failed_step(self):
        s = agent_web.step("browser__browser_scroll", ['{"args": {"direction": "down"}}'], True, json.dumps({"error": "pass `to` (down/up/top/bottom) or `ref`"}), "5")
        self.assertEqual((s["text"], s["ok"]), ("Scroll", False))
        self.assertIn("pass `to`", s["detail"])
        s = agent_web.step("browser__browser_scroll", [], False, '{\n "error": "pass `to`"\n}', "5b")
        self.assertEqual(s["detail"], "pass `to`")
        s = agent_web.step("browser__browser_open", {"url": "https://x.example"}, False, "refused: no network\nmore", "6")
        self.assertEqual((s["text"], s["detail"]), ("Open x.example", "refused: no network"))

    def test_the_trail_ends_on_the_last_page(self):
        steps = [agent_web.step("browser__browser_open", {"url": "https://a.example"}, True, OPEN, "1"),
                 agent_web.step("browser__browser_fields", [], True, FIELDS, "2")]
        c = agent_web.trail("t", steps)
        self.assertEqual((c["state"], c["url"]), ("running", "https://support.claude.com/en/articles/9125743"))
        self.assertTrue(all("title" not in x for x in c["steps"]))
        self.assertEqual(agent_web.trail("t", steps, "done")["state"], "done")
        bad = [agent_web.step("browser__browser_open", {}, False, "refused", "1")]
        self.assertEqual(agent_web.trail("t", bad, "done")["state"], "failed")
        self.assertIn("✓ Read 2 form fields (1 required)", agent_web.line(c))

    def test_running_step(self):
        s = agent_web.running_step("browser__browser_open", {"url": "https://www.example.org/a"}, "9")
        self.assertEqual((s["text"], s["running"]), ("Open example.org", True))


if __name__ == "__main__":
    unittest.main()
