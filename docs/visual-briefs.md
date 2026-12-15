# README visual blueprints

Structural planning only. The author will create every visual in Figma. No colors, typography, final shapes, effects, illustration, or decorative decisions are specified here. Wireframe boundaries indicate information groups, not final styling.

Quoted labels below are exact. `{…}` denotes content copied verbatim from one real Wajeez analysis, not text to display literally. Relative sizes describe allocation of space, not fixed dimensions.

## Product preview

**VISUAL 01 — The Results experience**

**Purpose:** show the real product, with repository understanding as the main focus and Ask and Explore immediately discoverable.

**Placement:** README → Product walkthrough, replacing its preview placeholder.

**Composition:** one landscape Results view, read top to bottom. Four primary blocks: repository header, Understand, Ask, and Explore. Preserve the current desktop product arrangement; this is a capture/recreation brief, not a UI redesign.

```text
+----------------------------------------------------------+
| 1. REPOSITORY BRIEF                                       |
|    {owner}/{repository}                                   |
+----------------------------------+-----------------------+
| 2. Understand the repository     | 3. Ask Wajeez           |
|                                  |                       |
|    WHAT THIS PROJECT DOES        |    {real question}    |
|    {real repository overview}    |    {real answer}      |
|                                  |    {source reference} |
+----------------------------------+-----------------------+
| 4. Explore the repository                                |
|    Start Here | Important Files | Project Map | Tech Stack|
|                                                          |
|    Project Map                                           |
|    {actual components and verified connections}           |
+----------------------------------------------------------+
```

**Exact hierarchy and contents:**

1. Repository header: "REPOSITORY BRIEF", then `{owner}/{repository}`.
2. Understand: "Understand the repository" → "WHAT THIS PROJECT DOES" → `{real repository overview}`. Retain other visible content from the chosen real screen; do not manufacture findings.
3. Ask: "Ask Wajeez" → one actual question/answer exchange → its actual source references, when available. Use a question with a sourced answer for this preview.
4. Explore: "Explore the repository" → four peer tabs, in this order: "Start Here", "Important Files", "Project Map", "Tech Stack" → the selected "Project Map" panel. Copy component labels and connection directions from the same analysis.

**Grouping:** header spans the view; Understand and Ask form one two-column row; tabs and active panel remain inside Explore. Tabs are controls, not four additional content panels.

**Connections:** no explanatory arrows between UI sections. Only the actual Project Map connections appear, with their existing directions; source references remain attached to their answer.

**Focus and proportions:** Understand is the primary focus. Allocate approximately 60% of the middle row to Understand and 40% to Ask. Header uses roughly 10% of the visible height, the middle row 50%, and Explore 40%. Treat these as crop priorities; do not distort the real UI to meet them.

## How Wajeez works

**VISUAL 02 — From repository to understanding**

**Purpose:** communicate the product's central transformation without exposing implementation complexity.

**Placement:** README → How it works, after the explanation of the pipeline.

**Composition:** centered, vertical flow with a horizontal output row. Exactly five blocks: one input, one central processing block, and three equal outputs.

```text
                 [ GitHub Repository ]
                          |
                          v
               [ Repository Intelligence ]
               [ Mapping and scope       ]
               [ Parser-backed Code Index]
               [ Verified source evidence]
                    /     |     \
                   v      v      v
           [ Understand ][ Ask ][ Explore ]
```

The four central lines belong to **one block**, not four separate steps.

**Exact hierarchy and text:**

1. Input block: "GitHub Repository".
2. Central block: heading "Repository Intelligence"; three subordinate lines, in order: "Mapping and scope", "Parser-backed Code Index", "Verified source evidence".
3. Output group: three peer blocks labeled "Understand", "Ask", and "Explore", left to right.

**Connections:** input → central block; central block branches to each output. No arrows between outputs: they are parallel product experiences, not sequential stages.

**Grouping:** keep the three processing lines inside Repository Intelligence. Group the three outputs together and align them at the same level.

