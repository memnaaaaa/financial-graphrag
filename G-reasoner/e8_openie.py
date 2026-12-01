"""E8, step 1: OpenIE over every chunk with Gemini, the way gfmrag builds its own graph.

E8 asks whether it matters how the graph is built: our structured graph (fin10k_v1: XBRL Values, Exhibit 21,
LLM relations) against the graph G-reasoner's library builds from the same 10-K text on its own. gfmrag
builds that graph with HippoRAG-style OpenIE, two LLM calls per passage:
  1. NER: "extract named entities from the paragraph"        -> {"named_entities": [...]}
  2. OpenIE: "turn the paragraph + its entities into triples" -> {"triples": [[head, relation, tail], ...]}
Then it links similar entity names ("equivalent" edges) and adds entity -is_mentioned_in-> passage edges
(e8_build_graph.py runs that part with gfmrag's own KGConstructor).

gfmrag only calls OpenAI-style APIs (its "openai" backend accepts model names starting with "gpt-"), and the
project uses Gemini, so this script makes the two calls itself with **gfmrag 2.0.0's prompts, copied
unchanged** (graph_index_construction/openie_extraction_instructions.py, adapted from HippoRAG) and writes
gfmrag's own cache format (`openie_results.jsonl`: passage, extracted_entities, extracted_triples, title).
KGConstructor finds that cache and makes no LLM calls.

Differences from gfmrag's defaults, on purpose:
  - Gemini (gemini-3.5-flash-lite, JSON output with a schema; default "minimal" thinking) instead of gpt-4o-mini.
    gfmrag asks for temperature 0; Gemini 3.5+ ignores sampling parameters, so answers are not guaranteed to be
    identical between runs (the saved results are what the graph is built from)
  - the passage is the chunk text without the title line (gfmrag's add_title=True would prepend the chunk id,
    e.g. "JNJ_FY2025_ITEM7_0032", which is not a real title; every chunk already starts with a header line
    naming the company, fiscal year and section)
  - NER may answer with up to 1,024 tokens (gfmrag: 300), so long table chunks are not cut mid-JSON

Resumable: one line is appended per finished chunk, and a rerun skips chunks already done. At the daily
free-tier limit the script stops; run the same command again later. 1,855 chunks x 2 calls = 3,710 calls,
each call takes a few seconds, so one at a time this is ~4-6 h; with --workers 16 --rpm 600 (a paid tier's
limits allow far more) it takes ~15-20 min.

    python e8_openie.py --out <cache>/e8/openie_results.jsonl --limit 5     # try 5 chunks first
    python e8_openie.py --out <cache>/e8/openie_results.jsonl --workers 16 --rpm 600   # all chunks, resumable

Standard library only; runs on a laptop or on Colab's own python (no GPU). Needs GEMINI_API_KEY in the
environment or in the repo-root .env (git-ignored).
"""
import argparse
import json
import os
import sys
import threading
import time
import urllib.error
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait as wait_futures
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
DEFAULT_MODEL = "gemini-3.5-flash-lite"   # same model as the graph's LLM relations and the answer step

# ---- gfmrag 2.0.0 prompts, unchanged (openie_extraction_instructions.py; MIT licence, from HippoRAG) --------
ONE_SHOT_PASSAGE = """Radio City
Radio City is India's first private FM radio station and was started on 3 July 2001.
It plays Hindi, English and regional songs.
Radio City recently forayed into New Media in May 2008 with the launch of a music portal - PlanetRadiocity.com that offers music related news, videos, songs, and other music-related features."""

ONE_SHOT_ENTITIES = """{"named_entities":
    ["Radio City", "India", "3 July 2001", "Hindi", "English", "May 2008", "PlanetRadiocity.com"]
}
"""

NER_INSTRUCTION = """Your task is to extract named entities from the given paragraph.
Respond with a JSON list of entities.
Strictly follow the required JSON format.
"""
NER_ONE_SHOT_INPUT = f"""Paragraph:
```
{ONE_SHOT_PASSAGE}
```
"""
NER_USER = "Paragraph:```\n{user_input}\n```"

