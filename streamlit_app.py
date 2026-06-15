"""
streamlit_app.py
----------------
Beam Schedule Checker — upload your commented PDF and the engineer's updated
PDF, get back a marked-up PDF (diff + your comments) and an Excel diff table.

Run locally:
    pip install -r requirements.txt
    streamlit run streamlit_app.py

Then open the URL it prints (usually http://localhost:8501).
"""

import streamlit as st
import pandas as pd

import beamcheck_core as bc

st.set_page_config(page_title="Beam Schedule Checker", layout="wide")

st.title("Beam Schedule Checker")
st.caption(
    "Compare your commented beam schedule against the engineer's updated "
    "schedule. Outputs a marked-up PDF and an Excel diff. "
    "Diff (added / deleted / size & bar changes) is exact; comment placement "
    "is auto-matched by position — review and adjust if needed."
)

col1, col2 = st.columns(2)
with col1:
    commented_file = st.file_uploader(
        "1. Your COMMENTED PDF (with Foxit red markups, '-HH')",
        type="pdf", key="commented")
with col2:
    updated_file = st.file_uploader(
        "2. Engineer's UPDATED PDF",
        type="pdf", key="updated")

if not (commented_file and updated_file):
    st.info("Upload both PDFs to run the check.")
    st.stop()

commented_bytes = commented_file.read()
updated_bytes = updated_file.read()

with st.spinner("Extracting schedules and comparing..."):
    base = bc.extract_schedule(commented_bytes)
    updated = bc.extract_schedule(updated_bytes)
    diff = bc.diff_schedules(base, updated)
    comments = bc.map_comments_to_beams(commented_bytes, updated)

# ---- summary metrics -----------------------------------------------------
m1, m2, m3, m4 = st.columns(4)
m1.metric("Beams in updated", len(updated))
m2.metric("Added", len(diff["added"]))
m3.metric("Deleted", len(diff["deleted"]))
m4.metric("Changed", len(diff["changed"]))

# ---- diff tables ---------------------------------------------------------
tab1, tab2, tab3, tab4 = st.tabs(
    ["Changed", "Added", "Deleted", "Your comments"])

with tab1:
    if diff["changed"]:
        rows = []
        for d in diff["changed"]:
            detail = "; ".join(f"{k}: {v[0]}->{v[1]}"
                               for k, v in d["diffs"].items())
            rows.append({"Beam": d["mark"], "Change": detail})
        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
    else:
        st.write("No changed beams.")

with tab2:
    st.dataframe(pd.DataFrame({"Added beams": diff["added"]}),
                 use_container_width=True, hide_index=True)

with tab3:
    if diff["deleted"]:
        st.warning("These beams were in your commented sheet but are gone "
                   "from the updated sheet. Confirm each was intentional "
                   "(merged/renumbered), not accidentally dropped.")
    st.dataframe(pd.DataFrame({"Deleted beams": diff["deleted"]}),
                 use_container_width=True, hide_index=True)

with tab4:
    st.caption("Auto-matched by position. Edit the 'Beam' cell to re-target "
               "a comment, then click 'Apply & regenerate'.")
    cdf = pd.DataFrame([
        {"Beam": c["mark"], "Still exists": c["still_exists"],
         "Comment": c["text"]}
        for c in comments
    ])
    edited = st.data_editor(cdf, use_container_width=True, hide_index=True,
                            key="comment_editor")
    if st.button("Apply & regenerate", type="primary"):
        comments = [
            {"mark": r["Beam"], "text": r["Comment"],
             "still_exists": r["Beam"] in updated}
            for _, r in edited.iterrows()
        ]
        st.session_state["comments_override"] = comments
        st.success("Applied. Download buttons below now use your edits.")

if "comments_override" in st.session_state:
    comments = st.session_state["comments_override"]

# ---- generate outputs ----------------------------------------------------
with st.spinner("Building marked-up PDF and Excel..."):
    marked_pdf = bc.build_markup(updated_bytes, updated, diff, comments)
    excel = bc.build_excel(diff, comments, base, updated)

st.divider()
st.subheader("Downloads")
d1, d2 = st.columns(2)
base_name = updated_file.name.rsplit(".", 1)[0]
with d1:
    st.download_button("Download marked-up PDF",
                       data=marked_pdf,
                       file_name=f"{base_name}_REVIEW.pdf",
                       mime="application/pdf")
with d2:
    st.download_button("Download Excel diff",
                       data=excel,
                       file_name=f"{base_name}_diff.xlsx",
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

st.divider()
with st.expander("Colour key"):
    st.markdown("""
- **Red** — one of your comments (verify / action)
- **Purple** — size or bars changed between versions
- **Blue** — beam added (not in your commented sheet)
- **Grey banner** — beams deleted since your markup
""")