**Focus and proportions:** Repository Intelligence is the largest block, about twice the input block's height. Its width is about 70% of the complete output row. Input width is about 45% of that row. Each output occupies one third of the row, excluding gaps, with equal dimensions.

## Technical architecture

**VISUAL 03 — System responsibilities and data flow**

**Purpose:** show where analysis and answers come from, and which services support them.

**Placement:** README → Architecture, between its explanation and the repository tree.

**Composition:** landscape, three columns: interface on the left, backend in the center, external services on the right. Six top-level blocks, with three nested backend blocks: **nine blocks total**.

```text
                         +---------------------------+
                         | FastAPI Backend           |
                         |                           |
[ Next.js Frontend ] <--> | [ Repository Analysis ]   | <--> [ GitHub API ]
                         |             |             |
                         |             v             |
                         | [ Code Index and Evidence]| <--> [ OpenAI ] *
                         |             |             |
                         |             v             |
                         | [ Evidence-aware Ask ]    | <--> [ Pinecone ] *
                         +---------------------------+

[ Next.js Frontend ] <------------------------------> [ Supabase ]
                         FastAPI Backend <----------> [ same block ]
```

The repeated frontend/backend names on the last two lines are connection endpoints, **not additional blocks**. Draw Supabase once, at the bottom of the service column. Asterisks mark service connections whose exact endpoints are specified below; they do not belong in the final visual.

**Exact block hierarchy and text:**

- Left: "Next.js Frontend"; subordinate line "Understand / Ask / Explore".
- Center container: "FastAPI Backend". Inside it, stack these three blocks:
  1. "Repository Analysis"; subordinate line "Mapping and scope".
  2. "Code Index and Evidence"; subordinate line "Symbols, source locations, relationships".
  3. "Evidence-aware Ask"; subordinate line "Lookup, retrieval, grounding".
- Right: four peer service blocks, top to bottom:
  1. "GitHub API"; subordinate line "Repository source".
  2. "OpenAI"; subordinate line "Summaries, embeddings, generated answers".
  3. "Pinecone"; subordinate line "Indexed source chunks".
  4. "Supabase"; subordinate line "Auth / Postgres / quotas".

**Exact connections and arrow labels:**

| Endpoints | Direction | Connection label |
| --- | --- | --- |
| Next.js Frontend — FastAPI Backend | Bidirectional | "Analysis / Ask" |
| Repository Analysis — GitHub API | Bidirectional | "Fetch metadata, tree, files" |
| Repository Analysis — Code Index and Evidence | Downward | "Selected source" |
| Code Index and Evidence — Evidence-aware Ask | Downward | "Repository evidence" |
| Repository Analysis — OpenAI | Bidirectional | "Summaries / embeddings" |
| Evidence-aware Ask — OpenAI | Bidirectional | "Embeddings / generated answers" |
| Repository Analysis — Pinecone | Toward Pinecone | "Index source chunks" |
| Evidence-aware Ask — Pinecone | Bidirectional | "Retrieve relevant chunks" |
| Next.js Frontend — Supabase | Bidirectional | "Sign in / save / restore" |
| FastAPI Backend — Supabase | Bidirectional | "Saved context / quotas" |

Bidirectional arrows represent requests and responses. Model and vector paths are used when configured and needed; deterministic lookups do not require every external service. Do not draw a mandatory chain through all providers.

**Grouping:** all analysis, indexing/evidence, and Ask blocks belong inside FastAPI. Keep the four external services outside that boundary. Attach each service connection to its specified internal block, except the Supabase backend connection, which attaches to the container. The frontend connects to Supabase directly as well as to FastAPI.

**Focus and proportions:** the FastAPI analysis/evidence/Ask group is the focus. Allocate roughly 20% of horizontal space to the frontend, 45% to the backend, and 35% to services, excluding gaps. Give the three internal backend blocks equal width; allow Ask slightly more height if needed for connections. Service blocks share a common width. Align GitHub with analysis and Pinecone with Ask; place Supabase low enough for both connections to remain distinct.
