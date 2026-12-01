"""E8, step 2: build G-reasoner's own graph from the OpenIE results with gfmrag's KGConstructor.

Input: openie_results.jsonl from e8_openie.py (Gemini NER + triples for every chunk, gfmrag's cache format).
gfmrag's KGConstructor then does what it does for any corpus, with no LLM calls (the cache is complete):
  - every triple (head, relation, tail) becomes two entity nodes and an edge; names are lower-cased and
    stripped of punctuation (gfmrag's processing_phrases), so "Johnson & Johnson" -> "johnson   johnson"
  - entity resolution: each entity gets "equivalent" edges to the names whose embedding similarity is at
    least --threshold (0.8, gfmrag's default), at most --max-sim-neighbors (100)
  - every chunk becomes a document node (same 1,855 chunk ids as fin10k_v1, so the golden gold_chunk_ids
    stay valid), and every entity found in a chunk gets an `is_mentioned_in` edge to it
Output: <root>/<data-name>/raw/documents.json and processed/stage1/{nodes,relations,edges}.csv, written the
way gfmrag's GraphIndexer writes them, plus graph_stats.json. Next: index_graph.py --data-name <data-name>.

Entity-resolution model: DPRELModel with BAAI/bge-large-en-v1.5 (gfmrag's dpr_el_model config) instead of
the default ColBERTv2, which needs the extra colbert-ai package and its own index build. Both only decide
which entity names count as synonyms.

    python e8_build_graph.py --root <data root> --openie <cache>/e8/openie_results.jsonl

Runs in the gfmrag venv (Colab, GPU for the embeddings). Needs prepare_data.py for fin10k_v1 first, for
raw/documents.json.
"""
import argparse
import collections
import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


