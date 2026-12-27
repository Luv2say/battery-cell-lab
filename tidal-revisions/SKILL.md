---
name: tidal-revisions
description: Create, adapt, and surgically edit academic PowerPoint presentations (.pptx/.potx) with verified PDF/figure/table extraction, template inheritance, chart-workbook synchronization, quantitative claim tracing, LibreOffice visual projection, and contract-verified delivery.
---

# Academic presentation generation, adaptation, and controlled revision

Read `/input/task.md`, `/input/case.json`, and any work-order or source materials before writing a plan.
Keep `/input` strictly read-only, write working plans and gates under `/app/work`, and verify deliverables and `/app/output/result.json` before finishing.

## Quick start (two commands)

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/inventory_deck.py" --inspect
# Review /app/work/tidal.starter.json, /app/work/inventory.json, and /app/work/tidal_digest.md.
# Save your complete plan to /app/work/revision.json, then build and verify:
python3 -B "$ROOT/scripts/inventory_deck.py" --build
```

All scripts accept `--sandbox ROOT` or disjoint `--input DIR --work DIR --output DIR` flags.
`/app/work/revision.json` overrides any inline `revision` object in `case.json`. Re-running `--build` after editing `revision.json` regenerates all five gates and atomically validates outputs before replacing previously accepted files.

## Step 1 — Inspect every source before drafting

`--inspect` inventories `/input` read-only and populates `/app/work/inventory.json`, `/app/work/tidal.starter.json`, and `/app/work/tidal_digest.md`:

- **`material_sources`**: `.md`, `.txt`, and `.json` files with line locators (`L1..LN`), JSON paths (`$.key[0]`), and parsed work-order metadata (`target_mode`, `page_count`, `audience`, `duration`, `template`, `starting_deck`, `constraints`).
- **`pdf_sources`**: supplied `.pdf` papers with page count, table of contents, and page excerpts (`P1..PN`). Always open and read the full relevant source text/PDF pages before citing metrics or claims — digest excerpts are truncated.
- **`image_sources`**: supplied `.png`/`.jpg` figures with pixel dimensions and natural aspect ratios.
- **`decks` / `deck_layouts` / `deck_media`**: every `.pptx`/`.potx` canvas size, zero-based layouts across **all** slide masters, slide text/notes/tables/charts/groups with exact `shape_id` and `shape_path`, and embedded slide figures (`starting-deck.pptx!ppt/media/image1.png`) ready for lossless reuse during adaptation.
- **`workbooks` / `data_sources`**: standalone `.xlsx`/`.csv`/`.tsv`/`.sqlite` schemas, explicit units, and embedded chart workbooks (`deck.pptx!ppt/embeddings/*.xlsx`).

## Step 2 — Design a presentation-grade plan

Choose `"mode": "new"` for paper-to-slides, prompt-to-deck, or template adaptation, and `"mode": "edit"` for surgical revisions to an existing deck.
Match `"product"` to the contract filename when requested (for example `"product": "presentation.pptx"`; default is `"revised.pptx"`).

### Academic visual and narrative standards
1. **Claim-first action titles**: state the scientific takeaway in each slide title (e.g., *"Attention pruning cuts latency 3.4x at equal F1"* rather than *"Results"*).
2. **Low density and scannable hierarchy**: keep bullets to 3–5 concise lines (`lines`) using `**Bold lead-in:** short point` (rendered cleanly as bold + normal runs with zero literal `**`), or use structured layouts (`metrics`, `columns`, `subtitle`, `takeaway`, `source_note`). Never pack prose paragraphs onto a slide.
3. **Choose original figures vs. native charts/tables deliberately**:
   - Embed supplied `.png`/`.jpg` or carried-over `starting-deck.pptx!ppt/media/...` figures via `"image"` for diagrams, microscopy, spectra, or multi-panel paper figures (auto contain-fit preserves natural aspect ratio within `< 2.5%` error).
   - Use editable native `"chart"` (`"kind"`: `"column"`, `"bar"`, or `"line"`) or `"table"` for quantitative comparisons so reviewers can inspect and edit embedded workbook data.
   - Place **at most one primary visual** (`image`, `chart`, or `table`) per slide to preserve breathing room.
4. **Speakable notes and realistic pacing**: write natural, multi-paragraph `notes` covering transitions, experimental context, and explicit study limitations/caveats. Set `"target_duration_minutes"` when a talk duration is specified; Stage 4 calculates speaking time (~135 English words/min, ~200 CJK chars/min) into `slide_plan.json` and `time_budget`.
5. **Respect templates**: pass `"template": "target-template.pptx"` (or `.potx`) to preserve masters, themes, layouts, dimensions, and valid footers/slide numbers while removing sample slides and private sample media. Template text contrast is audited and reported without blocking inherited dark or low-contrast corporate/conference palettes.

## Step 3 — Plan patterns (copy and adapt)

### Pattern A — New deck or template adaptation (with figure reuse, KPI cards, chart, and claim audit)
```json
{
  "mode": "new",
  "product": "presentation.pptx",
  "template": "target-template.pptx",
  "target_duration_minutes": 10,
  "audience": "Conference peers",
  "pages": [
    {
      "title": "Sparse Routing Accelerates Long-Context Protein Folding",
      "subtitle": "Oral Presentation · Computational Biology Track",
      "lines": ["Author Team · Institute of Molecular Systems"],
      "source_note": "Based on manuscript.pdf (P1–P12)",
      "notes": "Welcome everyone. Today we show how sparse routing cuts inference latency without losing structural accuracy."
    },
    {
      "title": "Headline gains hold across all three benchmark cohorts",
      "layout_index": 1,
      "metrics": [
        {"value": "3.4x", "label": "Faster inference", "note": "A100 median"},
        {"value": "93.6%", "label": "Top-1 accuracy", "note": "vs 91.2% baseline"},
        {"value": "0.94", "label": "Test AUC", "note": "n=120 held-out"}
      ],
      "image": {"path": "starting-deck.pptx!ppt/media/image1.png", "caption": "Fig. 1: End-to-end sparse routing architecture"},
      "lines": [
        "**Bottleneck removed:** avoids quadratic attention beyond 4k tokens.",
        "**Zero retraining cost:** drops into existing pretrained weights."
      ],
      "takeaway": "Sparse routing delivers 3.4x speedup while maintaining 93.6% accuracy on Cohort B.",
      "source_note": "Source: manuscript.pdf P1, Table 2",
      "notes": "Walking through Figure 1, notice that routing decisions occur per block.\nA key limitation is that sequences under 512 residues see smaller net gains due to routing overhead."
    },
    {
      "title": "Runtime scales linearly while baseline saturates GPU memory",
      "chart": {
        "kind": "line",
        "unit": "Latency (ms)",
        "categories": ["1k", "2k", "4k", "8k"],
        "series": [
          {"name": "Baseline (ms)", "values": [42, 118, 390, 1420]},
          {"name": "Sparse (ms)", "values": [38, 64, 115, 240]}
        ]
      },
      "lines": ["**4k tokens:** latency drops from 390 ms to 115 ms."],
      "notes": "These numbers come directly from the embedded benchmark table; error bars reflect five seeds."
    },
    {
      "title": "Trade-offs and next validation milestones",
      "columns": [
        {"heading": "Strengths", "lines": ["**Editable charts:** backed by real workbooks.", "**Generalizes:** consistent on unseen folds."]},
        {"heading": "Limitations & Next Steps", "lines": ["**Short inputs:** minor routing overhead <512 aa.", "**Prospective wet-lab:** validation queued for Q4."]}
      ],
      "notes": "To close, we want to be transparent about short-sequence overhead and outline our upcoming experimental check."
    }
  ],
  "claims": [
    {"page": 2, "metric": "accuracy", "subject": "Cohort B", "timepoint": "", "value": 93.6, "unit": "%",
     "comparator": "=", "denominator": "", "source_file": "manuscript.pdf", "locator": "P1",
     "quote": "Method A achieved 93.6% accuracy on Cohort B (n=120)."},
    {"page": 2, "metric": "AUC", "subject": "held-out", "timepoint": "", "value": 0.94, "unit": "",
     "comparator": "=", "denominator": "", "source_file": "manuscript.pdf", "locator": "P1",
     "quote": "held-out test AUC = 0.94"}
  ]
}
```

### Pattern B — Surgical edit of an existing deck (preserving untouched slides byte-for-byte)
```json
{
  "mode": "edit",
  "source": "starting-deck.pptx",
  "product": "presentation.pptx",
  "order": [1, 2, 3, 4],
  "changes": [
    {"op": "replace", "page": 1, "shape_id": 2, "before": "Draft v1", "after": "Final Results"},
    {"op": "set_text", "page": 2, "shape_id": 4, "text": "**Key finding:** Accuracy rose to 93.6%\n**Cohort size:** n = 120"},
    {"op": "cell", "page": 2, "shape_id": 5, "row": 1, "column": 2, "before": "91.2%", "after": "93.6%"},
    {"op": "chart", "page": 3, "shape_id": 3, "categories": ["Baseline", "Proposed"],
     "series": [{"name": "Accuracy (%)", "values": [91.2, 93.6]}]},
    {"op": "chart_title", "page": 3, "shape_id": 3, "before": "91.2%", "after": "93.6%"},
    {"op": "image", "page": 4, "path": "figures/fig2.png", "box": [0.52, 0.22, 0.42, 0.62], "caption": "Fig. 2: Updated ablation"},
    {"op": "notes", "page": 2, "replace_all": "Updated accuracy is 93.6% (n=120).\nNote remaining variance on rare classes."}
  ],
  "append_pages": [
    {"title": "Summary and open limitations", "lines": ["**Accuracy:** 93.6% across Cohort B."],
     "notes": "Thank you; happy to take questions on the ablation design."}
  ],
  "workorder_checks": [
    {"id": "WO-1", "page": 2, "target": "notes", "expected": {"contains": "93.6%", "absent": "91.2%"}}
  ]
}
```

Edit-mode notes:
- `replace` and `set_text` support both top-level and grouped child shapes using their `shape_id` from `inventory.json`.
- `notes` supports `before`/`after` (exact span), `set` (empty notes only), and `replace_all` (overwrite existing or create new notes).
- `image` replaces an existing picture in-place when `shape_id` is given, or inserts a new aspect-preserved figure at fractional `box` (`[x, y, w, h]`).
- `append_pages` appends new slides inheriting the source deck's masters/layouts while keeping every untouched original slide byte-identical.
- An edit plan with zero operations, zero `append_pages`, and unchanged `order` requires `"allow_no_op": true`.

## Step 4 — Verify visually and audit the delivery

After `--build`, inspect:
1. **Visual renders**: open `/app/output/overview.png` and `/app/work/page-N.png` (exported via LibreOffice Impress when available) to confirm zero text clipping, zero overlap, clear hierarchy, legible legends, and undistorted figures.
2. **Audit receipt (`/app/output/result.json`)**:
   - Confirm `"status": "completed"`, `"all_present": true`, `"contract_valid": true`, and `"needs_agent_mapping": []`.
   - Check `compliance_checks` (`opc_valid`, `unchanged_slides_locked`, `bounds_passed`, `contrast_passed`, `file_integrity_passed`, `factual_verification_status`, `render_mode`, `stale_value_count`, `workorder_passed`).
   - Check `stale_value_findings` (old numbers left behind in captions, chart titles, summary slides, or notes), `image_aspect_check` / `max_aspect_error`, `time_budget`, `unverified_claims`, and `exceptions`.
3. **Delivered bundle** (open delivery; trimmed automatically if `allowed_files` is specified):
   - `<product>` (editable `.pptx`), `<product_stem>.pdf` (real LibreOffice PDF export), `overview.png`, `slide_plan.json`, `speaker_notes.md` (when notes exist or requested), `evidence_map.json`, `content_map.json`, `change_log.md`, `report.md`, `details.csv`, `exclusions.json`, `reproduce.sh`, `reproduce.py`, and `result.json`.

### Supplying extra computed contract fields
If `/app/output/result.json` reports custom `needs_agent_mapping` fields, write them to `/app/work/contract_values.json` and finalize Stage 5 without re-editing the deck:

```sh
python3 -B "$ROOT/scripts/audit_revision.py" --stage 5 --finalize-values /app/work/contract_values.json
```

## Recovery guide and budget discipline

| Symptom | Fix |
| --- | --- |
| Ambiguous `replace` span | Provide a longer unique substring within one paragraph, or use `set_text`. |
| Stale number in chart title or summary | Add `chart_title`, `replace`, or `notes` edits until `stale_value_findings` is empty. |
| `metric_mismatch` / `unit_mismatch` in Stage 4 | Verify the exact source clause in `/input`, fix slide text/chart or claim tuple, and re-run `--build`. |
| Text cannot fit / tight box | Shorten bullet copy (aim <= 14 words/bullet) or split across two slides. |
| LibreOffice timeout | Set `SOFFICE_TIMEOUT` (default 90s) or simplify dense elements before re-running `--build`. |

Operate within the 64-call / 900-second budget: run `--inspect` once, write a complete `revision.json`, run `--build`, inspect `overview.png` and `result.json`, and reserve the final quarter of calls for targeted polish and re-verification.
See [stage rules](handbook/stages.md) and [contract recovery](handbook/contracts.md) for detailed schemas.
