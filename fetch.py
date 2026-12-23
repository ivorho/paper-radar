"""
Nightly paper fetch for Paper Radar.

Queries OpenAlex once per field and writes data/papers.json. Keeps a first_seen
date per paper so the page can mark what has appeared since the last visit,
which a live query can never know.

Standard library only, so the workflow needs no pip install.
"""

import json
import os
import pathlib
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

# Mirrors the FIELDS list in index.html. IDs are OpenAlex topic
# field/subfield codes; a repeated key means AND.
FIELDS = [
    ("Anything new in bio",   "topics.field.id:11|13|24|28"),
    ("Computational biology", "topics.field.id:17,topics.field.id:13"),
    ("Genetics & genomics",   "topics.subfield.id:1311|1312"),
    ("Cell biology",          "topics.subfield.id:1307"),
    ("Neuroscience",          "topics.field.id:28"),
    ("Immunology",            "topics.subfield.id:2403"),
    ("Cancer",                "topics.subfield.id:1306|2730"),
    ("Microbiology",          "topics.subfield.id:2404|2406"),
    ("Ecology & evolution",   "topics.subfield.id:1105"),
]

WINDOW_DAYS = 30      # how far back each nightly run looks
PER_FIELD = 50        # papers kept per field
OUT = pathlib.Path("data/papers.json")
API = "https://api.openalex.org/works"


def get_json(url, tries=3):
    """GET with retries. 429 means the daily budget is gone — stop, don't hammer."""
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "paper-radar (github actions)"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                raise SystemExit("OpenAlex daily limit reached — no changes written.")
            if attempt == tries - 1:
                raise
        except Exception:
            if attempt == tries - 1:
                raise
        time.sleep(5 * (attempt + 1))


def unpack_abstract(inv):
    """OpenAlex ships abstracts as a word -> positions index. Rebuild the text."""
    if not inv:
        return ""
    words = {}
    for word, positions in inv.items():
        for i in positions:
            words[i] = word
    return " ".join(words[i] for i in sorted(words))


def short_id(url):
    return (url or "").rstrip("/").split("/")[-1]


def normalize(w):
    loc = w.get("primary_location") or {}
    src = loc.get("source") or {}
    topic = w.get("primary_topic") or {}
    return {
        "id": "OA:" + short_id(w.get("id")),
        "title": (w.get("display_name") or "Untitled").rstrip("."),
        "authors": ", ".join(
            a["author"]["display_name"]
            for a in (w.get("authorships") or [])[:15]
            if a.get("author", {}).get("display_name")
        ),
        "venue": src.get("display_name") or ("Preprint" if w.get("type") == "preprint" else ""),
        "date": w.get("publication_date") or str(w.get("publication_year") or ""),
        "cited": w.get("cited_by_count") or 0,
        "oa": bool((w.get("open_access") or {}).get("is_oa")),
        "abstract": unpack_abstract(w.get("abstract_inverted_index")),
        "url": w.get("doi") or loc.get("landing_page_url") or w.get("id"),
        "topicId": short_id(topic.get("id")) if topic else "",
        "topicName": topic.get("display_name") or "",
    }


def fetch_field(name, topic_filter, api_key):
    since = (date.today() - timedelta(days=WINDOW_DAYS)).isoformat()
    filters = ",".join([
        f"from_publication_date:{since}",
        f"to_publication_date:{date.today().isoformat()}",
        "type:article|preprint",
        # Keeps real articles and preprints; drops Zenodo-style data deposits
        # and repository records, which OpenAlex also types as "article" but
        # which carry no version. Verified: removes ~10% junk, keeps bioRxiv.
        "primary_location.version:submittedVersion|acceptedVersion|publishedVersion",
        topic_filter,
    ])
    params = {
        "filter": filters,
        "per_page": str(PER_FIELD),
        "sort": "publication_date:desc",
    }
    if api_key:
        params["api_key"] = api_key
    data = get_json(API + "?" + urllib.parse.urlencode(params))
    papers = [normalize(w) for w in data.get("results", [])]
    print(f"  {name}: {len(papers)} papers (of {data.get('meta', {}).get('count', 0)} matching)")
    return papers


def main():
    api_key = os.environ.get("OPENALEX_API_KEY", "").strip()
    if not api_key:
        print("No OPENALEX_API_KEY set — running on the anonymous allowance.", file=sys.stderr)

    # Carry forward the date each paper was first seen.
    first_seen = {}
    if OUT.exists():
        try:
            old = json.loads(OUT.read_text(encoding="utf-8"))
            for papers in old.get("fields", {}).values():
                for p in papers:
                    if p.get("first_seen"):
                        first_seen[p["id"]] = p["first_seen"]
        except Exception as e:
            print(f"Could not read existing {OUT} ({e}) — starting fresh.", file=sys.stderr)

    today_iso = date.today().isoformat()
    fields = {}
    for name, topic_filter in FIELDS:
        papers = fetch_field(name, topic_filter, api_key)
        for p in papers:
            p["first_seen"] = first_seen.get(p["id"], today_iso)
        fields[name] = papers
        time.sleep(1)   # be a good citizen

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(
        json.dumps(
            {
                "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "window_days": WINDOW_DAYS,
                "fields": fields,
            },
            indent=1,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    print(f"Wrote {OUT} — {sum(len(v) for v in fields.values())} papers across {len(fields)} fields.")


if __name__ == "__main__":
    main()