ONE_SHOT_TRIPLES = """{"triples": [
            ["Radio City", "located in", "India"],
            ["Radio City", "is", "private FM radio station"],
            ["Radio City", "started on", "3 July 2001"],
            ["Radio City", "plays songs in", "Hindi"],
            ["Radio City", "plays songs in", "English"]
            ["Radio City", "forayed into", "New Media"],
            ["Radio City", "launched", "PlanetRadiocity.com"],
            ["PlanetRadiocity.com", "launched in", "May 2008"],
            ["PlanetRadiocity.com", "is", "music portal"],
            ["PlanetRadiocity.com", "offers", "news"],
            ["PlanetRadiocity.com", "offers", "videos"],
            ["PlanetRadiocity.com", "offers", "songs"]
    ]
}
"""
OPENIE_INSTRUCTION = """Your task is to construct an RDF (Resource Description Framework) graph from the given passages and named entity lists.
Respond with a JSON list of triples, with each triple representing a relationship in the RDF graph.

Pay attention to the following requirements:
- Each triple should contain at least one, but preferably two, of the named entities in the list for each passage.
- Clearly resolve pronouns to their specific names to maintain clarity.

"""
OPENIE_FRAME = """Convert the paragraph into a JSON dict, it has a named entity list and a triple list.
Paragraph:
```
{passage}
```

{named_entity_json}
"""

# gfmrag's query-time NER (ner_model/llm_ner_model.py), used by e8_start_nodes.py
QUERY_NER_SYSTEM = "You're a very effective entity extraction system."
QUERY_NER_ONE_SHOT_INPUT = """Please extract all named entities that are important for solving the questions below.
Place the named entities in json format.

Question: Which magazine was started first Arthur's Magazine or First for Women?

"""
QUERY_NER_ONE_SHOT_OUTPUT = """
{"named_entities": ["First for Women", "Arthur's Magazine"]}
"""
QUERY_NER_TEMPLATE = """
Question: {}

"""
# ------------------------------------------------------------------------------------------------------------

NER_SCHEMA = {"type": "OBJECT", "properties": {"named_entities": {"type": "ARRAY", "items": {"type": "STRING"}}},
              "required": ["named_entities"]}
TRIPLE_SCHEMA = {"type": "OBJECT", "properties": {"triples": {
    "type": "ARRAY", "items": {"type": "ARRAY", "items": {"type": "STRING"}}}}, "required": ["triples"]}


class DailyLimit(Exception):
    pass


def load_key(repo=REPO):
    key = os.environ.get("GEMINI_API_KEY")
    env = os.path.join(repo, ".env")
    if not key and os.path.exists(env):
        for line in open(env, encoding="utf-8"):
            if line.strip().startswith("GEMINI_API_KEY="):
                key = line.split("=", 1)[1].strip().strip('"').strip("'")
    if not key:
        sys.exit("GEMINI_API_KEY not set: export it, or put GEMINI_API_KEY=... in the repo-root .env file")
    return key


