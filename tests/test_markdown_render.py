"""Tests for the XSS-safe Markdown-to-HTML renderer."""

from __future__ import annotations

from cv_tailor.markdown_render import render_markdown_html


def test_markdown_renders_headings_lists_links_and_gfm_table() -> None:
    md = """# Bilingual Customer Service Representative

- **Company:** TTEC
- **Source URL:** https://www.ttecjobs.com/en/job/123
- Visit [Portal](https://example.com/status)

---

## Requirement Match Table

| Requirement | Status | Notes |
| :--- | :---: | ---: |
| Bilingual **EN/ES** | Strong Match | `C1` level |
"""
    html_out = render_markdown_html(md)
    assert "<h1>Bilingual Customer Service Representative</h1>" in html_out
    assert "<h2>Requirement Match Table</h2>" in html_out
    assert "<strong>Company:</strong> TTEC" in html_out
    assert '<a href="https://www.ttecjobs.com/en/job/123" target="_blank" rel="noopener noreferrer">' in html_out
    assert '<a href="https://example.com/status" target="_blank" rel="noopener noreferrer">Portal</a>' in html_out
    assert "<hr />" in html_out
    assert "<table>" in html_out
    assert '<th style="text-align:left">Requirement</th>' in html_out
    assert '<th style="text-align:center">Status</th>' in html_out
    assert "<code>C1</code>" in html_out


def test_markdown_escapes_html_and_blocks_javascript_links() -> None:
    md = """<script>alert('xss')</script>

Click [bad](javascript:alert(1)) or [good](https://safe.example.com/ok).
"""
    html_out = render_markdown_html(md)
    assert "<script>" not in html_out
    assert "&lt;script&gt;alert(&#x27;xss&#x27;)&lt;/script&gt;" in html_out
    assert "javascript:" not in html_out
    assert '<a href="https://safe.example.com/ok"' in html_out
