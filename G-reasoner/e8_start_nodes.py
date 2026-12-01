"""E8, step 3: start nodes for the golden questions on G-reasoner's own graph, the way gfmrag finds them.

Our rule-based matcher (entity_index.py) only knows fin10k_v1's node names ("Apple Inc.", "FY2025 (AAPL)").
The OpenIE graph has other names ("apple", "fiscal 2025"), so here start nodes come from gfmrag's own
query pipeline (GFMRetriever.prepare_input_for_graph_retriever):
  1. NER with gfmrag's query prompt (Gemini here instead of gpt-4o-mini), names lower-cased like the graph
     (processing_phrases); if it finds none, the whole question is used, as gfmrag does
  2. each mention is linked to its single most similar entity node (top-1), with the same embedding model
     e8_build_graph.py used for entity resolution (BAAI/bge-large-en-v1.5)
Writes start_nodes.jsonl in the format evaluate.py --start-nodes reads (gemini_start_nodes, gemini_ms), plus
the mentions and link scores, so every start node can be checked by hand.

    python e8_start_nodes.py --root <data root> --out <cache>/e8/start_nodes.jsonl

Runs in the gfmrag venv (Colab). 39 Gemini calls; answers are cached in --out, so a rerun only asks for
questions not done yet (--refresh to redo all).
"""
import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)

from e8_openie import DEFAULT_MODEL, DailyLimit, Gemini, load_key, query_ner  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", required=True)
    ap.add_argument("--data-name", default="fin10k_gr")
    ap.add_argument("--questions", default=os.path.join(REPO, "vector_rag_baseline", "data", "questions_v2.jsonl"))
    ap.add_argument("--out", required=True)
    ap.add_argument("--el-model", default="BAAI/bge-large-en-v1.5")
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--rpm", type=float, default=10)
    ap.add_argument("--refresh", action="store_true")
    a = ap.parse_args()

    import pandas as pd
    from gfmrag.graph_index_construction.entity_linking_model import DPRELModel
    from gfmrag.graph_index_construction.utils import processing_phrases

    nodes = pd.read_csv(os.path.join(a.root, a.data_name, "processed", "stage1", "nodes.csv"), keep_default_na=False)
    entities = nodes.loc[nodes["type"] == "entity", "name"].astype(str).tolist()
    print(f"{len(entities)} entity nodes in {a.data_name}")
    el = DPRELModel(model_name=a.el_model, root=os.path.join(a.root, "_e8_kg_construction"), use_cache=True,
                    normalize=True)
    el.index(entities)

    questions = [json.loads(l) for l in open(a.questions, encoding="utf-8") if l.strip()]
    saved = {}
    if os.path.exists(a.out) and not a.refresh:
        for line in open(a.out, encoding="utf-8"):
            if line.strip():
                r = json.loads(line)
                saved[r["question"]] = r
    gem = Gemini(load_key(REPO), a.model, a.rpm)
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    out = []
    for q in questions:
        r = saved.get(q["question"])
        if r is None:
            t0 = time.perf_counter()
            try:
                found, raw = query_ner(gem, q["question"])
            except DailyLimit:
                sys.exit("Daily Gemini limit reached; rerun later (answers so far are saved).")
            ms = (time.perf_counter() - t0) * 1000
            mentions = [processing_phrases(m) for m in (found or [])]
            mentions = [m for m in dict.fromkeys(mentions) if m]
            used = mentions or [q["question"]]               # gfmrag: no mentions -> link the whole question
            r = {"qid": q["qid"], "question": q["question"], "mentions": mentions,
                 "ner_failed": found is None, "gemini_ms": [ms], "linked_query": used}
            linked = el(used, topk=1)
            r["links"] = [{"mention": m, "entity": linked[m][0]["entity"], "score": round(float(linked[m][0]["score"]), 4)}
                          for m in used]
            r["gemini_start_nodes"] = list(dict.fromkeys(x["entity"] for x in r["links"]))
            saved[q["question"]] = r
        out.append(r)
        print(f"{r['qid']}: {r['mentions']} -> {r['gemini_start_nodes']}")
        with open(a.out, "w", encoding="utf-8") as f:          # after every question, so a stop keeps them
            for x in out + [v for k, v in saved.items() if k not in {o['question'] for o in out}]:
                f.write(json.dumps(x) + "\n")
    no_mention = [r["qid"] for r in out if not r["mentions"]]
    print(f"\nsaved {a.out}: {len(out)} questions; no mention found (whole question linked): {no_mention}")


if __name__ == "__main__":
    main()
