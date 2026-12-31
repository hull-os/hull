"""Web search with models that have web access (docs/local-agent.md → Web search).

Runs inside the agent service, which alone opens the owner's key files: `web-search` (bin) and the agent's own tool
reach it through the socket op `search`. Each provider is a model that searches the web itself and says where it
looked: Gemini with Google Search grounding, then Groq's compound models (built-in web search). The first that answers
with sources wins; each request is counted in the usage file like the agent's other cloud calls.
"""
import json
import urllib.error
import urllib.request

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
# best first; a model that refuses (no grounding on its tier, its limit) hands over to the next
SEARCHERS = [("gemini", "gemini-3.8-flash"), ("gemini", "gemini-3.7-flash"), ("groq", "groq/compound-mini"),
             ("groq", "groq/compound")]
ASK = ("Search the web and answer from what you find. Give the exact page links that matter (official pages first), "
       "and say plainly when something could not be found. Question: ")
UA = "local-agent/1"   # Cloudflare in front of Groq refuses Python's own User-Agent


def _post(url, body, headers, timeout=60):
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "User-Agent": UA, **headers})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read()), dict(r.headers)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def real_url(url, timeout=8):
    """Gemini's sources are redirect links (vertexaisearch…/grounding-api-redirect/…): the page they lead to."""
    if "grounding-api-redirect" not in url:
        return url
    try:
        urllib.request.build_opener(_NoRedirect).open(urllib.request.Request(url, method="HEAD",
                                                                             headers={"User-Agent": UA}), timeout=timeout)
    except urllib.error.HTTPError as e:
        if e.code in (301, 302, 303, 307, 308) and e.headers.get("Location"):
            return e.headers["Location"]
    except OSError:
        pass
    return url


def gemini(key, model, query):
    data, headers = _post(GEMINI_URL.format(model=model),
                          {"contents": [{"parts": [{"text": ASK + query}]}], "tools": [{"google_search": {}}]},
                          {"x-goog-api-key": key})
    cand = (data.get("candidates") or [{}])[0]
    text = "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts") or [])
    meta = cand.get("groundingMetadata") or {}
    sources, seen = [], set()
    for ch in meta.get("groundingChunks") or []:
        w = ch.get("web") or {}
        url = real_url(w.get("uri") or "")
        if url and url not in seen:
            seen.add(url)
            sources.append({"title": w.get("title") or url, "url": url})
    u = data.get("usageMetadata") or {}
    usage = {"prompt_tokens": u.get("promptTokenCount", 0), "completion_tokens": u.get("candidatesTokenCount", 0)}
    return {"answer": text.strip(), "sources": sources, "queries": meta.get("webSearchQueries") or []}, headers, usage


def groq(key, model, query):
    data, headers = _post(GROQ_URL, {"model": model, "messages": [{"role": "user", "content": ASK + query}]},
                          {"Authorization": f"Bearer {key}"})
    msg = ((data.get("choices") or [{}])[0]).get("message") or {}
    sources, seen, queries = [], set(), []
    for t in msg.get("executed_tools") or []:
        if t.get("arguments"):
            try:
                queries.append(json.loads(t["arguments"]).get("query") or "")
            except (ValueError, AttributeError):
                pass
        for r in ((t.get("search_results") or {}).get("results") or []):
            if r.get("url") and r["url"] not in seen:
                seen.add(r["url"])
                sources.append({"title": r.get("title") or r["url"], "url": r["url"]})
    return ({"answer": (msg.get("content") or "").strip(), "sources": sources, "queries": [q for q in queries if q]},
            headers, data.get("usage") or {})


def search(query, key_for, record=None, searchers=None):
    """query → {answer, sources: [{title, url}], queries, by} or {error, tried}. key_for(provider) → key or None (the
    service's own key reader); record(name, provider, headers, usage, status) counts each request."""
    tried = []
    for provider, model in searchers or SEARCHERS:
        key = key_for(provider)
        name = f"{provider}:{model}"
        if not key:
            tried.append(f"{name}: no key")
            continue
        try:
            out, headers, usage = (gemini if provider == "gemini" else groq)(key, model, query)
            if record:
                record(name, provider, headers, usage, 200)
        except urllib.error.HTTPError as e:
            if record:
                record(name, provider, dict(e.headers or {}), None, e.code)
            tried.append(f"{name}: HTTP {e.code}")
            continue
        except (OSError, ValueError) as e:
            tried.append(f"{name}: {type(e).__name__}: {str(e)[:120]}")
            continue
        if out["answer"] and out["sources"]:
            return {**out, "by": name, **({"tried": tried} if tried else {})}
        tried.append(f"{name}: " + ("no sources" if out["answer"] else "no answer"))
    return {"error": "no model with web access answered with sources", "tried": tried}


def text(r):
    """A search result as plain text (for the model and the terminal)."""
    if r.get("error"):
        return f"web search failed: {r['error']} ({'; '.join(r.get('tried', []))})"
    lines = [r["answer"], "", f"Sources ({r['by']}):"]
    lines += [f"- {s['title']}: {s['url']}" for s in r["sources"][:12]]
    return "\n".join(lines)
