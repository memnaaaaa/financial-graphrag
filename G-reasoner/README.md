# G-reasoner: graph retriever (workstream C)

Owner: Rida. This folder runs the **G-reasoner-34M** graph retriever (gfmrag 2.0.0) on the team's
knowledge graph (`data/graph/fin10k_v1`). It covers the retriever experiments:

- **E2:** zero-shot
- **E3:** fine-tuned on synthetic pairs
- **E4:** the non-learned Personalized PageRank baseline
- **E7:** the per-layer hop analysis

All of these are scored on golden set v2 (`vector_rag_baseline/data/questions_v2.jsonl`, 39 questions)
with the vector baseline's metrics.

**Status (Dec 1, 2026):** E2, E3, E4, E7, E8 and E9 are done. Table by question type:
[results/e1_e4_by_type.md](results/e1_e4_by_type.md). In the answer step ([answer_step](../answer_step/README.md)),
vector RAG + fine-tuned G-reasoner is the best system at 77% correct (vector RAG alone 69%).
Still open: E6 failure tagging (with Mohini).

- **Answer step:** [Per-question files](#per-question-files-for-the-answer-step)
- **Report:** [Headline result](#headline-result-golden-set-v2-fin10k_v1), [hop analysis](#hop-analysis-e7), [own graph](#g-reasoners-own-graph-e8), [LLM relations](#with-and-without-the-llm-relations-e9)
- **Running the code:** [Setup](#setup-and-how-to-run-it) (Colab, T4)

## Headline result (golden set v2, `fin10k_v1`)

The same 39 questions are used for every system. All graph systems start from the same rule-based start nodes (`entity_index.py`).


| System                                            | Exp. | Hit@5    | AllFacts@5 | P@5      | R@5      | Hit@10   | AllFacts@10 | R@10     |
| ------------------------------------------------- | ---- | -------- | ---------- | -------- | -------- | -------- | ----------- | -------- |
| Vector RAG, bge-small (Mahua, `v2_all_baselines`) | E1   | 0.74     | 0.49       | 0.22     | 0.46     | **0.85** | 0.56        | 0.56     |
| Vector RAG, bge-small + rerank                    | E1   | **0.79** | **0.51**   | 0.24     | **0.51** | 0.82     | **0.64**    | **0.63** |
| G-reasoner-34M, zero-shot                         | E2   | 0.15     | 0.08       | 0.04     | 0.06     | 0.28     | 0.13        | 0.12     |
| G-reasoner-34M, fine-tuned                        | E3   | 0.59     | 0.44       | **0.28** | 0.45     | 0.69     | 0.49        | 0.55     |
| Personalized PageRank                             | E4   | 0.69     | 0.36       | 0.22     | 0.38     | 0.72     | 0.44        | 0.52     |

Hit = at least one gold chunk in the top k. AllFacts = every gold fact has a chunk in the top k (`fact_chunks`), so
a multi-hop question only counts if no hop is missing.


The breakdown by question type, for Hit, AllFacts, P and R at k=5 and 10, is in `results/e1_e4_by_type.md`. In short:

- **Fine-tuning helps a lot.** Hit@5 rises from 0.15 to 0.59. On the held-out relation questions (`relation_dev`, 9 q), Hit@5 rises from 0.56 to 0.89 and R@10 from 0.32 to 0.88.
- **The graph methods win on single-fact and cross-company questions.** Fine-tuned and PageRank both reach Hit@10 = 1.00 there. On cross-company, fine-tuned G-reasoner finds every fact for all 3 questions (AllFacts@5 1.00), where vector RAG finds every fact for none at k=5 (and for 1 of 3 at k=10, with reranking).
- **On relation questions the graph finds one hop, not all of them.** Fine-tuned reaches Hit@10 1.00 but AllFacts@10 0.17: it retrieves a chunk for one side of the relation and misses the other.
- **They lose on descriptive relations and cross-year questions.** Fine-tuned gets 0 of 4 cross-year questions. The question's topic (headcount, patents, a lawsuit, remaining performance obligations) is not a node in the graph. So the start nodes are just the company and the fiscal year, which are hubs linked to hundreds of chunks. Vector RAG reads the text and finds most of these. This is a graph-coverage limit, to be tagged in E6.
- **AllFacts for the graph runs was rescored on Nov 26** after `fact_chunks` was added to `questions_v2.jsonl`. `rescore_facts.py` recomputes it from each run's saved retrievals (no Colab needed) and stops if P, R or Hit no longer match, i.e. if the gold labels changed. They did not; PageRank was also rerun and gave identical rankings.

Earlier result on `fin10k_v0` (Oct 21, 11 questions): zero-shot Hit@5 was 0.18. Using Gemini instead of the rule-based matcher to pick start nodes gave the same results. Details are in `REPORT_NOTES.md` and in `results/zero_shot_fin10k_v0/`, `results/gemini_ner_fin10k_v0/` and `results/ner_ablation_fin10k_v0/`.

## Fine-tuning (E3)

- **Starting point:** `rmanluo/G-reasoner-34M`.
- **Data:** synthetic pairs from `fin10k_v1` (`synthetic/fin10k_v1/`, see [Synthetic data](#synthetic-data-syntheticfin10k_v1)).
  - Train on J&J and Apple.
  - Pick the best epoch by document MRR on the held-out Microsoft pairs.
  - Golden questions never appear in training (the overlap guard enforces this).
- **Settings:** float32, lr 1e-4, 10 epochs. The best epoch was 9, with validation document MRR 0.948. The run took about 50 minutes on a T4.
- **Config:** `configs/finetune_fin10k.yaml`. It explains why each setting differs from gfmrag's default. Short version: the T4 has no bfloat16, and gfmrag's float16 path cannot train.
- **Training files:** the log, Hydra config and model config are in `results/finetuned_fin10k_v1/training/`. The curves are in `results/finetuned_fin10k_v1/plots/`.
- **Weights:** `model_best.pth` (415 MB) stays on Drive at `fin_greasoner_cache/finetune/20261124-113036/`. It is not in git.



## Personalized PageRank (E4)

`ppr.py` is the fixed graph walk used in HippoRAG:

- Every edge counts as undirected.
- Damping is 0.5.
- Restart is uniform over the question's start nodes.
- Documents are ranked by their PageRank score.

It uses the same graph, start nodes, questions and metrics as `evaluate.py`, so it compares with G-reasoner question by question. It needs only the standard library and runs locally in a few seconds. It was checked against `networkx.pagerank`: the largest difference was 2.4e-10, and the top 10 was the same on 39 of 39 questions.

## Hop analysis (E7)

Case study: `v2_q10`, "Which Johnson & Johnson segment sells the drug licensed from Genmab, and what were that segment's sales in fiscal 2025?"

The chain in the graph is Genmab A/S → DARZALEX → Oncology → Innovative Medicine → "$60,401 million" → its source chunks.

- `hop_case.py` (Colab) records each node's rank after every one of the 6 GNN layers, for chain nodes, gold chunks and one distractor. It reads them out with `layer_trace.py`.
- `plot_hop_case.py` draws the zero-shot and fine-tuned heatmaps side by side.

Outputs are in `results/hop_case/`, as `fig_hop_case_v2_q10.{png,pdf,md}` and the raw JSON.

Findings:

- **About one hop per layer.** The signal moves along the chain: DARZALEX rises at layers 2–3 and the segment at layers 4–5.
- **Fine-tuning keeps the gold chunks at the output.** Segment earnings rank 2 after fine-tuning vs 209 zero-shot, and the DARZALEX licence chunk ranks 7.
- **Zero-shot loses ground at the last layer.** It drops the sales note from rank 5 at layer 5 to rank 26 at layer 6.
- **The answer's Value node never ranks high**, at about rank 600–1,000 among Values. Retrieved Values should not be used as evidence on their own.
- **The readout matches the model's own output.** Its last layer equals the model output exactly (difference 0.0) for both models.

Caveat for the write-up: J&J, FY2025 and Revenue are also start nodes, and each is 1 hop from every gold chunk. So the figure gives two distances: hops from Genmab, which is the chain, and hops from the nearest start node, which is the shortcut.

## G-reasoner's own graph (E8)

RQ2 asks whether it matters how the graph is built. E8 lets G-reasoner's library (gfmrag) build its own graph from
the same 1,855 chunks with its standard OpenIE pipeline, and runs the same model, questions and metrics on it.
Notebook: `g_reasoner_e8_own_graph.ipynb`. Results: `results/e8_own_graph/`.

**How the graph is built** (gfmrag's `KGConstructor`, none of our graph is used):
1. `e8_openie.py`: for every chunk, gfmrag's NER prompt (named entities) and its OpenIE prompt (triples), unchanged.
   gfmrag only accepts OpenAI models, so the script sends the prompts to Gemini 3.5 Flash-Lite and writes gfmrag's
   own cache format. 3,710 calls, 0 failed, $2.36.
2. `e8_build_graph.py`: gfmrag lower-cases the names, makes entity nodes and triple edges, adds "equivalent" edges
   between names with embedding similarity >= 0.8, and links each entity to the chunks it was found in. The chunks
   are the document nodes, so the golden `gold_chunk_ids` still apply.
3. `e8_start_nodes.py`: start nodes the gfmrag way: Gemini with gfmrag's query NER prompt, then each mention linked
   to its most similar entity node. Our rule-based matcher only knows `fin10k_v1`'s names.

gfmrag has no step that splits documents (it takes pre-split passages), so the chunks are the passages for both
graphs. Differences from gfmrag's defaults: Gemini instead of GPT-4o-mini; bge-large-en-v1.5 instead of ColBERTv2
for the "equivalent" edges (a gfmrag config option); no title line before each passage (the title would be the
chunk id; every chunk already starts with a header naming company, year and section). Gemini 3.5+ ignores
`temperature`, so a rerun of step 1 can give slightly different triples; the saved `openie_results.jsonl` is what
the graph was built from.

**The graph** (`graph_stats.json`): 5,763 nodes (1,855 chunks, 3,908 entities, no Value nodes), 58,507 edges, of
which 6,907 are extracted triples, 29,849 "equivalent" and 21,751 `is_mentioned_in`. It has 2,431 relation names
(`has subsidiary`, `jurisdiction`, `contains`, ...) against 19 in `fin10k_v1`. The biggest hubs come from the chunk
header line: `form 10 k` is linked to 1,075 chunks, `johnson johnson` to 870.

**Results** (golden set v2, 39 questions):

| Graph | Model | Hit@5 | AllFacts@5 | R@5 | Hit@10 | AllFacts@10 | R@10 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| ours, `fin10k_v1` | zero-shot (E2) | 0.15 | 0.08 | 0.06 | 0.28 | 0.13 | 0.12 |
| own, `fin10k_gr` | zero-shot | 0.36 | 0.15 | 0.19 | 0.36 | 0.21 | 0.23 |
| ours, `fin10k_v1` | fine-tuned (E3) | **0.59** | **0.44** | **0.45** | **0.69** | **0.49** | **0.55** |
| own, `fin10k_gr` | fine-tuned on ours, run on own | 0.44 | 0.18 | 0.24 | 0.51 | 0.26 | 0.30 |

- **The pretrained model does better on its own kind of graph** (Hit@5 0.36 vs 0.15 zero-shot): it was pretrained on
  OpenIE graphs like this one.
- **Our graph with fine-tuning is best** (0.59): how the graph is built matters, and the structured graph wins once
  the model is adapted to it. The fine-tuned model partly carries over to the other graph (0.44).
- **The two graphs fail on opposite questions.** Own graph, AllFacts@5: single fact 0.00 and cross-company 0.00
  (there are no Value nodes, and table numbers become loose entities like `2025`); our fine-tuned graph gets 1.00 on
  both. On descriptive relations it is the other way: own graph 0.42 (zero-shot and fine-tuned), ours 0.33. Facts
  written in prose (patents, lawsuits, partners) are what OpenIE captures and our graph misses.
- Start nodes look right (e.g. v2_q10 links to `johnson johnson` and `genmab a s`), so entity linking is not the
  main cause. `matching_ms` in the summaries includes the script's pause between Gemini calls (10 per minute), not
  only Gemini's time.

## With and without the LLM relations (E9)

The other half of RQ2: does `fin10k_v1` (rules + 382 LLM relation edges and 219 new nodes) beat `fin10k_v0` (rules
only: XBRL Values, Exhibit 21, chunks)? Same model, rule-based start nodes, 39 questions and metrics; only the graph
differs. PageRank ran locally (`ppr.py --graph fin10k_v0`); G-reasoner on Colab (`g_reasoner_e9_v0_vs_v1.ipynb`).
Results: `results/ppr_fin10k_v0/` and `results/e9_fin10k_v0/`.

| System | Graph | Hit@5 | AllFacts@5 | R@5 | Hit@10 | AllFacts@10 | R@10 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| G-reasoner zero-shot | v0 | 0.13 | 0.08 | 0.04 | 0.18 | 0.08 | 0.05 |
| G-reasoner zero-shot | v1 (E2) | 0.15 | 0.08 | 0.06 | 0.28 | 0.13 | 0.12 |
| G-reasoner fine-tuned* | v0 | 0.49 | 0.33 | 0.35 | 0.54 | 0.36 | 0.42 |
| G-reasoner fine-tuned | v1 (E3) | **0.59** | **0.44** | **0.45** | 0.69 | **0.49** | **0.55** |
| Personalized PageRank | v0 | 0.56 | 0.28 | 0.28 | 0.56 | 0.31 | 0.38 |
| Personalized PageRank | v1 (E4) | **0.69** | 0.36 | 0.38 | **0.72** | 0.44 | 0.52 |

\* trained on `fin10k_v1` and run on `fin10k_v0` without retraining, so part of its drop is the change of graph
it was not trained on. The zero-shot and PageRank rows are the clean comparison.

- **The LLM relations help every system.** Hit@10: zero-shot 0.18 -> 0.28, fine-tuned 0.54 -> 0.69, PageRank
  0.56 -> 0.72. Fine-tuned gains 6 questions at Hit@10 and loses none; PageRank gains 7 and loses 1 (v2_q28).
- **The gain is on relation questions.** Descriptive relations, Hit@5: PageRank 0.17 -> 0.42, fine-tuned 0.08 ->
  0.33; AllFacts@5 0.08 -> 0.33 for both. Single-fact questions do not change (1.00 on both graphs for fine-tuned
  and PageRank): both graphs share the XBRL Values.
- **Why:** with v1 the matcher finds start nodes that do not exist in v0 on 13 questions (`Genmab A/S`, `OpenAI`,
  `Azure`, `Beats`, `Nuance Healthcare`, `App Store`, ...). In v0 the walk starts only from the company, a hub; in v1
  from the thing the question names.
- **The one loss, v2_q28 (Shockwave, PageRank):** v1 adds a separate `Shockwave` node next to `Shockwave Medical,
  Inc.`, which spreads the walk; the LLM edge check noted that bare names of acquired businesses stay unmerged.
- With E8: how the graph is built matters. The relations extracted from prose are what lift the structured graph on
  relation questions, and the structured part (Values) is what the OpenIE graph lacks for single-fact and
  cross-company questions.

## Per-question files (for the answer step)

Use the rows with `"k": 10`. Each file has 39 questions × k = 5 and 10.


| Exp. | File                                             | `config`        |
| ---- | ------------------------------------------------ | --------------- |
| E2   | `results/zero_shot_fin10k_v1/per_question.jsonl` | `g-reasoner`    |
| E3   | `results/finetuned_fin10k_v1/per_question.jsonl` | `g-reasoner-ft` |
| E4   | `results/ppr_fin10k_v1/per_question.jsonl`       | `ppr`           |


Each row has these fields:

- `retrieved`: the top-k chunk ids
- `start_nodes`
- `top_entities` and `top_attributes`: the top 5 each
- `hops`: gold-chunk distance from the start nodes
- `missing_facts`
- the per-question P, R, Hit and AllFacts
- timings

This is the same format as the vector baseline, so `answer_step/retrievals.py` reads the files directly.

## Files


| File                                                    | Runs on               | What it does                                                                                                                                                                               |
| ------------------------------------------------------- | --------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `g_reasoner_fin10k.ipynb`                               | Colab (T4)            | The notebook: install, prepare, index, query, evaluate, diagnose, fine-tune, score the fine-tuned model, hop case                                                                          |
| `prepare_data.py`                                       | anywhere (stdlib)     | Copies `data/graph/<graph>/processed/stage1` into a gfmrag data root and writes the `raw/documents.json` gfmrag requires                                                                   |
| `entity_index.py`                                       | anywhere (stdlib)     | Rule-based start-node matcher, no LLM. Handles company aliases, Organization nodes, "fiscal 2025" and relative years ("last fiscal year"), and metric aliases; it skips generic nodes      |
| `gfm_components.py`                                     | Colab                 | Wraps `entity_index` as gfmrag's NER and entity-linking models                                                                                                                             |
| `vllm_limits.py`                                        | Colab                 | Caps the vLLM embedding model's GPU memory (needed on a T4)                                                                                                                                |
| `index_graph.py`                                        | Colab                 | Builds gfmrag's stage2 cache (node and relation embeddings) once per graph; prints the SFT pair count for a fine-tuning dataset                                                            |
| `query.py`                                              | Colab                 | Loads G-reasoner (pretrained or a fine-tuned `--model` dir) and retrieves documents, entities and Values                                                                                   |
| `evaluate.py`                                           | Colab                 | Scores retrieval on golden set v2 with `vector_rag_baseline/rag/metrics.py` and writes `per_question.jsonl` / `summary.json`. `--layer-log` writes the per-layer readout to `layers.jsonl` |
| `layer_trace.py`                                        | Colab                 | Per-layer node scores (logit-lens readout through forward hooks, gfmrag unchanged), checked against the model output. `track()` follows named nodes                                        |
| `diagnose.py`                                           | Colab                 | Runs the golden questions four ways (all start nodes, no hub nodes, hubs only, dense only) in one model load                                                                               |
| `make_synthetic_questions.py`                           | anywhere (stdlib)     | Generates question / gold-subgraph pairs from the graph for fine-tuning (templates below)                                                                                                  |
| `prepare_sft.py`                                        | anywhere (stdlib)     | Builds the `fin10k_v1_sft` gfmrag dataset (graph + synthetic train/test) and repeats relation pairs (`--relation-repeat`)                                                                  |
| `configs/finetune_fin10k.yaml`                          | Colab                 | gfmrag SFT config for E3                                                                                                                                                                   |
| `plot_training.py`                                      | anywhere (matplotlib) | E3 plots: training curves, golden Hit@10 by type, per-layer gold rank, generalization                                                                                                      |
| `ppr.py`                                                | anywhere (stdlib)     | E4 Personalized PageRank, same inputs and output format as `evaluate.py`                                                                                                                   |
| `hop_case.py`                                           | Colab                 | E7: per-layer rank of a question's chain nodes, gold chunks and distractors                                                                                                                |
| `plot_hop_case.py`                                      | anywhere (matplotlib) | E7 figure (zero-shot vs fine-tuned heatmap) and the same numbers as a markdown table                                                                                                       |
| `compare_by_type.py`                                    | anywhere (stdlib)     | E1–E4 table by question type (Hit, AllFacts, P, R at k=5, 10); stops if the systems cover different questions                                                                                        |
| `rescore_facts.py` | anywhere (stdlib) | Recomputes AllFacts of a finished run from its saved retrievals after `fact_chunks` changed; checks P, R and Hit still match |
| `g_reasoner_e8_own_graph.ipynb` | Colab (T4) | E8: builds G-reasoner's own graph from the chunks and evaluates it |
| `e8_openie.py` | anywhere (stdlib, Gemini API) | E8 step 1: gfmrag's NER and OpenIE prompts on every chunk with Gemini; resumable, parallel (`--workers`), records billed tokens |
| `e8_build_graph.py` | Colab | E8 step 2: gfmrag's `KGConstructor` builds `fin10k_gr` from the OpenIE results; writes `graph_stats.json` |
| `g_reasoner_e9_v0_vs_v1.ipynb` | Colab (T4) | E9: G-reasoner zero-shot (and the fine-tuned model) on `fin10k_v0`, compared with v1 |
| `e8_start_nodes.py` | Colab (Gemini API) | E8 step 3: start nodes with gfmrag's query NER (Gemini) and embedding linking, in `evaluate.py --start-nodes` format |
| `gemini_ner.py`, `g_reasoner_gemini_ner_ablation.ipynb` | local / Colab         | Oct ablation: Gemini picks the start nodes instead of the rules (`fin10k_v0`)                                                                                                              |
| `requirements-colab.txt`                                | Colab                 | Pinned gfmrag version for the Python 3.12 venv                                                                                                                                             |


**Results** (`results/`):


| Folder                 | What                                                                                                             |
| ---------------------- | ---------------------------------------------------------------------------------------------------------------- |
| `zero_shot_fin10k_v1/` | E2: per-question, summary, by type, `layers.jsonl`                                                               |
| `diagnose_fin10k_v1/`  | E2 diagnosis, four start-node settings                                                                           |
| `finetuned_fin10k_v1/` | E3: per-question, summary, by type, `layers.jsonl`, `relation_dev_{zero_shot,finetuned}/`, `training/`, `plots/` |
| `ppr_fin10k_v1/`       | E4: per-question, summary, by type (with the zero-shot rows for comparison)                                      |
| `hop_case/`            | E7: per-model JSON and the figure                                                                                |
| `e1_e4_by_type.md`     | E1–E4 comparison table for the poster                                                                            |
| `ppr_fin10k_v0/`       | E9: PageRank on the rule-only graph |
| `e9_fin10k_v0/`        | E9: G-reasoner zero-shot and fine-tuned on `fin10k_v0` (golden v2) |
| `e8_own_graph/`        | E8: `eval_zero_shot/`, `eval_finetuned/`, `start_nodes.jsonl`, `graph_stats.json`, `openie_results.jsonl` (Gemini's extractions) |
| `{zero_shot,diagnose,probe,gemini_ner,ner_ablation}_fin10k_v0/` | October runs on the old `fin10k_v0` and 11 golden questions (not comparable with golden v2) |




## Setup and how to run it

Everything that uses gfmrag (G-reasoner) runs on **Google Colab with a T4 GPU**. gfmrag needs Python 3.12, vLLM and CUDA, so the notebook installs it in its own Python 3.12 venv. Scripts marked "stdlib" or "matplotlib" in the file table run anywhere with plain Python 3.10+.

### What you need

- A Google account with Colab (the free T4 is enough) and some free space in Google Drive.
- Access to this GitHub repo.
- No paid API. The checkpoint (`rmanluo/G-reasoner-34M`) and the embedding model (Qwen3-Embedding-0.6B) download from Hugging Face without a token. E2, E3, E4 and E7 make no LLM calls. Only the optional Gemini ablation needs a key, see step 4.



### Step 1: put the repo in your Google Drive

Colab reads the code and the graph from Drive. Pick one:


| Option            | How                                                                                                                                                                                                                                                                                                                                                                                              | Good for                                                             |
| ----------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | -------------------------------------------------------------------- |
| A. Upload         | Clone or download the repo (`git clone https://github.com/memnaaaaa/financial-graphrag.git`), then upload the `financial-graphrag` folder to **My Drive**                                                                                                                                                                                                                                        | simplest, one-off runs                                               |
| B. Sync           | Clone the repo and add its parent folder to **Google Drive for desktop** ("Folders from your computer"). It appears in Colab under `/content/drive/Othercomputers/`                                                                                                                                                                                                                              | editing locally and running on Colab (how this folder was developed) |
| C. Clone in Colab | The repo is private, so you need your own GitHub personal access token. Add it in Colab's **Secrets** panel as `GITHUB_TOKEN`. Then, in a new cell before section 5, run `from google.colab import userdata; tok = userdata.get("GITHUB_TOKEN")` and `!git clone https://{tok}@github.com/memnaaaaa/financial-graphrag.git /content/financial-graphrag`. Never paste the token into the notebook | no Drive copy of the code                                            |


Notebook section 5 finds the repo automatically. If it finds none or several copies, set `REPO = "..."` at the top of that cell.

### Step 2: run the notebook (`g_reasoner_fin10k.ipynb`)

1. In Drive, right-click the notebook, then choose **Open with → Google Colaboratory**.
2. Choose **Runtime → Change runtime type → T4 GPU**.
3. Choose **Runtime → Run all**. Colab asks once for permission to mount Drive.


| Section | What it does                                                                         | Time                               |
| ------- | ------------------------------------------------------------------------------------ | ---------------------------------- |
| 1-4     | Python 3.12, venv with `gfmrag==2.0.0` + ninja, patch for gfmrag's PyG version check | ~5 min per new runtime             |
| 5       | Mount Drive, find the repo                                                           | seconds                            |
| 6       | `prepare_data.py`: copy `fin10k_v1` into `My Drive/fin_greasoner_cache/data/`        | seconds                            |
| 7       | `index_graph.py`: embed all 3,841 nodes with Qwen3 (stage2)                          | ~8 min the first time, then cached |
| 8       | `query.py`: load G-reasoner, retrieve for example questions                          | ~1-2 min                           |
| 9       | `evaluate.py`: zero-shot on golden v2 (E2), with `--layer-log`                       | ~2 min                             |
| 10      | `diagnose.py`: four start-node settings                                              | ~2 min                             |
| 11      | `prepare_sft.py` + `index_graph.py`: fine-tuning dataset `fin10k_v1_sft`             | ~1 min (reuses the embeddings)     |
| 12      | Fine-tune with `configs/finetune_fin10k.yaml` (E3)                                   | ~50 min                            |
| 13      | Score the fine-tuned model on golden v2 and on `relation_dev`; plots; hop case (E7)  | ~5 min                             |


Results go to `My Drive/fin_greasoner_cache/results/<timestamp>/` and the fine-tuning run to `.../finetune/<timestamp>/`. Nothing is written into the repo automatically. To keep a run, copy its folder into `G-reasoner/results/<name>/` and commit it. Leave out the `.pth` weights.

To run a single step (after sections 1-5 in the same runtime), for example a new question:
`!{PYTHON} "{CODE}/query.py" --root "{DATA}" -q "What was Apple's R&D expense in fiscal 2025?"`
Add `--model <finetune dir>/pretrained` to use the fine-tuned model.

Note: from section 3 on, `!python` is the gfmrag venv, which has no matplotlib. Plot cells therefore call `/usr/bin/python3`.

### Step 3: scripts that run locally (no GPU)

```bash
cd G-reasoner
python3 ppr.py --out results/ppr_fin10k_v1                       # E4 (seconds)
python3 compare_by_type.py                                       # E1-E4 table -> results/e1_e4_by_type.md
python3 plot_hop_case.py results/hop_case/zero_shot_v2_q10.json results/hop_case/finetuned_v2_q10.json \
    --out results/hop_case/fig_hop_case_v2_q10                   # E7 figure (needs matplotlib)
python3 make_synthetic_questions.py --repo .. --graph fin10k_v1 --out synthetic/fin10k_v1
python3 entity_index.py ../data/graph/fin10k_v1/processed/stage1 "What were Apple's total net sales in fiscal 2025?"
```

`make_synthetic_questions.py` takes these options: `--graph`, `--test-tickers` (default MSFT), `--max-per-template` (default 600) and `--seed`. The same inputs always give byte-identical files.

### Step 4 (optional): the Gemini entity-matching ablation (`fin10k_v0`, Oct)

1. Get a free-tier key at [https://aistudio.google.com/apikey](https://aistudio.google.com/apikey). Do not add billing.
2. Put it in the repo-root `.env` as `GEMINI_API_KEY=<key>`. `.env` is git-ignored; `git check-ignore .env` should print `.env`. Never commit it.
3. Run `cd G-reasoner && python3 gemini_ner.py --repo .. --repeat 3`. It writes `results/gemini_ner_fin10k_v0/`.
4. Run `g_reasoner_gemini_ner_ablation.ipynb` on Colab. This step makes no Gemini calls.



### Running on another graph version (E9)

Every script takes the graph name:

- `prepare_data.py --graph <name>`
- `--data-name <name>` for `index_graph.py`, `query.py`, `evaluate.py`, `diagnose.py` and `hop_case.py`
- `--graph <name>` for `ppr.py` and `make_synthetic_questions.py`

`prepare_data.py` deletes the cached embeddings when the graph changed. E9 used `python3 ppr.py --graph fin10k_v0 --out results/ppr_fin10k_v0` locally and `g_reasoner_e9_v0_vs_v1.ipynb` for G-reasoner.

### Troubleshooting


| Symptom                                        | Fix                                                                                                    |
| ---------------------------------------------- | ------------------------------------------------------------------------------------------------------ |
| Section 5: `repo copies found: NONE`           | Drive may still be uploading; wait, or set `REPO` by hand                                              |
| `CUDA out of memory` in section 7              | Check the runtime is a T4; `vllm_limits.py` caps vLLM at 35% (`GFM_VLLM_GPU_UTIL`, `GFM_VLLM_MAX_LEN`) |
| `No module named gfmrag` or PyG errors         | Rerun sections 1-4 (a new runtime loses the venv)                                                      |
| `No module named matplotlib` in a plot cell    | That cell ran the venv's python; use `/usr/bin/python3`                                                |
| `no stage2 cache ... run index_graph.py first` | Run section 7                                                                                          |
| `Attempting to unscale FP16 gradients`         | Use `configs/finetune_fin10k.yaml` (float32); gfmrag's float16 path cannot train                       |
| Fine-tuning ignores new synthetic pairs        | gfmrag reuses `train.pt`; rerun `prepare_sft.py`, which deletes it                                     |
| First question very slow                       | Normal: the CUDA kernel compiles once per runtime                                                      |




## Problems found and how they were fixed


| Problem                                                                   | Cause                                                         | Fix                                                                   |
| ------------------------------------------------------------------------- | ------------------------------------------------------------- | --------------------------------------------------------------------- |
| `FileNotFoundError: raw/documents.json`                                   | gfmrag always opens it, even when stage1 CSVs exist           | `prepare_data.py` writes it from the document nodes                   |
| CUDA out of memory while embedding                                        | vLLM reserves 90% of the GPU                                  | `vllm_limits.py`: `gpu_memory_utilization=0.35`, `max_model_len=8192` |
| gfmrag crashes on PyG `2.8.0.post1`                                       | Version parsed as integers                                    | Notebook cell 4 patches the parser                                    |
| Stale embeddings after a graph update                                     | stage2 is keyed by embedding config, not graph contents       | `prepare_data.py` deletes stage2 when stage1 changes                  |
| `IndexError` when a question names no entity                              | gfmrag reads `linked[mention][0]`                             | `PassThroughEL` returns a placeholder gfmrag skips                    |
| Fine-tuning fails on a T4                                                 | No bfloat16; gfmrag's float16 path breaks the gradient scaler | float32 in `configs/finetune_fin10k.yaml`                             |
| Fine-tuned `config.json` rebuilds the graph cache without node features   | `save_pretrained` writes missing dataset keys as null         | The dataset keys are written out in the config                        |
| "Genmab A/S" not matched                                                  | The `/` split the name                                        | Fixed in `entity_index.py`                                            |
| `layers.jsonl` keeps only the top 10 per type, so chain nodes are missing | Size                                                          | `layer_trace.track()` + `hop_case.py` follow named nodes              |
| First question's latency 2 to 23 s                                        | The GNN kernel compiled on the first real question            | Warm-up with the first golden question                                |




## Synthetic data (`synthetic/fin10k_v1/`)

Generated from graph paths with templates. Answers are computed from graph values.


| Template       | Path                                                                     | Pairs |
| -------------- | ------------------------------------------------------------------------ | ----- |
| lookup         | subject → Value → chunk                                                  | 600   |
| change         | same subject and metric, two consecutive years                           | 600   |
| hierarchy      | segment/business line → product → Value → chunk                          | 171   |
| share          | product or segment revenue / company revenue                             | 266   |
| compare        | same metric, two companies, same fiscal year                             | 164   |
| subsidiary     | company → subsidiary → jurisdiction (Exhibit 21)                         | 446   |
| relation       | one LLM-extracted relation (acquired, licensed_from, partners_with, ...) | 82    |
| relation_chain | two relations in a row                                                   | 15    |


The 2,344 pairs fall into four splits:


| Split          | Pairs | What it holds                                                                                             |
| -------------- | ----- | --------------------------------------------------------------------------------------------------------- |
| train          | 1,838 | J&J and Apple                                                                                             |
| test           | 377   | anything involving Microsoft, held out and used to pick the epoch                                         |
| relation_dev   | 9     | relation questions on 10 held-out edges, the E3 dev check                                                 |
| golden_overlap | 117   | asks for a number or relation that is in a golden-set answer for the same company; kept out of everything |


Each record has gfmrag's SFT fields (`id`, `question`, `start_nodes`, `target_nodes`) plus `answer`, `template`, `hops`, `path`, `tickers` and `split`. `review.md` has sample pairs with their evidence line for hand checking. The older `fin10k_v0` set (2,135 pairs) is kept in `synthetic/fin10k_v0/`.

## Known issues

- **Topics that are not in the graph.** Headcount, patents, litigation, the EU DMA, outsourcing and remaining performance obligations have no node. Those questions start only from company and year hubs, which explains most graph misses on descriptive-relation and cross-year questions. Tag them as "graph" failures in E6.
- **Value nodes rank poorly** even after fine-tuning (see E7). Retrieved Values should not be used as evidence on their own.
- **Small test set.** 39 questions, so one question moves Hit by 0.03 overall and by 0.25 on cross-year (n = 4). Do not tune settings on the golden set.
- **No dense fallback in PPR.** HippoRAG falls back to dense retrieval when a question has no start nodes; `ppr.py` does not. On v2 every question has at least one start node.