class Gemini:
    """Gemini REST client: system prompt + a few-shot chat, JSON output with a schema, paced to --rpm,
    retries on rate limits and server errors. Raises DailyLimit at the daily quota."""

    def __init__(self, key, model=DEFAULT_MODEL, rpm=10.0):
        self.key, self.model, self.gap, self.last = key, model, 60.0 / rpm, 0.0
        self.lock = threading.Lock()                     # pacing is shared by all worker threads
        self.url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    def chat(self, system, turns, schema, max_tokens, retries=6):
        """turns: [(role, text)] with role 'user' or 'model'. Returns (parsed JSON or None, raw text, usage),
        usage = billed tokens of the successful call as Google reports them (input, output, thinking)."""
        body = json.dumps({
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": r, "parts": [{"text": t}]} for r, t in turns],
            # no temperature: Gemini 3.5+ ignores sampling parameters (and later models reject them)
            "generationConfig": {"maxOutputTokens": max_tokens,
                                 "responseMimeType": "application/json", "responseSchema": schema},
        }).encode()
        wait = 10
        for attempt in range(retries):
            with self.lock:                              # space call starts by 60/rpm seconds
                time.sleep(max(0.0, self.gap - (time.time() - self.last)))
                self.last = time.time()
            req = urllib.request.Request(self.url, data=body, method="POST", headers={
                "Content-Type": "application/json", "x-goog-api-key": self.key})
            try:
                with urllib.request.urlopen(req, timeout=180) as r:
                    data = json.loads(r.read())
            except urllib.error.HTTPError as e:
                msg = e.read().decode(errors="replace")[:300]
                if e.code == 429 and "PerDay" in msg:
                    raise DailyLimit(msg)
                if e.code in (403, 429, 500, 503) and attempt < retries - 1:
                    print(f"  HTTP {e.code}, waiting {wait}s ...", file=sys.stderr)
                    time.sleep(wait)
                    wait = min(wait * 2, 120)
                    continue
                sys.exit(f"Gemini error HTTP {e.code}: {msg}")
            except (urllib.error.URLError, TimeoutError) as e:
                if attempt < retries - 1:
                    print(f"  network error {e}, waiting {wait}s ...", file=sys.stderr)
                    time.sleep(wait)
                    wait = min(wait * 2, 120)
                    continue
                sys.exit(f"Cannot reach Gemini: {e}")
            u = data.get("usageMetadata", {})
            usage = {"input": u.get("promptTokenCount", 0), "output": u.get("candidatesTokenCount", 0),
                     "thinking": u.get("thoughtsTokenCount", 0)}
            try:
                text = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
            except (KeyError, IndexError):
                return None, json.dumps(data)[:300], usage   # blocked or empty answer
            try:
                return json.loads(text), text, usage
            except json.JSONDecodeError:
                return None, text[:300], usage               # e.g. cut off at max_tokens
        return None, "", {"input": 0, "output": 0, "thinking": 0}


def ner(gem, passage):
    turns = [("user", NER_ONE_SHOT_INPUT), ("model", ONE_SHOT_ENTITIES), ("user", NER_USER.format(user_input=passage))]
    out, raw, usage = gem.chat(NER_INSTRUCTION, turns, NER_SCHEMA, max_tokens=1024)
    if not isinstance(out, dict) or not isinstance(out.get("named_entities"), list):
        return None, raw, usage
    return sorted({str(e) for e in out["named_entities"] if str(e).strip()}), raw, usage   # gfmrag: np.unique


def openie(gem, passage, entities):
    one_shot_in = OPENIE_FRAME.replace("{passage}", ONE_SHOT_PASSAGE).replace("{named_entity_json}", ONE_SHOT_ENTITIES)
    user = OPENIE_FRAME.format(passage=passage, named_entity_json=json.dumps({"named_entities": entities}))
    turns = [("user", one_shot_in), ("model", ONE_SHOT_TRIPLES), ("user", user)]
    out, raw, usage = gem.chat(OPENIE_INSTRUCTION, turns, TRIPLE_SCHEMA, max_tokens=4096)
    if not isinstance(out, dict) or not isinstance(out.get("triples"), list):
        return None, raw, usage
    return out["triples"], raw, usage


def query_ner(gem, question):
    """gfmrag's query-time NER prompt. Returns the raw mention strings (or None if the answer was unusable)."""
    turns = [("user", QUERY_NER_ONE_SHOT_INPUT), ("model", QUERY_NER_ONE_SHOT_OUTPUT),
             ("user", QUERY_NER_TEMPLATE.format(question))]
    out, raw, _ = gem.chat(QUERY_NER_SYSTEM, turns, NER_SCHEMA, max_tokens=300)
    if not isinstance(out, dict) or not isinstance(out.get("named_entities"), list):
        return None, raw
    return [str(e) for e in out["named_entities"] if str(e).strip()], raw