class NoLLM:
    """Stands in for the OpenIE model: the cache must already hold every chunk."""

    def __call__(self, text):
        raise RuntimeError("a chunk is missing from openie_results.jsonl; finish e8_openie.py first")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", required=True, help="gfmrag data root (the one prepare_data.py wrote fin10k_v1 to)")
    ap.add_argument("--openie", required=True, help="openie_results.jsonl from e8_openie.py")
    ap.add_argument("--data-name", default="fin10k_gr", help="name of the new graph under --root")
    ap.add_argument("--source", default="fin10k_v1", help="dataset whose raw/documents.json gives the chunks")
    ap.add_argument("--el-model", default="BAAI/bge-large-en-v1.5")
    ap.add_argument("--threshold", type=float, default=0.8)
    ap.add_argument("--max-sim-neighbors", type=int, default=100)
    ap.add_argument("--allow-failed", action="store_true",
                    help="build even if some chunks have an unusable Gemini answer (they get no entities)")
    a = ap.parse_args()

    import pandas as pd
    from gfmrag.graph_index_construction.entity_linking_model import DPRELModel
    from gfmrag.graph_index_construction.graph_constructors import KGConstructor

    src_docs = os.path.join(a.root, a.source, "raw", "documents.json")
    if not os.path.exists(src_docs):
        sys.exit(f"{src_docs} missing: run prepare_data.py --root {a.root} first")
    docs = json.load(open(src_docs, encoding="utf-8"))

    rows = {}
    for line in open(a.openie, encoding="utf-8"):
        if line.strip():
            r = json.loads(line)
            rows[r["title"]] = r
    missing = [t for t in docs if t not in rows]
    failed = [t for t in docs if t in rows and rows[t].get("error")]
    print(f"OpenIE results: {len(rows)} chunks; missing {len(missing)}; unusable answers {len(failed)}")
    if missing:
        sys.exit(f"{len(missing)} chunks have no OpenIE result yet (e.g. {missing[:3]}); rerun e8_openie.py")
    if failed and not a.allow_failed:
        sys.exit(f"{len(failed)} chunks have an unusable answer (e.g. {failed[:3]}); rerun e8_openie.py "
                 f"--retry-failed, or pass --allow-failed to build without them")

    # gfmrag's layout: <root>/<name>/raw/documents.json; KGConstructor reads the corpus from there.
    raw_dir = os.path.join(a.root, a.data_name, "raw")
    stage1 = os.path.join(a.root, a.data_name, "processed", "stage1")
    os.makedirs(raw_dir, exist_ok=True)
    shutil.copyfile(src_docs, os.path.join(raw_dir, "documents.json"))

    # KGConstructor keeps its cache in <tmp root>/<name>/openie_results.jsonl, keyed by the passage text.
    # add_title=False, so the passage must be exactly the document text from documents.json.
    tmp_root = os.path.join(a.root, "_e8_kg_construction")
    tmp_dir = os.path.join(tmp_root, a.data_name)
    if os.path.isdir(tmp_dir):
        shutil.rmtree(tmp_dir)                         # stale passage_info.json / kg.txt from an older run
    os.makedirs(tmp_dir)
    with open(os.path.join(tmp_dir, "openie_results.jsonl"), "w", encoding="utf-8") as f:
        for title, content in docs.items():
            r = rows[title]
            f.write(json.dumps({"passage": content, "title": title,
                                "extracted_entities": r["extracted_entities"],
                                "extracted_triples": r["extracted_triples"]}) + "\n")

    el = DPRELModel(model_name=a.el_model, root=tmp_root, use_cache=True, normalize=True)
    kg = KGConstructor(open_ie_model=NoLLM(), el_model=el, root=tmp_root, num_processes=1,
                       cosine_sim_edges=True, threshold=a.threshold, max_sim_neighbors=a.max_sim_neighbors,
                       add_title=False, force=False)
    graph = kg.build_graph(a.root, a.data_name)

    # Save as gfmrag's GraphIndexer does (pandas writes the attribute dicts as Python literals).
    os.makedirs(stage1, exist_ok=True)
    pd.DataFrame(graph["nodes"]).to_csv(os.path.join(stage1, "nodes.csv"), index=False)
    pd.DataFrame(graph["edges"]).to_csv(os.path.join(stage1, "edges.csv"), index=False)
    pd.DataFrame(graph["relations"]).to_csv(os.path.join(stage1, "relations.csv"), index=False)
    stage2 = os.path.join(a.root, a.data_name, "processed", "stage2")
    if os.path.isdir(stage2):                          # embeddings of an older version of this graph
        shutil.rmtree(stage2)
        print("removed old stage2 cache", stage2)

    # Stats for the write-up, next to the graph and printed.
    types = collections.Counter(n["type"] for n in graph["nodes"])
    rels = collections.Counter(e["relation"] for e in graph["edges"])
    doc_links = collections.Counter(e["target"] for e in graph["edges"] if e["relation"] == "is_mentioned_in")
    ent_links = collections.Counter(e["source"] for e in graph["edges"] if e["relation"] == "is_mentioned_in")
    n_docs = types.get("document", 0)
    hubs = ent_links.most_common(15)
    stats = {
        "data_name": a.data_name, "built_from": a.openie, "el_model": a.el_model, "threshold": a.threshold,
        "nodes": len(graph["nodes"]), "nodes_by_type": dict(types),
        "edges": len(graph["edges"]), "relations": len(graph["relations"]),
        "equivalent_edges": rels.get("equivalent", 0), "is_mentioned_in_edges": rels.get("is_mentioned_in", 0),
        "openie_edges": len(graph["edges"]) - rels.get("equivalent", 0) - rels.get("is_mentioned_in", 0),
        "documents_with_no_entity": n_docs - len(doc_links),
        "mean_entities_per_linked_document": round(sum(doc_links.values()) / max(len(doc_links), 1), 2),
        "chunks_with_unusable_answer": len(failed),
        "top_relations": rels.most_common(20),
        "top_hub_entities_by_documents": hubs,
    }
    json.dump(stats, open(os.path.join(stage1, "graph_stats.json"), "w"), indent=1)
    print(json.dumps({k: v for k, v in stats.items() if k not in ("top_relations",)}, indent=1))
    print(f"\nwrote {stage1}/nodes.csv, edges.csv, relations.csv, graph_stats.json")
    print(f"next: index_graph.py --root {a.root} --data-name {a.data_name}")


if __name__ == "__main__":
    main()
