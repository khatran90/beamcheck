# Beam Schedule Checker

A local Streamlit app that compares your **commented** beam-schedule PDF
(with Foxit red markups) against the engineer's **updated** beam-schedule
PDF, and produces:

1. A **marked-up PDF** — the updated sheet with a combined overlay:
   - your comments stamped next to the matched beam (red)
   - size / bar changes (purple)
   - added beams (blue)
   - a deleted-beams banner (grey)
2. An **Excel diff table** — every added / deleted / changed beam, plus your
   comments, colour-coded.

Your workflow becomes: drop in two PDFs → download the review. No need to
re-explain the task each time.

---

## Setup (one time)

You need Python 3.10+ installed. Then, in a terminal:

```bash
cd beamcheck
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS / Linux:
source .venv/bin/activate

pip install -r requirements.txt
```

## Run (every time)

```bash
streamlit run streamlit_app.py
```

It opens in your browser at `http://localhost:8501`. Upload the two PDFs,
review the tabs, download the marked-up PDF and Excel.

To stop it: press `Ctrl+C` in the terminal.

---

## What's reliable vs. what to review

- **Exact / automatic:** the schedule diff. Added, deleted, size changes,
  and bar changes are read directly from the table text and are reliable.
- **Best-effort:** comment-to-beam matching. Your red comments are matched
  to the nearest beam row *by position*. This is usually right but can be
  off by a row or two, especially where the engineer renumbered beams.
  Use the **"Your comments"** tab to correct the target beam, then click
  **Apply & regenerate**.
- **Still needs engineering judgment:** whether a *loading* comment was
  actually actioned (e.g. "add water tank load"). A size change in the
  schedule does not prove the load was re-applied in the design — that
  requires the calc / SAFE takedown, which this tool does not read.

---

## Files

| File | Purpose |
|------|---------|
| `streamlit_app.py` | The UI |
| `beamcheck_core.py` | Extraction, diff, annotation, Excel logic |
| `requirements.txt` | Python dependencies |

---

## Tuning for other drawing templates

The logic is tuned to the TW-Asia beam-schedule layout (two side-by-side
tables, specific beam-mark format). If you use it on a different template,
edit these in `beamcheck_core.py`:

- `BEAM_MARK_RE` — the beam-mark pattern (e.g. `L1-B12`, `L1-TRB7-2`)
- `SPLIT_DEFAULT` — x gutter between the two tables (auto-detected, but this
  is the fallback)
- `extract_schedule()` — if your columns differ