def load_chunks(path):
    return {c["chunk_id"]: c["text"] for c in map(json.loads, open(path, encoding="utf-8")) if c}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--chunks", default=os.path.join(REPO, "data", "chunks", "chunks.jsonl"))
    ap.add_argument("--out", required=True, help="openie_results.jsonl (appended to; reruns skip finished chunks)")
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--rpm", type=float, default=10, help="max Gemini calls per minute (2 calls per chunk)")
    ap.add_argument("--workers", type=int, default=1, help="chunks processed in parallel (each makes 2 calls)")
    ap.add_argument("--limit", type=int, default=None, help="only this many new chunks (for a test run)")
    ap.add_argument("--retry-failed", action="store_true",
                    help="redo chunks saved with an unusable answer (their old lines are dropped)")
    a = ap.parse_args()

    docs = load_chunks(a.chunks)
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    done = {}
    if os.path.exists(a.out):
        for line in open(a.out, encoding="utf-8"):
            if line.strip():
                r = json.loads(line)
                done[r["title"]] = r
    if a.retry_failed:
        failed = [t for t, r in done.items() if r.get("error")]
        for t in failed:
            del done[t]
        with open(a.out, "w", encoding="utf-8") as f:
            for r in done.values():
                f.write(json.dumps(r) + "\n")
        print(f"retrying {len(failed)} chunks that failed before")
    todo = [t for t in docs if t not in done][: a.limit]
    n_failed = sum(1 for r in done.values() if r.get("error"))
    print(f"{len(docs)} chunks; {len(done)} done ({n_failed} with an unusable answer); {len(todo)} to do now "
          f"with {a.model}, {a.workers} worker(s), at most {a.rpm:g} calls/min")

    gem = Gemini(load_key(), a.model, a.rpm)

    def process(title):
        passage = docs[title]
        ents, raw, u1 = ner(gem, passage)
        err, triples, u2 = (None if ents is not None else f"ner: {raw}"), [], {}
        if ents is not None:
            triples, raw, u2 = openie(gem, passage, ents)
            if triples is None:
                triples, err = [], f"openie: {raw}"
        rec = {"passage": passage, "extracted_entities": ents or [], "extracted_triples": triples, "title": title,
               "usage": {k: u1.get(k, 0) + u2.get(k, 0) for k in ("input", "output", "thinking")}}
        if err:
            rec["error"] = err
        return rec

    t0, n_done, new_fail, stopped = time.time(), 0, 0, False
    pending, queue = set(), iter(todo)
    with open(a.out, "a", encoding="utf-8") as f, ThreadPoolExecutor(max_workers=a.workers) as pool:
        while True:
            while not stopped and len(pending) < a.workers * 2:      # keep the workers busy, a few queued
                title = next(queue, None)
                if title is None:
                    break
                pending.add(pool.submit(process, title))
            if not pending:
                break
            finished, pending = wait_futures(pending, return_when=FIRST_COMPLETED)
            for fut in finished:
                try:
                    rec = fut.result()
                except DailyLimit:
                    if not stopped:
                        print("\nDaily Gemini limit reached. Everything finished so far is saved; "
                              "run the same command again later.")
                    stopped = True
                    continue
                f.write(json.dumps(rec) + "\n")                 # one writer (this thread), whole lines
                f.flush()
                n_done += 1
                new_fail += bool(rec.get("error"))
                if n_done % 25 == 0 or n_done == len(todo):
                    rate = n_done / (time.time() - t0) * 60
                    print(f"  {n_done}/{len(todo)} chunks ({rate:.1f}/min), last {rec['title']}: "
                          f"{len(rec['extracted_entities'])} entities, {len(rec['extracted_triples'])} triples; "
                          f"failed this run: {new_fail}", flush=True)
    rows = [json.loads(line) for line in open(a.out, encoding="utf-8") if line.strip()]
    print(f"saved {a.out}: {len(rows)}/{len(docs)} chunks done"
          + ("" if len(rows) < len(docs) else " - all chunks done; next: e8_build_graph.py"))
    print_usage(rows, len(docs))


def print_usage(rows, n_docs):
    """Billed tokens so far (exact, from Google's usageMetadata) and the projection for all chunks."""
    used = [r["usage"] for r in rows if "usage" in r]
    if not used:
        return
    tot = {k: sum(u[k] for u in used) for k in ("input", "output", "thinking")}
    scale = n_docs / len(used)
    print(f"tokens billed for {len(used)} chunks: input {tot['input']:,}, output {tot['output']:,}, "
          f"thinking {tot['thinking']:,} (thinking is billed as output)")
    print(f"projected for all {n_docs} chunks: input ~{tot['input'] * scale:,.0f}, "
          f"output + thinking ~{(tot['output'] + tot['thinking']) * scale:,.0f}")


if __name__ == "__main__":
    main()
