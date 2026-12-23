"""Crustdata: live news search and article fetch for director screening.

Crustdata has no GST or CIN fields, so it is never the source for registry
facts. Responses are validated: a search must report success and carry a
results list, otherwise it is a failed search, never an empty one.

    POST /web/search/live   {"query", "sources": ["news"], "location": "IN"}   1 credit per page
    POST /web/enrich/live   {"urls": [url]}  -> JSON array of {success, url, timestamp, title, content}

Verified live on 22 Nov 2026 (responses saved under tests/fixtures/):
- Search only "news". Mixing in "web" let forum and social pages crowd the news
  out of the few results returned.
- Do NOT send start_date. With it, news searches returned 0 results; without it,
  the expected articles. Results carry no publication date anyway, so the lookback
  window is applied to the date read from the fetched article (vc/sources/article.py).
- News URLs are often Google redirect links (www.google.com/goto?url=...). The fetch
  endpoint follows them and returns the real article.
- Fetched "content" is the full HTML of the page.
"""
import os

from ..caller import CallFailed


class Crustdata:
    def __init__(self, caller, cfg):
        self.c, self.cfg = caller, cfg
        s = cfg["sources"]["crustdata"]
        self.base = s["base_url"].rstrip("/")
        self.headers = {"authorization": f"Bearer {os.environ.get(s['api_key_env'], '')}",
                        "x-api-version": s["api_version"], "content-type": "application/json"}
        self.credit = cfg["costs"]["crustdata_credit_inr"]
        # Live search took 5 to 21+ seconds on 22 Nov, so it gets a longer limit than the GST lookup.
        self.timeout = s.get("timeout_seconds")

    def web_search(self, job_id, query, sources=None, location="IN", **_ignored):
        """Live search. `sources` defaults to config [screening].search_sources (news only)."""
        sources = list(sources or self.cfg["screening"].get("search_sources", ["news"]))
        body = {"query": query, "sources": sources, "location": location}
        resp = self.c.call(job_id, "crustdata.web_search", self.cfg["costs"]["crustdata_web_search_credits"] * self.credit,
                           "POST", self.base + "/web/search/live", self.headers, body, timeout=self.timeout)
        b = resp.body
        if not isinstance(b, dict) or b.get("success") is False or not isinstance(b.get("results"), list):
            raise CallFailed("crustdata.web_search: unexpected response shape or success=false")
        failed = (b.get("metadata") or {}).get("failed_pages") or []
        resp.partial = bool(failed)
        return resp

    def fetch(self, job_id, url):
        """Fetch one page. The response is a list with one entry per URL (order not guaranteed)."""
        return self.c.call(job_id, "crustdata.web_fetch", self.cfg["costs"]["crustdata_web_fetch_credits"] * self.credit,
                           "POST", self.base + "/web/enrich/live", self.headers, {"urls": [url]},
                           timeout=self.timeout)
