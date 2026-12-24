"""Visual identity: the selected cell.

A question sits in a frame with a small corner handle, like the active cell of a table. The
same handle, in three sizes, ranks the findings. Everything else stays quiet.
"""

from ask_sql.text import current_language

_CSS = """
<style>
@font-face {
  font-family: Vazirmatn;
  src: url("app/static/Vazirmatn.woff2") format("woff2");
  font-weight: 100 900;
  font-display: swap;
}
:root {
  --ink: #17212b; --muted: #55626f; --line: #d5dce3; --plane: #eef1f4;
  --dir: rtl; --start: right;
  --select: #006b6e; --select-wash: #e6f2f2; --alert: #b3263a; --alert-wash: #fbecee;
}
.stApp { direction: var(--dir); line-height: 1.8; }
.stApp, .stApp button, .stApp input, .stApp textarea { font-family: Vazirmatn, Tahoma, sans-serif; }
[data-testid="stHeader"], [data-testid="stDecoration"], [data-testid="stToolbar"] { display: none; }
[data-testid="stMainBlockContainer"] { max-width: 880px; padding: 0.5rem 1.5rem 0; }
.stApp :focus-visible { outline: 2px solid var(--select); outline-offset: 2px; }

/* Header */
.wordmark { display: inline-flex; align-items: center; gap: 0.6rem; direction: ltr;
  font-size: 1.3rem; font-weight: 750; color: var(--ink); white-space: nowrap; }
.wordmark i { position: relative; width: 1.35rem; height: 0.95rem;
  border: 2px solid var(--select); }
.wordmark i::after { content: ""; position: absolute; right: -5px; bottom: -5px;
  width: 6px; height: 6px; background: var(--select); border: 1.5px solid #fff; }
/* Streamlit wraps the header, so the wrapper is what must stick. */
div:has(> .st-key-header) { position: sticky; top: 0; z-index: 50; background: #fff; }
.st-key-header { border-bottom: 1px solid var(--line); padding-block: 0.75rem; }
.st-key-header [data-testid="stPopoverButton"] { border-color: var(--line); min-height: 2.5rem; }

div:has(> .st-key-ask) { position: sticky; bottom: 0; z-index: 40; background: #fff;
  padding-block: 0.6rem 1rem; }
[data-testid="stPopoverBody"] { direction: var(--dir); }
[data-testid="stPopoverBody"] p { line-height: 1.8; }

/* Streamlit has no setting for the uploader's text. */
[data-testid="stFileUploaderDropzone"] small,
[data-testid="stFileUploaderDropzoneInstructions"] { display: none; }
[data-testid="stFileUploaderDropzone"] button p { font-size: 0; }
[data-testid="stFileUploaderDropzone"] button p::after {
  content: "انتخاب فایل"; font-size: 0.95rem; }

/* Opening screen */
.opening h1 { font-size: 2.1rem; font-weight: 800; line-height: 1.5; margin: 2.2rem 0 0.3rem;
  padding: 0; color: var(--ink); }
.opening p { color: var(--muted); font-size: 1rem; margin: 0 0 1.4rem; max-width: 38rem; }
.opening ul.sheet { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
  border-block-start: 1px solid var(--line); border-inline-start: 1px solid var(--line);
  margin: 0 0 1.8rem; padding: 0; list-style: none; }
.opening ul.sheet li { border-block-end: 1px solid var(--line);
  border-inline-end: 1px solid var(--line); padding: 0.45rem 0.7rem; margin: 0; min-width: 0; }
.sheet bdi { display: block; font-weight: 600; font-size: 0.86rem; overflow: hidden;
  text-align: var(--start); text-overflow: ellipsis; white-space: nowrap; }
.sheet small { color: var(--muted); font-size: 0.78rem; }
.section { font-size: 0.95rem; font-weight: 700; color: var(--ink); margin: 0 0 0.35rem; }

/* Suggestions: the first is the active cell, the rest are plain lines. */
[class*="st-key-suggest-"] button { width: 100%; justify-content: flex-start; text-align: start;
  background: none; border: 0; border-block-end: 1px solid var(--line); border-radius: 0;
  color: var(--ink); padding: 0.6rem 0.2rem; min-height: 2.75rem; }
[class*="st-key-suggest-"] button > div { justify-content: flex-start; }
[class*="st-key-suggest-"] button:hover { background: var(--select-wash); color: var(--select); }
[class*="st-key-suggest-"] button p { font-size: 0.95rem; line-height: 1.7; text-align: start; }
[class*="st-key-suggest-first"] button { border: 2px solid var(--select); position: relative;
  padding: 0.75rem 0.9rem; margin-block-end: 0.35rem; }
[class*="st-key-suggest-first"] button::after { content: ""; position: absolute;
  inset-inline-end: -5px; bottom: -5px; width: 9px; height: 9px;
  background: var(--select); border: 1.5px solid #fff; }
[class*="st-key-suggest-first"] button p { font-size: 1.05rem; font-weight: 650; }

/* A turn */
.question { position: relative; scroll-margin-top: 5.5rem; border: 2px solid var(--select);
  padding: 0.6rem 0.9rem;
  margin: 1.8rem 0 0.9rem; font-weight: 650; font-size: 1.05rem; overflow-wrap: anywhere; }
.question::after { content: ""; position: absolute; inset-inline-end: -6px; bottom: -6px;
  width: 9px; height: 9px; background: var(--select); border: 1.5px solid #fff; }
.question.code { direction: ltr; text-align: left; font: 500 0.88rem/1.7 Consolas, Menlo, monospace;
  white-space: pre-wrap; }
.answer { font-size: 1.08rem; line-height: 1.95; margin: 0 0 0.6rem; max-width: 42rem;
  overflow-wrap: anywhere; }
.warning { background: var(--alert-wash); color: #7d1526; padding: 0.55rem 0.9rem; font-weight: 600;
  margin: 0 0 0.7rem; }
.note { color: var(--muted); font-size: 0.86rem; margin: 0.2rem 0; }
.findings { list-style: none; margin: 0.2rem 0 0.8rem; padding: 0; }
.findings li { position: relative; padding-inline-start: 1.6rem; margin: 0 0 0.75rem; }
.findings li::before { content: ""; position: absolute; inset-inline-start: 0; top: 0.62em;
  background: var(--select); width: 7px; height: 7px; }
.findings li.high::before { width: 13px; height: 13px; top: 0.5em; }
.findings li.low::before { background: none; border: 1.5px solid var(--muted); }
.findings li.alert::before { background: var(--alert); }
.findings strong { display: block; font-weight: 700; }
.findings .high strong { font-size: 1.05rem; }
.findings span { color: var(--muted); font-size: 0.92rem; }
.next { margin: 0 0 0.8rem; padding-inline-start: 1.1rem; font-size: 0.92rem; }
.source { color: var(--muted); font-size: 0.82rem; margin: 0.25rem 0 0; }

/* SQL reads left to right */
[data-testid="stCode"], [data-testid="stCode"] * { direction: ltr; text-align: left; }
[data-testid="stCode"] pre { max-height: 15rem; overflow: auto; background: var(--plane); }
[data-testid="stPlotlyChart"], [data-testid="stDataFrame"] { direction: ltr; }
[data-testid="stTabs"] [role="tab"] p { font-size: 0.92rem; }
/* The frame around the box already shows focus. */
[data-testid="stChatInput"] textarea:focus-visible { outline: none; }
[data-testid="stChatInput"] textarea { direction: var(--dir); unicode-bidi: plaintext;
  text-align: start; }

@media (max-width: 640px) {
  [data-testid="stMainBlockContainer"] { padding: 0.25rem 0.9rem 0; }
  .opening h1 { font-size: 1.55rem; margin-top: 1.4rem; }
  .opening ul.sheet { grid-template-columns: repeat(2, 1fr); }
  .opening ul.sheet li:nth-child(n + 7) { display: none; }
}
</style>
"""


def css() -> str:
    """The style sheet for the current language."""
    if current_language() == "fa":
        return _CSS
    return _CSS.replace("--dir: rtl; --start: right;", "--dir: ltr; --start: left;").replace(
        "انتخاب فایل", "Choose a file"
    )
